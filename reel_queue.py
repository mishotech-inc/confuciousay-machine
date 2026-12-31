#!/usr/bin/env python3
"""Confuciousay Reel queue: publishes the next finished Reel, three a day: 09:00, 12:30 and 18:30 Pacific.

Reels live on the `reels` branch (reels/NN.mp4). Order, captions and music are in queue.csv.
Every Reel carries Meta's AI label; without the label nothing is posted. If the music is refused,
the Reel goes out with its own voice only. State is in logs/reels.json, so a missed slot shifts the
queue and nothing posts twice. Two Reels are never less than MIN_GAP hours apart.

  python3 reel_queue.py               publish the next Reel if a slot is due
  python3 reel_queue.py --check 14    prepare Reel 14 at Meta and report; publishes nothing
Env: IG_USER_ID, IG_ACCESS_TOKEN, REPO, CHAIN (set by the workflow: another part follows this one)
"""
import csv, json, os, sys, time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
import requests

ROOT = os.path.dirname(os.path.abspath(__file__))
API = "https://graph.facebook.com/v23.0"
IG, TOKEN = os.environ["IG_USER_ID"], os.environ["IG_ACCESS_TOKEN"]
REPO = os.environ.get("REPO", "mishotech-inc/confuciousay-machine")
PT = ZoneInfo("America/Los_Angeles")
START = date(2026, 12, 31)
SLOTS, LATEST, MIN_GAP = [(9, 0), (12, 30), (18, 30)], (21, 0), 2.5
MAX_WAIT = 5 * 3600   # a GitHub job may run 6 hours at most
LOG = os.path.join(ROOT, "logs", "reels.json")


class ApiError(RuntimeError):
    pass


def api(method, path, **p):
    p["access_token"] = TOKEN
    kw = {"params": p} if method == "GET" else {"data": p}
    try:
        j = requests.request(method, f"{API}/{path}", timeout=90, **kw).json()
    except Exception as e:
        raise ApiError(f"{path.split('/')[-1]}: {type(e).__name__}")   # never print the URL: it holds the token
    if "error" in j:
        e = j["error"]
        raise ApiError(f"{e.get('code')}/{e.get('error_subcode')} {e.get('message')} {e.get('error_user_msg') or ''}")
    return j


def load_queue():
    return list(csv.DictReader(open(os.path.join(ROOT, "queue.csv"), encoding="utf-8")))


def load_log():
    return json.load(open(LOG)) if os.path.exists(LOG) else []


def save_log(rows):
    json.dump(rows, open(LOG, "w"), indent=1)


def prepare(row, music=True):
    """Create the Reel at Meta and wait until it is processed. Does not publish."""
    p = dict(media_type="REELS", caption=row["caption"], share_to_feed="true", is_ai_generated="true",
             thumb_offset=row["thumb_ms"],
             video_url=f"https://raw.githubusercontent.com/{REPO}/reels/reels/{int(row['reel']):02d}.mp4")
    if music and row.get("audio_id"):
        p["audio_configuration"] = json.dumps({"audio_id": row["audio_id"], "audio_volume": int(row["audio_volume"]), "video_volume": 100})
    cid = api("POST", f"{IG}/media", **p)["id"]
    for _ in range(40):
        s = api("GET", cid, fields="status_code,status")
        if s["status_code"] == "FINISHED":
            return cid
        if s["status_code"] in ("ERROR", "EXPIRED"):
            raise ApiError(f"processing: {s.get('status')}")
        time.sleep(15)
    raise ApiError("processing took over 10 minutes")


def prepare_with_fallback(row):
    try:
        return prepare(row), row["audio_title"]
    except ApiError as e:
        print("with music:", e)
        return prepare(row, music=False), "voice only"


def next_due(now, log):
    """When the next Reel may go out today, or None if today is finished."""
    today = [p for p in log if p["date"] == now.date().isoformat()]
    if len(today) >= len(SLOTS):
        return None
    h, m = SLOTS[len(today)]
    due = now.replace(hour=h, minute=m, second=0, microsecond=0)
    stamps = [datetime.fromisoformat(p["ts"]) for p in today if p.get("ts")]
    if stamps:
        due = max(due, max(stamps).astimezone(PT) + timedelta(hours=MIN_GAP))
    if max(due, now) > now.replace(hour=LATEST[0], minute=LATEST[1], second=0, microsecond=0):
        return None
    return due


def main():
    queue, log = load_queue(), load_log()
    if "--check" in sys.argv:
        n = sys.argv[sys.argv.index("--check") + 1]
        cid, audio = prepare_with_fallback(next(r for r in queue if r["reel"] == n))
        print(f"CHECK reel {n}: ready at Meta, audio: {audio}. Not published.")
        return

    now = datetime.now(PT)
    if now.date() < START:
        print("starts", START); return

    # Anything already live but missing from the log (a failed commit) is recorded, never reposted.
    live = api("GET", f"{IG}/media", fields="id,caption,timestamp,permalink", limit=25).get("data", [])
    done = {p["reel"] for p in log}
    for r in queue:
        hit = next((m for m in live if (m.get("caption") or "").strip() == r["caption"].strip()), None)
        if hit and r["reel"] not in done:
            t = datetime.strptime(hit["timestamp"], "%Y-%m-%dT%H:%M:%S%z").astimezone(PT)
            log.append({"reel": r["reel"], "date": t.date().isoformat(), "ts": t.isoformat(timespec="seconds"), "media_id": hit["id"],
                        "permalink": hit.get("permalink", ""), "audio": "?", "note": "found live"})
            save_log(log); done.add(r["reel"])
    row = next((r for r in queue if r["reel"] not in done), None)
    if not row:
        print("QUEUE EMPTY: all Reels are published"); return

    due = next_due(now, log)
    if not due:
        print("done for today; the queue goes on tomorrow"); return
    wait = (due - now).total_seconds()
    if wait > MAX_WAIT:
        if not os.environ.get("CHAIN"):
            print("too early"); return
        nap = min(wait - 600, MAX_WAIT)
        print(f"next slot {due:%H:%M} PT; sleeping {nap/60:.0f} min, then the next part takes over"); time.sleep(nap); return
    if wait > 0:
        print(f"waiting {wait/60:.0f} min for {due:%H:%M} PT"); time.sleep(wait)

    cid, audio = prepare_with_fallback(row)
    mid = api("POST", f"{IG}/media_publish", creation_id=cid)["id"]
    entry = {"reel": row["reel"], "date": datetime.now(PT).date().isoformat(), "media_id": mid, "permalink": "", "audio": audio,
             "ts": datetime.now(PT).isoformat(timespec="seconds")}
    log.append(entry); save_log(log)
    try:
        entry["permalink"] = api("GET", mid, fields="permalink").get("permalink", ""); save_log(log)
    except ApiError as e:
        print("permalink:", e)
    print(f"PUBLISHED reel {row['reel']} ({audio}) {entry['permalink']}; {len(queue) - len(done) - 1} left")


if __name__ == "__main__":
    main()
