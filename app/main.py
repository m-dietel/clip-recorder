"""Clip-Recorder – Web-App (FastAPI)."""
import logging
import re
import secrets
import shutil
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import store
import tasks
from media import build_playlist, clip_worker, rec_info, recorder, segments

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
STATIC = Path(__file__).parent / "static"
SAFE_ID = re.compile(r"^[A-Za-z0-9_-]+$")


@asynccontextmanager
async def lifespan(_app):
    store.init()
    tasks.start_all()
    yield
    for rec_id in list(recorder.procs):
        recorder.stop(rec_id)


app = FastAPI(title="Clip-Recorder", lifespan=lifespan)


def _rec(rec_id: str) -> dict:
    if not SAFE_ID.match(rec_id):
        raise HTTPException(404)
    rec = store.q1("SELECT * FROM recordings WHERE id=?", (rec_id,))
    if not rec:
        raise HTTPException(404, "Aufnahme nicht gefunden")
    return rec


# ---------------------------------------------------------------- Zustand
@app.get("/api/state")
def state():
    du = shutil.disk_usage(store.DATA)
    recs = []
    for r in store.q("SELECT * FROM recordings ORDER BY created_at DESC"):
        recs.append({**r, **rec_info(r["id"]), "connecting": r["status"] == "recording"
                     and not recorder.alive(r["id"])})
    schedules = []
    for s in store.q("SELECT * FROM schedules ORDER BY id"):
        schedules.append({**s, "next_run": tasks.next_run(s)})
    return {
        "now": time.time(),
        "recordings": recs,
        "clips": store.q("SELECT * FROM clips ORDER BY created_at DESC"),
        "channels": store.q("SELECT * FROM channels ORDER BY sort, id"),
        "schedules": schedules,
        "settings": store.settings(),
        "disk": {"total": du.total, "used": du.used, "free": du.free},
    }


# ---------------------------------------------------------------- Aufnahmen
class RecStart(BaseModel):
    channel_id: int | None = None
    url: str | None = None
    name: str | None = None
    title: str = ""
    stop_at: float | None = None


@app.post("/api/recordings")
def start_recording(body: RecStart):
    if tasks.free_gb() < store.setting("min_free_gb"):
        raise HTTPException(400, "Zu wenig freier Speicher")
    if body.channel_id:
        ch = store.q1("SELECT * FROM channels WHERE id=?", (body.channel_id,))
        if not ch:
            raise HTTPException(404, "Sender nicht gefunden")
        name, url, delay = ch["name"], ch["url"], ch["delay_s"]
    elif body.url and body.url.startswith(("http://", "https://")):
        name, url, delay = (body.name or "Eigener Stream"), body.url.strip(), 0
    else:
        raise HTTPException(400, "Sender oder gültige URL angeben")
    rec_id = tasks.new_recording(name, url, body.title.strip(), delay, planned_end=body.stop_at)
    return {"id": rec_id}


@app.post("/api/recordings/{rec_id}/stop")
def stop(rec_id: str):
    _rec(rec_id)
    tasks.stop_recording(rec_id)
    return {"ok": True}


@app.delete("/api/recordings/{rec_id}")
def delete_recording(rec_id: str):
    _rec(rec_id)
    tasks.stop_recording(rec_id)
    shutil.rmtree(store.REC_DIR / rec_id, ignore_errors=True)
    store.x("DELETE FROM recordings WHERE id=?", (rec_id,))
    return {"ok": True}


class RecDelay(BaseModel):
    delay_s: float


@app.put("/api/recordings/{rec_id}/delay")
def set_rec_delay(rec_id: str, body: RecDelay):
    _rec(rec_id)
    store.x("UPDATE recordings SET delay_s=? WHERE id=?", (body.delay_s, rec_id))
    return {"ok": True}


# ---------------------------------------------------------------- Medien
@app.get("/media/{rec_id}/index.m3u8")
def playlist(rec_id: str):
    rec = _rec(rec_id)
    return PlainTextResponse(build_playlist(rec_id, rec["status"] != "recording"),
                             media_type="application/vnd.apple.mpegurl",
                             headers={"Cache-Control": "no-store"})


@app.get("/media/{rec_id}/{part}/{seg}")
def segment(rec_id: str, part: str, seg: str):
    if not (SAFE_ID.match(rec_id) and re.match(r"^part_\d{3}$", part) and re.match(r"^seg_\d+\.ts$", seg)):
        raise HTTPException(404)
    path = store.REC_DIR / rec_id / part / seg
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="video/mp2t", headers={"Cache-Control": "max-age=86400"})


# ---------------------------------------------------------------- Clips
class ClipReq(BaseModel):
    recording_id: str
    start_ts: float
    end_ts: float
    mode: str = Field("fast", pattern="^(fast|precise)$")
    title: str = ""


def _queue_clip(rec_id: str, a: float, b: float, mode: str, title: str) -> dict:
    if b - a < 0.2:
        raise HTTPException(400, "Out-Punkt muss nach dem In-Punkt liegen")
    if b - a > 4 * 3600:
        raise HTTPException(400, "Clips sind auf 4 Stunden begrenzt")
    clip_id = f"{int(time.time())}-{secrets.token_hex(3)}"
    store.x("INSERT INTO clips(id,recording_id,title,start_ts,end_ts,mode,status,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)", (clip_id, rec_id, title.strip(), a, b, mode, "queued", time.time()))
    clip_worker.submit(clip_id)
    return {"id": clip_id}


@app.post("/api/clips")
def create_clip(body: ClipReq):
    _rec(body.recording_id)
    return _queue_clip(body.recording_id, body.start_ts, body.end_ts, body.mode, body.title)


class QuickClip(BaseModel):
    seconds: float = Field(60, gt=0, le=3600)
    mode: str = Field("fast", pattern="^(fast|precise)$")
    title: str = ""


@app.post("/api/recordings/{rec_id}/quickclip")
def quick_clip(rec_id: str, body: QuickClip):
    _rec(rec_id)
    segs = segments(rec_id)
    if not segs:
        raise HTTPException(400, "Noch keine Aufnahme vorhanden")
    end = segs[-1]["ts"] + segs[-1]["dur"]
    return _queue_clip(rec_id, max(segs[0]["ts"], end - body.seconds), end, body.mode, body.title)


@app.get("/api/clips/{clip_id}/download")
def download(clip_id: str):
    if not SAFE_ID.match(clip_id):
        raise HTTPException(404)
    clip = store.q1("SELECT * FROM clips WHERE id=? AND status='done'", (clip_id,))
    path = store.CLIP_DIR / f"{clip_id}.mp4"
    if not clip or not path.exists():
        raise HTTPException(404, "Clip nicht verfügbar")
    return FileResponse(path, media_type="video/mp4", filename=clip["filename"])


@app.get("/api/clips/{clip_id}/view")
def view(clip_id: str):
    if not SAFE_ID.match(clip_id):
        raise HTTPException(404)
    path = store.CLIP_DIR / f"{clip_id}.mp4"
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, media_type="video/mp4")


@app.delete("/api/clips/{clip_id}")
def delete_clip(clip_id: str):
    if not SAFE_ID.match(clip_id):
        raise HTTPException(404)
    (store.CLIP_DIR / f"{clip_id}.mp4").unlink(missing_ok=True)
    store.x("DELETE FROM clips WHERE id=?", (clip_id,))
    return {"ok": True}


# ---------------------------------------------------------------- Sender
class ChannelIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    url: str = Field(pattern=r"^https?://")
    delay_s: float = 0


@app.post("/api/channels")
def add_channel(body: ChannelIn):
    sort = (store.q1("SELECT MAX(sort) m FROM channels") or {}).get("m") or 0
    cid = store.x("INSERT INTO channels(name,url,delay_s,sort) VALUES(?,?,?,?)",
                  (body.name.strip(), body.url.strip(), body.delay_s, sort + 1))
    return {"id": cid}


@app.put("/api/channels/{cid}")
def edit_channel(cid: int, body: ChannelIn):
    store.x("UPDATE channels SET name=?, url=?, delay_s=? WHERE id=?",
            (body.name.strip(), body.url.strip(), body.delay_s, cid))
    return {"ok": True}


@app.delete("/api/channels/{cid}")
def delete_channel(cid: int):
    store.x("DELETE FROM channels WHERE id=?", (cid,))
    store.x("DELETE FROM schedules WHERE channel_id=?", (cid,))
    return {"ok": True}


# ---------------------------------------------------------------- Zeitplan
class ScheduleIn(BaseModel):
    channel_id: int
    title: str = ""
    kind: str = Field(pattern="^(once|weekly)$")
    date: str | None = None
    weekdays: str | None = None
    start_time: str = Field(pattern=r"^\d{2}:\d{2}$")
    end_time: str = Field(pattern=r"^\d{2}:\d{2}$")
    enabled: bool = True


def _check_schedule(body: ScheduleIn):
    if body.kind == "once" and not body.date:
        raise HTTPException(400, "Datum fehlt")
    if body.kind == "weekly" and not body.weekdays:
        raise HTTPException(400, "Mindestens einen Wochentag wählen")
    if body.start_time == body.end_time:
        raise HTTPException(400, "Start und Ende sind gleich")


@app.post("/api/schedules")
def add_schedule(body: ScheduleIn):
    _check_schedule(body)
    sid = store.x("INSERT INTO schedules(channel_id,title,kind,date,weekdays,start_time,end_time,enabled) "
                  "VALUES(?,?,?,?,?,?,?,?)", (body.channel_id, body.title.strip(), body.kind, body.date,
                                              body.weekdays, body.start_time, body.end_time, int(body.enabled)))
    return {"id": sid}


@app.put("/api/schedules/{sid}")
def edit_schedule(sid: int, body: ScheduleIn):
    _check_schedule(body)
    store.x("UPDATE schedules SET channel_id=?,title=?,kind=?,date=?,weekdays=?,start_time=?,end_time=?,"
            "enabled=? WHERE id=?", (body.channel_id, body.title.strip(), body.kind, body.date, body.weekdays,
                                     body.start_time, body.end_time, int(body.enabled), sid))
    return {"ok": True}


@app.delete("/api/schedules/{sid}")
def delete_schedule(sid: int):
    store.x("DELETE FROM schedules WHERE id=?", (sid,))
    return {"ok": True}


# ---------------------------------------------------------------- Einstellungen
class SettingsIn(BaseModel):
    keep_recordings_days: float = Field(ge=1, le=365)
    keep_clips_days: float = Field(ge=1, le=3650)
    min_free_gb: float = Field(ge=0.5, le=1000)
    warn_free_gb: float = Field(ge=0, le=10000)


@app.put("/api/settings")
def save_settings(body: SettingsIn):
    for k, v in body.model_dump().items():
        store.set_setting(k, v)
    tasks.cleanup_once()
    return {"ok": True}


# ---------------------------------------------------------------- Oberfläche
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})
