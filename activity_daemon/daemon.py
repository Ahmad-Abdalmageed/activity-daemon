"""
daemon.py — Background process entry point.

Wires together:
  • SlackHuddleWatcher  (runs if slack.enabled = true)
  • GitHubWatcher       (runs if github.token is set)
  • Notifier            (always running, drains the shared queue)

Lifecycle is managed by cli.py via PID file in ~/.activity-daemon/daemon.pid.
"""

import logging
import os
import queue
import signal
import sys
import time
from pathlib import Path

from . import config as cfg, state
from .notifier import Notifier
from .watchers.slack import SlackHuddleWatcher
from .watchers.github import GitHubWatcher

DAEMON_DIR = Path.home() / ".activity-daemon"
PID_FILE   = DAEMON_DIR / "daemon.pid"
LOG_FILE   = DAEMON_DIR / "daemon.log"


def _setup_logging() -> None:
    DAEMON_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[
            logging.FileHandler(LOG_FILE),
            logging.StreamHandler(sys.stdout),
        ],
    )


def _write_pid() -> None:
    DAEMON_DIR.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(os.getpid()))


def _remove_pid() -> None:
    try:
        PID_FILE.unlink()
    except FileNotFoundError:
        pass


def run() -> None:
    _setup_logging()
    log = logging.getLogger("daemon")
    log.info("Activity daemon starting (PID: %d)", os.getpid())

    state.init_db()
    _write_pid()

    # Shared queue between watchers and notifier
    event_queue: queue.Queue = queue.Queue()

    # ── Start workers ─────────────────────────────────────────────────────────
    c = cfg.load()
    workers = []

    # Notifier always runs
    notifier = Notifier(event_queue)
    notifier.start()
    workers.append(notifier)
    log.info("Notifier started")

    # Slack watcher
    if c["slack"].get("enabled", True):
        slack_watcher = SlackHuddleWatcher(
            event_queue,
            poll_interval=c["slack"].get("poll_interval_seconds", 15),
            sustain_seconds=c["slack"].get("sustain_seconds", 10),
            udp_threshold=c["slack"].get("udp_threshold", 3),
        )
        slack_watcher.start()
        workers.append(slack_watcher)
        log.info("Slack Huddle watcher started")
    else:
        log.info("Slack watcher disabled in config")

    # GitHub watcher
    if c["github"].get("token"):
        github_watcher = GitHubWatcher(
            event_queue,
            poll_interval=c["github"].get("poll_interval_seconds", 120),
        )
        github_watcher.start()
        workers.append(github_watcher)
        log.info("GitHub watcher started")
    else:
        log.info("GitHub token not configured — GitHub watcher disabled")

    # ── Signal handling ───────────────────────────────────────────────────────
    stop_flag = [False]

    def _shutdown(signum, frame):
        log.info("Shutdown signal received (%s)", signum)
        stop_flag[0] = True

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    # ── Main loop ─────────────────────────────────────────────────────────────
    log.info("Activity daemon running. Watching for events...")
    try:
        while not stop_flag[0]:
            time.sleep(1)

            # Re-read config every 60 s to pick up live changes
            # (e.g. repos added/removed via CLI while daemon is running)
    except KeyboardInterrupt:
        pass
    finally:
        log.info("Stopping workers...")
        for w in workers:
            if hasattr(w, "stop"):
                w.stop()
        for w in workers:
            w.join(timeout=5)
        _remove_pid()
        log.info("Activity daemon stopped")


if __name__ == "__main__":
    run()
