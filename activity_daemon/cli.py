"""
cli.py — The `activity-daemon` command-line interface.

Commands
────────
  activity-daemon start              Start the background daemon
  activity-daemon stop               Stop the daemon
  activity-daemon restart            Restart the daemon
  activity-daemon status             Show running status + config summary

  activity-daemon config show        Print current config
  activity-daemon config github-token  Prompt for (or set) the GitHub token
  activity-daemon config github-user   Set GitHub username
  activity-daemon config repos add <owner/repo>
  activity-daemon config repos remove <owner/repo>
  activity-daemon config repos list
  activity-daemon config slack enable
  activity-daemon config slack disable

  activity-daemon logs [--lines N]   Tail the daemon log
  activity-daemon review             Interactively review pending (un-confirmed) events
"""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import click
import yaml

from . import config as cfg, state

DAEMON_DIR = Path.home() / ".activity-daemon"
PID_FILE   = DAEMON_DIR / "daemon.pid"
LOG_FILE   = DAEMON_DIR / "daemon.log"


# ── PID helpers ───────────────────────────────────────────────────────────────

def _read_pid() -> int | None:
    try:
        return int(PID_FILE.read_text().strip())
    except (FileNotFoundError, ValueError):
        return None


def _is_running(pid: int | None = None) -> bool:
    if pid is None:
        pid = _read_pid()
    if pid is None:
        return False
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


# ── Root group ────────────────────────────────────────────────────────────────

@click.group()
def main():
    """Activity Daemon — auto-log GitHub PRs, PR reviews and Slack Huddles."""
    pass


# ── Lifecycle ─────────────────────────────────────────────────────────────────

@main.command()
def start():
    """Start the activity daemon in the background."""
    pid = _read_pid()
    if _is_running(pid):
        click.echo(click.style(f"⚠  Daemon is already running (PID {pid}).", fg="yellow"))
        return

    # Clean up a stale PID file left by a crashed/killed process
    if pid and not _is_running(pid):
        click.echo(click.style(f"  Cleaning up stale PID file (PID {pid} is gone).", fg="yellow"))
        PID_FILE.unlink(missing_ok=True)

    c = cfg.load()
    warnings = []
    if not c["github"].get("token"):
        warnings.append("GitHub token not set  →  activity-daemon config github-token")
    if not c["github"].get("username"):
        warnings.append("GitHub username not set  →  activity-daemon config github-user <username>")
    if not c["github"].get("repos"):
        warnings.append("No repos configured  →  activity-daemon config repos add <owner/repo>")
    for w in warnings:
        click.echo(click.style(f"  ⚠  {w}", fg="yellow"))

    DAEMON_DIR.mkdir(parents=True, exist_ok=True)

    # stdout/stderr intentionally discarded — the daemon writes its own log
    # via FileHandler in _setup_logging(). Redirecting stdout here too would
    # cause every log line to appear twice in the file.
    proc = subprocess.Popen(
        [sys.executable, "-m", "activity_daemon.daemon"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )

    # Wait briefly to confirm it didn't crash immediately
    time.sleep(1.2)
    if not _is_running(proc.pid):
        click.echo(click.style("✗  Daemon failed to start. Check logs:", fg="red"))
        click.echo(f"   {LOG_FILE}")
        return

    click.echo(click.style(f"✓  Daemon started (PID {proc.pid})", fg="green"))


@main.command()
def stop():
    """Stop the activity daemon."""
    pid = _read_pid()
    if not _is_running(pid):
        click.echo(click.style("⚠  Daemon is not running.", fg="yellow"))
        if PID_FILE.exists():
            PID_FILE.unlink()
        return

    os.kill(pid, signal.SIGTERM)
    # Wait up to 6 s for clean exit
    for _ in range(12):
        if not _is_running(pid):
            break
        time.sleep(0.5)
    else:
        click.echo(click.style("⚠  Daemon didn't stop cleanly — sending SIGKILL", fg="yellow"))
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    PID_FILE.unlink(missing_ok=True)
    click.echo(click.style(f"✓  Daemon stopped (PID {pid})", fg="green"))


@main.command()
@click.pass_context
def restart(ctx):
    """Restart the activity daemon."""
    ctx.invoke(stop)
    time.sleep(0.5)
    ctx.invoke(start)


@main.command()
def status():
    """Show daemon status and active configuration."""
    pid = _read_pid()
    running = _is_running(pid)

    if running:
        click.echo(click.style(f"● Daemon running  (PID {pid})", fg="green"))
    else:
        click.echo(click.style("○ Daemon stopped", fg="red"))

    c = cfg.load()
    click.echo("")
    click.echo(click.style("Configuration", bold=True))
    click.echo(f"  Log file  : {c['log_file']}")
    click.echo(f"  Config    : {cfg.CONFIG_PATH}")
    click.echo(f"  State DB  : {DAEMON_DIR / 'state.db'}")
    click.echo(f"  Daemon log: {LOG_FILE}")

    click.echo("")
    click.echo(click.style("GitHub", bold=True))
    token_set = bool(c["github"].get("token"))
    click.echo(f"  Token     : {'✓ set' if token_set else click.style('✗ not set', fg='red')}")
    click.echo(f"  Username  : {c['github'].get('username') or click.style('not set', fg='yellow')}")
    repos = c["github"].get("repos", [])
    if repos:
        click.echo(f"  Repos     : {', '.join(repos)}")
    else:
        click.echo(f"  Repos     : {click.style('none configured', fg='yellow')}")
    click.echo(f"  Poll every: {c['github']['poll_interval_seconds']}s")

    click.echo("")
    click.echo(click.style("Slack", bold=True))
    slack_enabled = c["slack"].get("enabled", True)
    click.echo(f"  Huddle detection: {'enabled' if slack_enabled else click.style('disabled', fg='yellow')}")
    if slack_enabled:
        click.echo(f"  Poll every : {c['slack']['poll_interval_seconds']}s")
        click.echo(f"  Sustain    : {c['slack']['sustain_seconds']}s")
        click.echo(f"  UDP thresh : {c['slack']['udp_threshold']}")


# ── Config sub-group ──────────────────────────────────────────────────────────

@main.group()
def config():
    """View and modify daemon configuration."""
    pass


@config.command("show")
def config_show():
    """Print the full config file contents."""
    c = cfg.load()
    # Mask token
    display = dict(c)
    if display.get("github", {}).get("token"):
        display["github"] = dict(display["github"])
        display["github"]["token"] = "***" + c["github"]["token"][-4:]
    click.echo(yaml.dump(display, default_flow_style=False, sort_keys=False))


@config.command("github-token")
@click.option("--token", default=None, help="Token value (prompted if omitted)")
def config_github_token(token):
    """Set your GitHub personal access token."""
    if not token:
        token = click.prompt(
            "GitHub personal access token",
            hide_input=True,
            confirmation_prompt=False,
        )
    cfg.set_value("github.token", token.strip())
    click.echo(click.style("✓  GitHub token saved.", fg="green"))


@config.command("github-user")
@click.argument("username")
def config_github_user(username):
    """Set your GitHub username."""
    cfg.set_value("github.username", username.strip())
    click.echo(click.style(f"✓  GitHub username set to '{username}'.", fg="green"))


# ── config repos sub-group ────────────────────────────────────────────────────

@config.group("repos")
def config_repos():
    """Manage the list of GitHub repos to watch."""
    pass


@config_repos.command("add")
@click.argument("repo")
def repos_add(repo):
    """Add a repo to the watch list (format: owner/repo)."""
    if "/" not in repo:
        click.echo(click.style("✗  Repo must be in 'owner/repo' format.", fg="red"))
        sys.exit(1)
    if cfg.repos_add(repo):
        click.echo(click.style(f"✓  Added '{repo}'.", fg="green"))
        click.echo("   Restart the daemon to apply: activity-daemon restart")
    else:
        click.echo(click.style(f"⚠  '{repo}' is already in the watch list.", fg="yellow"))


@config_repos.command("remove")
@click.argument("repo")
def repos_remove(repo):
    """Remove a repo from the watch list."""
    if cfg.repos_remove(repo):
        click.echo(click.style(f"✓  Removed '{repo}'.", fg="green"))
        click.echo("   Restart the daemon to apply: activity-daemon restart")
    else:
        click.echo(click.style(f"⚠  '{repo}' was not in the watch list.", fg="yellow"))


@config_repos.command("list")
def repos_list():
    """List all currently watched repos."""
    repos = cfg.get("github.repos") or []
    if repos:
        click.echo(click.style("Watched repos:", bold=True))
        for r in repos:
            click.echo(f"  • {r}")
    else:
        click.echo(click.style("No repos configured.", fg="yellow"))
        click.echo("  Add one: activity-daemon config repos add owner/repo")


# ── Slack toggle ──────────────────────────────────────────────────────────────

@config.command("slack")
@click.argument("action", type=click.Choice(["enable", "disable"]))
def config_slack(action):
    """Enable or disable Slack Huddle detection."""
    enabled = action == "enable"
    cfg.slack_enable(enabled)
    verb = click.style("enabled", fg="green") if enabled else click.style("disabled", fg="yellow")
    click.echo(f"✓  Slack Huddle detection {verb}.")
    click.echo("   Restart the daemon to apply: activity-daemon restart")


# ── Logs ──────────────────────────────────────────────────────────────────────

@main.command()
@click.option("--lines", "-n", default=40, show_default=True,
              help="Number of log lines to show")
@click.option("--follow", "-f", is_flag=True, help="Follow the log (like tail -f)")
def logs(lines, follow):
    """Show recent daemon log output."""
    if not LOG_FILE.exists():
        click.echo(click.style("No log file found. Has the daemon ever been started?", fg="yellow"))
        return

    if follow:
        subprocess.run(["tail", f"-{lines}", "-f", str(LOG_FILE)])
    else:
        subprocess.run(["tail", f"-{lines}", str(LOG_FILE)])


# ── Review pending events ─────────────────────────────────────────────────────

@main.command()
def review():
    """Interactively review events that weren't confirmed yet (missed notifications)."""
    state.init_db()
    pending = state.get_pending_events()

    if not pending:
        click.echo(click.style("✓  No pending events.", fg="green"))
        return

    click.echo(click.style(f"  {len(pending)} pending event(s) to review.\n", bold=True))

    for event_id, event_data in pending:
        source = event_data.get("source", "unknown")
        etype  = event_data.get("type", "?")
        title  = event_data.get("title", "?")

        click.echo("─" * 60)
        click.echo(f"  Source : {source}")
        click.echo(f"  Type   : {etype}")
        click.echo(f"  Title  : {title}")
        if event_data.get("ticket"):
            click.echo(f"  Ticket : {event_data['ticket']}")
        click.echo("")

        action = click.prompt(
            "  [l]og, [s]kip, [o]pen form, [q]uit",
            default="l",
        ).strip().lower()

        if action == "q":
            click.echo("Exiting review.")
            break
        elif action == "s":
            state.update_event_status(event_id, "skipped")
            click.echo(click.style("  → Skipped", fg="yellow"))
        elif action == "o":
            # Launch the GUI form
            subprocess.run(
                [sys.executable, "-m", "activity_daemon.form", "--event-id", event_id]
            )
        elif action == "l":
            # Inline terminal logging for environments without GUI
            _inline_log(event_id, event_data)
        else:
            click.echo("  Unrecognised action — skipping.")

    click.echo("─" * 60)
    click.echo("Review complete.")


def _inline_log(event_id: str, event_data: dict) -> None:
    """Collect required fields in the terminal and write to CSV."""
    from . import logger

    etype = event_data.get("type", "Meeting")

    title = click.prompt("  Title", default=event_data.get("title", ""))
    desc  = click.prompt(
        "  Description" + (" (required)" if etype == "Task" else " (optional)"),
        default=event_data.get("description", ""),
    )
    ticket = click.prompt(
        "  Ticket / PR URL" + (" (required)" if etype == "Task" else " (optional)"),
        default=event_data.get("ticket", ""),
    )

    category = ""
    status   = ""
    if etype == "Task":
        cats = logger.get_categories()
        if cats:
            click.echo("  Known categories: " + ", ".join(cats))
        category = click.prompt("  Category (required)", default=event_data.get("category", ""))
        status = click.prompt(
            "  Status",
            type=click.Choice(["DONE", "IN_PROGRESS"]),
            default=event_data.get("status", "IN_PROGRESS"),
        )

    try:
        entry_id = logger.write_entry(
            entry_type=etype,
            title=title,
            description=desc,
            ticket=ticket,
            category=category,
            status=status,
        )
        state.update_event_status(event_id, "logged")
        click.echo(click.style(f"  ✓ Logged (ID: {entry_id})", fg="green"))
    except ValueError as exc:
        click.echo(click.style(f"  ✗ Validation error: {exc}", fg="red"))
