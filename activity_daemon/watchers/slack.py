"""
watchers/slack.py — Detect Slack Huddle join via OS-level signals.

Strategy (macOS / Linux):
  Primary  — Slack process family has >= UDP_THRESHOLD active UDP connections
             with remote addresses (WebRTC audio streams from Huddle).
  Secondary — lsof scan of ALL Slack-family processes for any audio-related
              file handle (CoreAudio IPC, ALSA, PulseAudio, etc.).

The primary signal alone is enough to fire; the secondary is used to
boost confidence and is logged for debugging. Both can be tuned via config.

Sustain window: signal must be present for `sustain_seconds` consecutive
seconds before the event fires — prevents false positives from brief UDP bursts
(e.g. Slack background calls, GIF previews, etc.).
"""

import logging
import platform
import re
import subprocess
import threading
import time
import queue
from datetime import datetime

try:
    import psutil
    PSUTIL_OK = True
except ImportError:
    PSUTIL_OK = False

log = logging.getLogger(__name__)
SYSTEM = platform.system()   # 'Darwin' | 'Linux'

# Process name fragments that belong to the Slack family on macOS / Linux.
# macOS spawns several helpers: "Slack Helper", "Slack Helper (GPU)",
# "Slack Helper (Plugin)", "Slack Helper (Renderer)" — the renderer
# is typically the one that owns audio + network.
SLACK_NAME_FRAGMENTS = ("Slack", "slack")


# ── Process discovery ─────────────────────────────────────────────────────────

def _slack_pids() -> list[int]:
    """Return PIDs of all Slack-family processes."""
    if not PSUTIL_OK:
        return []
    pids = []
    for proc in psutil.process_iter(["name", "pid"]):
        try:
            name = proc.info.get("name") or ""
            if any(f in name for f in SLACK_NAME_FRAGMENTS):
                pids.append(proc.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return pids


# ── Signal 1: UDP connections (WebRTC) ───────────────────────────────────────

def _udp_connection_count(pids: list[int]) -> int:
    """
    Count UDP sockets with a real remote address across all Slack PIDs.
    A Huddle typically opens 5-15 such connections; idle Slack has 0-1.
    """
    total = 0
    for pid in pids:
        try:
            conns = psutil.Process(pid).net_connections(kind="udp")
            total += sum(
                1 for c in conns
                if c.raddr and c.raddr.ip not in ("", "0.0.0.0", "::")
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            pass
    return total


# ── Signal 2: Audio device access ────────────────────────────────────────────

# Keywords that appear in lsof output when a process owns an audio stream
_AUDIO_KEYWORDS = re.compile(
    r"(coreaudio|audiod|appleav|avconference|audio|CoreAudio|snd|pulse|pipewire)",
    re.IGNORECASE,
)


def _slack_has_audio_macos(pids: list[int]) -> bool:
    """
    Use `lsof -c Slack` to scan ALL Slack-family processes at once for
    CoreAudio IPC sockets. This catches Slack Helper processes that psutil
    might not enumerate individually on some macOS versions.
    """
    try:
        # -c matches process names that START with the string
        result = subprocess.run(
            ["lsof", "-c", "Slack", "-a"],
            capture_output=True, text=True, timeout=8,
        )
        return bool(_AUDIO_KEYWORDS.search(result.stdout))
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False


def _slack_has_audio_linux(pids: list[int]) -> bool:
    """Check /proc/<pid>/fd symlinks for audio device references."""
    import os
    for pid in pids:
        try:
            fd_dir = f"/proc/{pid}/fd"
            for fd in os.listdir(fd_dir):
                try:
                    link = os.readlink(os.path.join(fd_dir, fd))
                    if _AUDIO_KEYWORDS.search(link):
                        return True
                except OSError:
                    pass
        except (PermissionError, FileNotFoundError):
            pass
    return False


def _slack_has_audio(pids: list[int]) -> bool:
    if SYSTEM == "Darwin":
        return _slack_has_audio_macos(pids)
    if SYSTEM == "Linux":
        return _slack_has_audio_linux(pids)
    return False


# ── Combined detection ────────────────────────────────────────────────────────

def _is_in_huddle(pids: list[int], udp_threshold: int) -> tuple[bool, str]:
    """
    Returns (in_huddle: bool, reason: str) for debug logging.
    Decision: UDP count alone is sufficient to declare a Huddle.
    Audio signal is checked as a confidence boost but not required,
    since CoreAudio IPC is not always visible via lsof on all macOS versions.
    """
    udp = _udp_connection_count(pids)
    audio = _slack_has_audio(pids)

    if udp >= udp_threshold:
        reason = f"udp={udp}>={udp_threshold}, audio={audio}"
        return True, reason

    return False, f"udp={udp}<{udp_threshold}, audio={audio}"


# ── Watcher thread ────────────────────────────────────────────────────────────

class SlackHuddleWatcher(threading.Thread):
    """
    Polls every `poll_interval` seconds. Fires exactly one event on the queue
    when a Huddle *starts* (leading edge only). Uses a sustain window to avoid
    transient false positives.
    """

    def __init__(
        self,
        event_queue: queue.Queue,
        poll_interval: int = 15,
        sustain_seconds: int = 10,
        udp_threshold: int = 3,
        end_sustain_seconds: int = 300,
    ):
        super().__init__(daemon=True, name="SlackHuddleWatcher")
        self.event_queue      = event_queue
        self.poll_interval    = poll_interval
        self.sustain_secs     = sustain_seconds
        self.udp_threshold    = udp_threshold
        self.end_sustain_secs = end_sustain_seconds  # 5 min default

        self._in_huddle    = False
        self._signal_since: float | None = None
        self._end_since:    float | None = None   # when signal first went absent
        self._shutdown     = threading.Event()

    def stop(self) -> None:
        self._shutdown.set()

    def run(self) -> None:
        log.info(
            "SlackHuddleWatcher started — poll=%ds sustain=%ds end_sustain=%ds udp_thresh=%d",
            self.poll_interval, self.sustain_secs, self.end_sustain_secs, self.udp_threshold,
        )
        if not PSUTIL_OK:
            log.error("psutil not installed — Slack watcher disabled. Run: pip install psutil")
            return

        while not self._shutdown.is_set():
            try:
                self._tick()
            except Exception as exc:
                log.warning("SlackHuddleWatcher tick error: %s", exc, exc_info=True)
            self._shutdown.wait(self.poll_interval)

    def _tick(self) -> None:
        pids = _slack_pids()

        if not pids:
            if self._in_huddle:
                log.info("Slack not running — resetting huddle state")
                self._in_huddle = False
            self._signal_since = None
            return

        in_huddle, reason = _is_in_huddle(pids, self.udp_threshold)
        log.debug("Slack tick: pids=%s %s in_huddle=%s", pids, reason, self._in_huddle)

        if in_huddle:
            now = time.monotonic()
            # Signal is present — cancel any pending end timer
            if self._end_since is not None:
                log.debug("Slack: signal recovered — cancelling end timer")
                self._end_since = None

            if self._signal_since is None:
                self._signal_since = now
                log.debug("Slack: huddle signal first seen — sustain timer started")

            elapsed   = now - self._signal_since
            sustained = elapsed >= self.sustain_secs

            if sustained and not self._in_huddle:
                self._in_huddle = True
                started_at = datetime.now().strftime("%Y-%m-%d %H:%M")
                log.info("Slack Huddle detected (%s)", reason)
                self.event_queue.put({
                    "source":      "slack_huddle",
                    "type":        "Meeting",
                    "title":       f"Slack Huddle {started_at}",
                    "description": "",
                    "ticket":      "",
                    "category":    "",
                    "status":      "",
                    "started_at":  started_at,
                })
        else:
            # Signal is absent — only declare "ended" after 5 minutes of absence
            now = time.monotonic()
            if self._in_huddle:
                if self._end_since is None:
                    self._end_since = now
                    log.debug("Slack: signal lost — end sustain timer started (%.0fs required)",
                              self.end_sustain_secs)
                elif now - self._end_since >= self.end_sustain_secs:
                    log.info("Slack Huddle ended (signal absent for %.0fs)",
                             now - self._end_since)
                    self._in_huddle    = False
                    self._signal_since = None
                    self._end_since    = None
                # else: still within the 5-min window — don't reset yet
            else:
                # Was never in a huddle — just clear start timer
                self._signal_since = None
                self._end_since    = None
