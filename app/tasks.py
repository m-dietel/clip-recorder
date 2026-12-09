"""Hintergrundschleifen: Aufnahme-Überwachung, Zeitplan, automatisches Löschen."""
import logging
import secrets
import shutil
import threading
import time
from datetime import datetime, timedelta
from datetime import time as dtime

import store
from media import TZ, recorder, rec_info, slug

log = logging.getLogger("clip")


def free_gb() -> float:
    return shutil.disk_usage(store.DATA).free / 1e9


def new_recording(channel: str, url: str, title: str = "", delay_s: float = 0,
                  planned_end: float | None = None, schedule_key: str | None = None) -> str:
    now = datetime.now(TZ)
    rec_id = f"{now:%Y%m%d-%H%M%S}-{slug(channel)[:20] or 'stream'}-{secrets.token_hex(2)}"
    store.x("INSERT INTO recordings(id,channel,url,title,delay_s,created_at,planned_end,status,schedule_key) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (rec_id, channel, url, title, delay_s, time.time(), planned_end, "recording", schedule_key))
    recorder.start_async(rec_id, url)
    return rec_id


def stop_recording(rec_id: str, note: str = "") -> None:
    recorder.stop(rec_id)
    info = rec_info(rec_id)
    store.x("UPDATE recordings SET status='stopped', ended_at=?, note=? WHERE id=? AND status='recording'",
            (info["last_ts"] or time.time(), note, rec_id))


# --------------------------------------------------------------------------
def monitor_loop() -> None:
    """Startet Aufnahmen neu, wenn der Stream abreißt; stoppt bei Planende oder vollem Speicher."""
    while True:
        try:
            min_free = store.setting("min_free_gb")
            for r in store.q("SELECT * FROM recordings WHERE status='recording'"):
                if r["planned_end"] and time.time() >= r["planned_end"]:
                    stop_recording(r["id"])
                elif free_gb() < min_free:
                    stop_recording(r["id"], f"Automatisch gestoppt: weniger als {min_free:g} GB frei")
                elif not recorder.busy(r["id"]):
                    last = recorder.last_start.get(r["id"], 0)
                    if time.time() - last >= 8:  # kurze Pause vor Neuverbindung
                        if last:
                            tail = recorder.log_tail(r["id"])
                            store.x("UPDATE recordings SET note=? WHERE id=?",
                                    (f"Stream unterbrochen, verbinde neu … {tail}"[:400], r["id"]))
                        recorder.start_async(r["id"], r["url"])
                else:
                    info = rec_info(r["id"])
                    if r["note"] and info["last_ts"] and time.time() - info["last_ts"] < 15:
                        store.x("UPDATE recordings SET note='' WHERE id=?", (r["id"],))
        except Exception:  # noqa: BLE001
            log.exception("Fehler in monitor_loop")
        time.sleep(3)


# --------------------------------------------------------------------------
def schedule_windows(s: dict, now: datetime):
    st, en = dtime.fromisoformat(s["start_time"]), dtime.fromisoformat(s["end_time"])
    if s["kind"] == "once":
        days = [datetime.fromisoformat(s["date"]).date()] if s["date"] else []
    else:
        wds = {int(d) for d in (s["weekdays"] or "").split(",") if d.strip()}
        days = [d for d in (now.date() - timedelta(days=1), now.date()) if d.weekday() in wds]
    for d in days:
        start = datetime.combine(d, st, TZ)
        end = datetime.combine(d, en, TZ)
        if end <= start:
            end += timedelta(days=1)
        yield f"{s['id']}:{d.isoformat()}", start, end


def next_run(s: dict) -> float | None:
    """Nächster Start (für die Anzeige)."""
    now = datetime.now(TZ)
    probe = dict(s)
    for i in range(0, 8):
        day = now + timedelta(days=i)
        for _, start, end in schedule_windows(probe, day):
            if end > now:
                return start.timestamp()
        if s["kind"] == "once":
            break
    return None


def scheduler_loop() -> None:
    while True:
        try:
            now = datetime.now(TZ)
            for s in store.q("SELECT * FROM schedules WHERE enabled=1"):
                ch = store.q1("SELECT * FROM channels WHERE id=?", (s["channel_id"],))
                if not ch:
                    continue
                for key, start, end in schedule_windows(s, now):
                    if start <= now < end and not store.q1(
                            "SELECT 1 FROM recordings WHERE schedule_key=?", (key,)):
                        log.info("Zeitplan %s startet Aufnahme", key)
                        new_recording(ch["name"], ch["url"], s["title"], ch["delay_s"],
                                      planned_end=end.timestamp(), schedule_key=key)
        except Exception:  # noqa: BLE001
            log.exception("Fehler in scheduler_loop")
        time.sleep(15)


# --------------------------------------------------------------------------
def cleanup_once() -> None:
    now = time.time()
    rec_days = store.setting("keep_recordings_days")
    clip_days = store.setting("keep_clips_days")
    for r in store.q("SELECT id, ended_at FROM recordings WHERE status!='recording' AND ended_at < ?",
                     (now - rec_days * 86400,)):
        shutil.rmtree(store.REC_DIR / r["id"], ignore_errors=True)
        store.x("DELETE FROM recordings WHERE id=?", (r["id"],))
        log.info("Aufnahme %s automatisch gelöscht", r["id"])
    for c in store.q("SELECT id FROM clips WHERE created_at < ? AND status IN ('done','error')",
                     (now - clip_days * 86400,)):
        (store.CLIP_DIR / f"{c['id']}.mp4").unlink(missing_ok=True)
        store.x("DELETE FROM clips WHERE id=?", (c["id"],))
        log.info("Clip %s automatisch gelöscht", c["id"])


def cleanup_loop() -> None:
    while True:
        try:
            cleanup_once()
        except Exception:  # noqa: BLE001
            log.exception("Fehler in cleanup_loop")
        time.sleep(3600)


def start_all() -> None:
    from media import clip_worker
    for fn in (monitor_loop, scheduler_loop, cleanup_loop, clip_worker.run):
        threading.Thread(target=fn, daemon=True).start()
