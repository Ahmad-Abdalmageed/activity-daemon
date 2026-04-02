"""
state.py — SQLite-backed state store for event deduplication, cursors, and pending queue.
"""

import sqlite3
import hashlib
import json
import threading
from datetime import datetime
from pathlib import Path

DAEMON_DIR = Path.home() / ".activity-daemon"
DB_PATH = DAEMON_DIR / "state.db"

_local = threading.local()


def _conn() -> sqlite3.Connection:
    """Return a per-thread SQLite connection (auto-creates if needed)."""
    if not hasattr(_local, "conn") or _local.conn is None:
        DAEMON_DIR.mkdir(parents=True, exist_ok=True)
        _local.conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
        _local.conn.row_factory = sqlite3.Row
    return _local.conn


def init_db() -> None:
    """Create tables if they don't exist yet."""
    db = _conn()
    db.executescript("""
        CREATE TABLE IF NOT EXISTS events (
            id          TEXT PRIMARY KEY,
            source      TEXT NOT NULL,
            detected_at TEXT NOT NULL,
            status      TEXT NOT NULL DEFAULT 'pending',
            data        TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS cursors (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
    """)
    db.commit()


# ── Fingerprinting ────────────────────────────────────────────────────────────

def _fingerprint(event_data: dict) -> str:
    """Stable hash of event contents used for dedup."""
    canonical = json.dumps(event_data, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(canonical.encode()).hexdigest()


# ── Event CRUD ────────────────────────────────────────────────────────────────

def save_event(event_data: dict, source: str) -> str | None:
    """
    Persist a new event.  Returns the event ID string, or None if it was
    already seen (duplicate).
    """
    eid = _fingerprint(event_data)
    db = _conn()
    existing = db.execute("SELECT id FROM events WHERE id = ?", (eid,)).fetchone()
    if existing:
        return None
    db.execute(
        "INSERT INTO events (id, source, detected_at, status, data) VALUES (?, ?, ?, 'pending', ?)",
        (eid, source, datetime.utcnow().isoformat(), json.dumps(event_data)),
    )
    db.commit()
    return eid


def get_event(event_id: str) -> tuple[dict | None, str | None]:
    """Return (event_data_dict, status) for an event ID, or (None, None)."""
    row = _conn().execute(
        "SELECT data, status FROM events WHERE id = ?", (event_id,)
    ).fetchone()
    if row:
        return json.loads(row["data"]), row["status"]
    return None, None


def update_event_status(event_id: str, status: str) -> None:
    """Update the status of an event ('pending', 'logged', 'skipped')."""
    db = _conn()
    db.execute("UPDATE events SET status = ? WHERE id = ?", (status, event_id))
    db.commit()


def get_pending_events() -> list[tuple[str, dict]]:
    """Return list of (event_id, event_data) for all pending events."""
    rows = _conn().execute(
        "SELECT id, data FROM events WHERE status = 'pending' ORDER BY detected_at"
    ).fetchall()
    return [(row["id"], json.loads(row["data"])) for row in rows]


def is_seen(event_data: dict) -> bool:
    """Return True if this event has already been saved (any status)."""
    eid = _fingerprint(event_data)
    return _conn().execute(
        "SELECT 1 FROM events WHERE id = ?", (eid,)
    ).fetchone() is not None


# ── Cursors (last-checked timestamps per source) ──────────────────────────────

def get_cursor(key: str) -> str | None:
    """Return the stored cursor value for a given key."""
    row = _conn().execute(
        "SELECT value FROM cursors WHERE key = ?", (key,)
    ).fetchone()
    return row["value"] if row else None


def set_cursor(key: str, value: str) -> None:
    """Upsert a cursor value."""
    db = _conn()
    db.execute(
        "INSERT OR REPLACE INTO cursors (key, value) VALUES (?, ?)", (key, value)
    )
    db.commit()
