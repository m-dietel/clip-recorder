"""Aufnahme (ffmpeg -> HLS mit Uhrzeit), Playlist-Auswertung und Clip-Export."""
import json
import logging
import math
import queue
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import store

log = logging.getLogger("clip")
TZ = ZoneInfo("Europe/Berlin")
SEG_SECONDS = 4

# --------------------------------------------------------------------------
# Playlist-Auswertung
# --------------------------------------------------------------------------
_cache: dict[Path, tuple[float, list[dict]]] = {}
_cache_lock = threading.Lock()


def _parse_pdt(value: str) -> float:
    value = value.strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f%z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(value, fmt).timestamp()
        except ValueError:
            pass
    return datetime.fromisoformat(value).timestamp()


def _parse_part(playlist: Path) -> list[dict]:
    """Liest eine von ffmpeg geschriebene Teil-Playlist (mit Cache nach mtime)."""
    try:
        mtime = playlist.stat().st_mtime
    except FileNotFoundError:
        return []
    with _cache_lock:
        hit = _cache.get(playlist)
        if hit and hit[0] == mtime:
            return hit[1]
    segs: list[dict] = []
    pdt = dur = None
    for line in playlist.read_text(errors="ignore").splitlines():
        line = line.strip()
        if line.startswith("#EXT-X-PROGRAM-DATE-TIME:"):
            pdt = _parse_pdt(line.split(":", 1)[1])
        elif line.startswith("#EXTINF:"):
            dur = float(line[8:].split(",")[0])
        elif line and not line.startswith("#") and dur is not None:
            if pdt is None:
                pdt = segs[-1]["ts"] + segs[-1]["dur"] if segs else playlist.stat().st_mtime
            segs.append({"file": line, "dur": dur, "ts": pdt})
            pdt = dur = None
    with _cache_lock:
        _cache[playlist] = (mtime, segs)
    return segs


def part_dirs(rec_id: str) -> list[Path]:
    base = store.REC_DIR / rec_id
    return sorted(p for p in base.glob("part_*") if p.is_dir()) if base.exists() else []


def segments(rec_id: str) -> list[dict]:
    """Alle Segmente einer Aufnahme über alle Teile hinweg, mit Teilname und Pfad."""
    out = []
    for part in part_dirs(rec_id):
        for s in _parse_part(part / "index.m3u8"):
            out.append({**s, "part": part.name, "path": part / s["file"]})
    return out


def rec_info(rec_id: str) -> dict:
    segs = segments(rec_id)
    size = sum(f.stat().st_size for f in (store.REC_DIR / rec_id).rglob("*") if f.is_file()) \
        if (store.REC_DIR / rec_id).exists() else 0
    if not segs:
        return {"first_ts": None, "last_ts": None, "duration": 0, "size": size}
    return {
        "first_ts": segs[0]["ts"],
        "last_ts": segs[-1]["ts"] + segs[-1]["dur"],
        "duration": sum(s["dur"] for s in segs),
        "size": size,
    }


def build_playlist(rec_id: str, finished: bool) -> str:
    """Gesamt-Playlist über alle Teile (mit Diskontinuität nach Neuverbindungen)."""
    segs = segments(rec_id)
    target = max([math.ceil(s["dur"]) for s in segs] or [SEG_SECONDS])
    lines = ["#EXTM3U", "#EXT-X-VERSION:3", f"#EXT-X-TARGETDURATION:{target}",
             "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:EVENT"]
    prev_part = None
    for s in segs:
        if prev_part and s["part"] != prev_part:
            lines.append("#EXT-X-DISCONTINUITY")
        prev_part = s["part"]
        pdt = datetime.fromtimestamp(s["ts"], TZ).isoformat(timespec="milliseconds")
        lines += [f"#EXT-X-PROGRAM-DATE-TIME:{pdt}", f"#EXTINF:{s['dur']:.6f},", f"{s['part']}/{s['file']}"]
    if finished:
        lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# Aufnahme
# --------------------------------------------------------------------------
_AD_WORDS = ("audiodeskription", "deskription", "klare sprache", "description", "_ad", " ad")


def probe_maps(url: str) -> list[str]:
    """Wählt die beste Videovariante und eine passende (Nicht-AD-)Tonspur."""
    try:
        res = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json", "-show_programs", "-show_streams", url],
            capture_output=True, text=True, timeout=45)
        info = json.loads(res.stdout or "{}")
    except Exception as e:  # noqa: BLE001
        log.warning("ffprobe fehlgeschlagen: %s", e)
        return []

    def bitrate(p):
        try:
            return int(p.get("tags", {}).get("variant_bitrate", 0))
        except ValueError:
            return 0

    programs = [p for p in info.get("programs", []) if p.get("streams")]
    pool = max(programs, key=bitrate)["streams"] if programs else info.get("streams", [])
    videos = [s for s in pool if s.get("codec_type") == "video"]
    if not videos:
        return []
    video = max(videos, key=lambda s: (s.get("height") or 0, s.get("bit_rate") or 0))
    audios = [s for s in pool if s.get("codec_type") == "audio"] or \
             [s for s in info.get("streams", []) if s.get("codec_type") == "audio"]

    def is_ad(s):
        text = " ".join(str(v) for v in s.get("tags", {}).values()).lower()
        return any(w in text for w in _AD_WORDS)

    audios.sort(key=lambda s: (is_ad(s), s.get("tags", {}).get("language", "") not in ("deu", "ger", "de", "")))
    maps = ["-map", f"0:{video['index']}"]
    if audios:
        maps += ["-map", f"0:{audios[0]['index']}"]
    return maps


class Recorder:
    def __init__(self):
        self.procs: dict[str, subprocess.Popen] = {}
        self.starting: set[str] = set()
        self.last_start: dict[str, float] = {}
        self.lock = threading.Lock()

    def alive(self, rec_id: str) -> bool:
        p = self.procs.get(rec_id)
        return p is not None and p.poll() is None

    def busy(self, rec_id: str) -> bool:
        return rec_id in self.starting or self.alive(rec_id)

    def start_async(self, rec_id: str, url: str) -> None:
        with self.lock:
            if self.busy(rec_id):
                return
            self.starting.add(rec_id)
            self.last_start[rec_id] = time.time()
        threading.Thread(target=self._start, args=(rec_id, url), daemon=True).start()

    def _start(self, rec_id: str, url: str) -> None:
        try:
            base = store.REC_DIR / rec_id
            parts = part_dirs(rec_id)
            # Leere Teile (Verbindung kam nie zustande) wiederverwenden
            if parts and not any(parts[-1].glob("*.ts")):
                part = parts[-1]
            else:
                part = base / f"part_{len(parts) + 1:03d}"
            part.mkdir(parents=True, exist_ok=True)
            maps = probe_maps(url)
            cmd = ["ffmpeg", "-hide_banner", "-loglevel", "warning",
                   "-rw_timeout", "20000000", "-live_start_index", "-1", "-i", url, *maps, "-c", "copy",
                   "-f", "hls", "-hls_time", str(SEG_SECONDS), "-hls_list_size", "0",
                   "-hls_flags", "program_date_time+independent_segments+temp_file",
                   "-hls_segment_filename", str(part / "seg_%06d.ts"), str(part / "index.m3u8")]
            logf = open(base / "ffmpeg.log", "a")
            logf.write(f"\n=== {datetime.now(TZ):%Y-%m-%d %H:%M:%S} Start {part.name}: {' '.join(cmd)}\n")
            logf.flush()
            self.procs[rec_id] = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                                  stderr=logf)
            log.info("Aufnahme %s gestartet (%s)", rec_id, part.name)
        except Exception as e:  # noqa: BLE001
            log.exception("Start fehlgeschlagen: %s", e)
        finally:
            self.starting.discard(rec_id)

    def stop(self, rec_id: str) -> None:
        p = self.procs.pop(rec_id, None)
        if not p or p.poll() is not None:
            return
        try:
            p.stdin.write(b"q")
            p.stdin.flush()
            p.wait(timeout=10)
        except Exception:  # noqa: BLE001
            p.terminate()
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()

    def log_tail(self, rec_id: str, n: int = 3) -> str:
        f = store.REC_DIR / rec_id / "ffmpeg.log"
        if not f.exists():
            return ""
        lines = [l for l in f.read_text(errors="ignore").splitlines() if l.strip() and not l.startswith("===")]
        return " | ".join(lines[-n:])[-300:]


recorder = Recorder()


# --------------------------------------------------------------------------
# Clips
# --------------------------------------------------------------------------
def slug(text: str) -> str:
    text = (text or "").strip().replace("ä", "ae").replace("ö", "oe").replace("ü", "ue") \
        .replace("Ä", "Ae").replace("Ö", "Oe").replace("Ü", "Ue").replace("ß", "ss")
    return re.sub(r"[^A-Za-z0-9]+", "-", text).strip("-")[:60]


def clip_filename(rec: dict, clip: dict) -> str:
    start = datetime.fromtimestamp(clip["start_ts"] - rec["delay_s"], TZ)
    parts = [slug(rec["channel"]) or "Clip", start.strftime("%Y-%m-%d_%H-%M-%S")]
    if clip["title"]:
        parts.append(slug(clip["title"]))
    return "_".join(p for p in parts if p) + ".mp4"


def _codec_args(mode: str) -> list[str]:
    if mode == "precise":
        return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "160k"]
    return ["-c", "copy", "-avoid_negative_ts", "make_zero"]


def _run(cmd: list[str]) -> None:
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or "ffmpeg-Fehler").strip().splitlines()[-1][:300])


def render_clip(clip: dict) -> Path:
    rec = store.q1("SELECT * FROM recordings WHERE id=?", (clip["recording_id"],))
    if not rec:
        raise RuntimeError("Aufnahme existiert nicht mehr")
    a, b = clip["start_ts"], clip["end_ts"]
    sel = [s for s in segments(rec["id"]) if s["ts"] < b and s["ts"] + s["dur"] > a]
    if not sel:
        raise RuntimeError("Für diesen Zeitraum gibt es keine Aufnahme")

    groups: list[list[dict]] = []
    for s in sel:  # zusammenhängende Teile (bei Neuverbindung neue Gruppe)
        if groups and groups[-1][-1]["part"] == s["part"]:
            groups[-1].append(s)
        else:
            groups.append([s])

    out = store.CLIP_DIR / f"{clip['id']}.mp4"
    tmp_dir = store.CLIP_DIR / f".tmp_{clip['id']}"
    tmp_dir.mkdir(exist_ok=True)
    try:
        pieces = []
        for i, g in enumerate(groups):
            g_start = g[0]["ts"]
            g_end = g[-1]["ts"] + g[-1]["dur"]
            begin, end = max(a, g_start), min(b, g_end)
            if end - begin < 0.05:
                continue
            target = out if len(groups) == 1 else tmp_dir / f"piece_{i:02d}.mp4"
            src = "concat:" + "|".join(str(s["path"]) for s in g)
            _run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                  "-ss", f"{begin - g_start:.3f}", "-i", src, "-t", f"{end - begin:.3f}",
                  "-map", "0:v:0?", "-map", "0:a:0?", *_codec_args(clip["mode"]),
                  "-movflags", "+faststart", str(target)])
            pieces.append(target)
        if len(groups) > 1:
            lst = tmp_dir / "list.txt"
            lst.write_text("".join(f"file '{p}'\n" for p in pieces))
            _run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
                  "-i", str(lst), "-c", "copy", "-movflags", "+faststart", str(out)])
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return out


class ClipWorker:
    """Arbeitet Clip-Aufträge nacheinander ab (schont die CPU bei Neucodierung)."""

    def __init__(self):
        self.q: queue.Queue[str] = queue.Queue()

    def submit(self, clip_id: str) -> None:
        self.q.put(clip_id)

    def run(self) -> None:
        for c in store.q("SELECT id FROM clips WHERE status IN ('queued','running') ORDER BY created_at"):
            self.q.put(c["id"])
        while True:
            cid = self.q.get()
            clip = store.q1("SELECT * FROM clips WHERE id=?", (cid,))
            if not clip:
                continue
            store.x("UPDATE clips SET status='running', error='' WHERE id=?", (cid,))
            try:
                rec = store.q1("SELECT * FROM recordings WHERE id=?", (clip["recording_id"],))
                path = render_clip(clip)
                store.x("UPDATE clips SET status='done', size=?, filename=? WHERE id=?",
                        (path.stat().st_size, clip_filename(rec, clip), cid))
            except Exception as e:  # noqa: BLE001
                log.warning("Clip %s fehlgeschlagen: %s", cid, e)
                store.x("UPDATE clips SET status='error', error=? WHERE id=?", (str(e), cid))


clip_worker = ClipWorker()
