"""
notifier.py — Consume events from the shared queue and fire a desktop
              notification banner. No form is launched automatically.

              macOS: uses osascript. On click it opens Terminal running
                     `activity-daemon review` so the user can fill in details.
              Linux: uses notify-send (libnotify).

              The user reviews and logs events by running:
                  activity-daemon review
"""

import logging
import platform
import queue
import subprocess
import threading
import time

from . import state

log    = logging.getLogger(__name__)
SYSTEM = platform.system()

SOURCE_SUBTITLES = {
    "github_pr":      "New Pull Request",
    "github_comment": "PR Review Comment",
    "github_resolve": "Resolve Comments push",
    "slack_huddle":   "Slack Huddle joined",
}


# ── macOS helpers ─────────────────────────────────────────────────────────────

def _open_terminal_with_review_macos() -> None:
    """Open a new Terminal window running `activity-daemon review`."""
    script = (
        'tell application "Terminal"\n'
        '    activate\n'
        '    do script "activity-daemon review"\n'
        'end tell'
    )
    try:
        subprocess.Popen(["osascript", "-e", script])
    except FileNotFoundError:
        pass


def _notify_macos(title: str, subtitle: str, body: str) -> None:
    """
    Send a banner notification. On macOS 11+ clicking the notification
    doesn't have a reliable callback without a signed app, so we also
    open Terminal automatically after a short delay so the review prompt
    appears without the user having to do anything extra.
    """
    script = (
        f'display notification "{body}" '
        f'with title "{title}" subtitle "{subtitle}"'
    )
    try:
        subprocess.run(["osascript", "-e", script], timeout=5, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass

    # Give the user 4 seconds to see the banner, then open the review terminal
    def _delayed_open():
        time.sleep(4)
        _open_terminal_with_review_macos()

    threading.Thread(target=_delayed_open, daemon=True).start()


# ── Linux helper ──────────────────────────────────────────────────────────────

def _notify_linux(title: str, body: str) -> None:
    try:
        subprocess.run(
            ["notify-send", "--app-name=ActivityDaemon",
             "--icon=appointment-new", title, body],
            timeout=5, check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass


# ── Dispatch ──────────────────────────────────────────────────────────────────

def send_notification(event_data: dict) -> None:
    source   = event_data.get("source", "")
    subtitle = SOURCE_SUBTITLES.get(source, "Activity detected")
    title    = event_data.get("title", "New activity")
    body     = f"{title} — run: activity-daemon review"

    if SYSTEM == "Darwin":
        _notify_macos("Activity Logger", subtitle, body)
    elif SYSTEM == "Linux":
        _notify_linux(f"Activity Logger — {subtitle}", body)
    else:
        log.debug("Desktop notifications not implemented for %s", SYSTEM)


# ── Notifier thread ───────────────────────────────────────────────────────────

class Notifier(threading.Thread):
    """
    Drains the shared event_queue. For each new event:
      1. Saves to state.db (dedup — silently drops duplicates).
      2. Fires a desktop notification banner.
      3. Opens a Terminal with `activity-daemon review` after a short delay
         (macOS only) so the user can immediately fill in details.
    """

    def __init__(self, event_queue: queue.Queue):
        super().__init__(daemon=True, name="Notifier")
        self.event_queue = event_queue
        self._shutdown   = threading.Event()
        self._seen: set[str] = set()   # prevent double-opening for same event

    def stop(self) -> None:
        self._shutdown.set()

    def run(self) -> None:
        state.init_db()
        log.info("Notifier started")

        while not self._shutdown.is_set():
            try:
                event_data = self.event_queue.get(timeout=1)
            except queue.Empty:
                continue
            try:
                self._handle(event_data)
            except Exception as exc:
                log.warning("Notifier error: %s", exc, exc_info=True)

    def _handle(self, event_data: dict) -> None:
        # Pop internal routing key (pre-assigned by watcher)
        event_id = event_data.pop("_event_id", None)

        if event_id is None:
            event_id = state.save_event(event_data, event_data.get("source", "unknown"))

        if event_id is None:
            log.debug("Notifier: duplicate event — skipping")
            return

        if event_id in self._seen:
            log.debug("Notifier: already notified for %s — skipping", event_id)
            return

        self._seen.add(event_id)
        log.info("Notifier: firing for event %s — %s", event_id, event_data.get("title"))
        send_notification(event_data)

        # Clean up tracking set after 10 minutes
        def _cleanup():
            time.sleep(600)
            self._seen.discard(event_id)

        threading.Thread(target=_cleanup, daemon=True).start()
