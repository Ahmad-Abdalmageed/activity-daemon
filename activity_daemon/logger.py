"""
logger.py — Write entries to the CSV activity log in the same format as the
            original bash CLI, so both tools share the same file seamlessly.
"""

import csv
import os
from pathlib import Path
from datetime import date

from . import config as cfg


# ── Helpers ───────────────────────────────────────────────────────────────────

def _log_path() -> Path:
    return Path(os.path.expanduser(cfg.get("log_file", "~/.activity_log.csv")))


def _ensure_header(path: Path) -> None:
    """Create the CSV with a header row if it doesn't exist yet."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["id", "date", "type", "title", "description",
                             "ticket", "category", "status"])


def _next_id(path: Path) -> int:
    """Read the last row and return its id + 1 (or 1 for empty files)."""
    try:
        with open(path, "r", newline="") as f:
            rows = list(csv.reader(f))
        # rows[0] is header; rows[1:] are data
        if len(rows) <= 1:
            return 1
        last = rows[-1]
        return int(last[0]) + 1
    except (FileNotFoundError, ValueError, IndexError):
        return 1


# ── Public API ────────────────────────────────────────────────────────────────

VALID_TYPES = {"Task", "Meeting", "Resolve comments", "Reviews"}
VALID_STATUSES = {"DONE", "IN_PROGRESS", ""}


def write_entry(
    *,
    entry_type: str,
    title: str,
    description: str = "",
    ticket: str = "",
    category: str = "",
    status: str = "",
    entry_date: str | None = None,
) -> int:
    """
    Append one row to the CSV and return the assigned ID.

    Raises ValueError for invalid type / status combinations.
    """
    if entry_type not in VALID_TYPES:
        raise ValueError(f"Invalid type '{entry_type}'. Must be one of: {VALID_TYPES}")

    if entry_type == "Task":
        if not description:
            raise ValueError("description is required for type 'Task'")
        if not ticket:
            raise ValueError("ticket is required for type 'Task'")
        if not category:
            raise ValueError("category is required for type 'Task'")
        if status not in ("DONE", "IN_PROGRESS"):
            raise ValueError("status must be DONE or IN_PROGRESS for type 'Task'")

    if status and status not in VALID_STATUSES:
        raise ValueError(f"Invalid status '{status}'. Must be DONE or IN_PROGRESS")

    log_path = _log_path()
    _ensure_header(log_path)
    entry_id = _next_id(log_path)
    row_date = entry_date or date.today().isoformat()

    with open(log_path, "a", newline="") as f:
        writer = csv.writer(f)
        writer.writerow([entry_id, row_date, entry_type, title,
                         description, ticket, category, status])

    return entry_id


def get_categories() -> list[str]:
    """Return a sorted list of unique categories already in the log."""
    log_path = _log_path()
    if not log_path.exists():
        return []
    categories = set()
    try:
        with open(log_path, "r", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                cat = row.get("category", "").strip()
                if cat:
                    categories.add(cat)
    except Exception:
        pass
    return sorted(categories)
