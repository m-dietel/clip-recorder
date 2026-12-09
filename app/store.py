"""Datenhaltung: SQLite-Datenbank, Einstellungen, Verzeichnisse."""
import os
import sqlite3
import threading
from pathlib import Path

DATA = Path(os.environ.get("DATA_DIR", "/data"))
REC_DIR = DATA / "recordings"
CLIP_DIR = DATA / "clips"

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    delay_s REAL NOT NULL DEFAULT 0,
    sort INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS recordings (
    id TEXT PRIMARY KEY,
    channel TEXT NOT NULL,
    url TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    delay_s REAL NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    ended_at REAL,
    planned_end REAL,
    status TEXT NOT NULL,            -- recording | stopped | error
    schedule_key TEXT,
    note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS clips (
    id TEXT PRIMARY KEY,
    recording_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    start_ts REAL NOT NULL,
    end_ts REAL NOT NULL,
    mode TEXT NOT NULL,              -- fast | precise
    status TEXT NOT NULL,            -- queued | running | done | error
    filename TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS schedules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel_id INTEGER NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,              -- once | weekly
    date TEXT,                       -- YYYY-MM-DD (once)
    weekdays TEXT,                   -- "0,1,2" Mo=0 (weekly)
    start_time TEXT NOT NULL,        -- HH:MM
    end_time TEXT NOT NULL,          -- HH:MM
    enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# Offizielle Streams der Sender (Stand Dez. 2026, in der Oberfläche änderbar).
DEFAULT_CHANNELS = [
    ("Das Erste", "https://daserste-live.ard-mcdn.de/daserste/live/hls/de/master.m3u8"),
    ("tagesschau24", "https://tagesschau.akamaized.net/hls/live/2020115/tagesschau/tagesschau_1/master.m3u8"),
    ("phoenix", "https://zdf-hls-19.akamaized.net/hls/live/2016502/de/high/master.m3u8"),
    ("SWR BW", "https://swrbwd-hls.akamaized.net/hls/live/2018672/swrbwd/master.m3u8"),
    ("ARD alpha", "https://mcdn.br.de/br/fs/ard_alpha/hls/de/master.m3u8"),
    ("ZDF", "https://zdf-hls-15.akamaized.net/hls/live/2016498/de/high/master.m3u8"),
    ("3sat", "https://zdf-hls-18.akamaized.net/hls/live/2016501/dach/high/master.m3u8"),
]

DEFAULT_SETTINGS = {
    "keep_recordings_days": "14",
    "keep_clips_days": "30",
    "min_free_gb": "2",     # darunter werden Aufnahmen automatisch gestoppt
    "warn_free_gb": "20",   # darunter zeigt die Oberfläche eine Warnung
}


def init() -> None:
    global _conn
    REC_DIR.mkdir(parents=True, exist_ok=True)
    CLIP_DIR.mkdir(parents=True, exist_ok=True)
    _conn = sqlite3.connect(DATA / "clip.db", check_same_thread=False)
    _conn.row_factory = sqlite3.Row
    with _lock:
        _conn.executescript(SCHEMA)
        if not _conn.execute("SELECT 1 FROM channels LIMIT 1").fetchone():
            for i, (name, url) in enumerate(DEFAULT_CHANNELS):
                _conn.execute("INSERT INTO channels(name,url,sort) VALUES(?,?,?)", (name, url, i))
        for k, v in DEFAULT_SETTINGS.items():
            _conn.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
        _conn.commit()


def q(sql: str, args: tuple = ()) -> list[dict]:
    with _lock:
        rows = [dict(r) for r in _conn.execute(sql, args).fetchall()]
        _conn.commit()
        return rows


def q1(sql: str, args: tuple = ()) -> dict | None:
    rows = q(sql, args)
    return rows[0] if rows else None


def x(sql: str, args: tuple = ()) -> int:
    with _lock:
        cur = _conn.execute(sql, args)
        _conn.commit()
        return cur.lastrowid


def setting(key: str) -> float:
    row = q1("SELECT value FROM settings WHERE key=?", (key,))
    return float(row["value"] if row else DEFAULT_SETTINGS[key])


def settings() -> dict:
    return {r["key"]: float(r["value"]) for r in q("SELECT key,value FROM settings")}


def set_setting(key: str, value: float) -> None:
    x("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
      (key, str(value)))
