"""
watchers/github.py — Poll the GitHub REST API for:

  • New Pull Requests opened by the configured user          → type "Task"
  • New PR review comments left by the user on OTHER PRs    → type "Reviews"
  • New commits pushed to user's PRs that have a pending
    CHANGES_REQUESTED review                                → type "Resolve comments"

    The "Resolve comments" heuristic: when a reviewer requests changes on your
    PR and you push a new commit afterwards, that commit is almost certainly
    addressing those review comments.

Uses per-repo ISO-8601 cursors stored in state.db to avoid re-processing
events across daemon restarts.
"""

import logging
import re
import threading
import queue
from datetime import datetime, timezone

import requests

from .. import config as cfg
from .. import state

log = logging.getLogger(__name__)

GITHUB_API = "https://api.github.com"
PER_PAGE   = 50


# ── HTTP helpers ──────────────────────────────────────────────────────────────

def _headers(token: str) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _get(path: str, token: str, **params) -> list | dict | None:
    url = path if path.startswith("http") else f"{GITHUB_API}{path}"
    try:
        resp = requests.get(url, headers=_headers(token),
                            params=params, timeout=15)
        if resp.status_code == 401:
            log.error("GitHub: invalid token (401)")
            return None
        if resp.status_code == 403:
            log.warning("GitHub: rate limited (403). Reset: %s",
                        resp.headers.get("X-RateLimit-Reset", "?"))
            return None
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException as exc:
        log.warning("GitHub API error: %s", exc)
        return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


_TICKET_RE = re.compile(r"([A-Z][A-Z0-9]+-\d+)", re.IGNORECASE)


def _extract_ticket(branch_name: str) -> str | None:
    m = _TICKET_RE.search(branch_name)
    return m.group(1).upper() if m else None


# ── 1. New PRs ────────────────────────────────────────────────────────────────

def _check_new_prs(repo: str, username: str, token: str,
                   event_queue: queue.Queue, since: str) -> str:
    data = _get(f"/repos/{repo}/pulls", token,
                state="all", sort="created", direction="desc", per_page=PER_PAGE)
    if not data:
        return since

    since_dt = _parse_iso(since)
    latest   = since

    for pr in data:
        created_at = pr.get("created_at", "")
        if not created_at:
            continue
        pr_dt = _parse_iso(created_at)
        if pr_dt <= since_dt:
            break

        author = (pr.get("user") or {}).get("login", "")
        if author.lower() != username.lower():
            continue

        branch = pr.get("head", {}).get("ref", "")
        ticket = _extract_ticket(branch) or pr.get("html_url", "")

        event = {
            "source":      "github_pr",
            "type":        "Task",
            "title":       pr.get("title", f"PR #{pr['number']}"),
            "description": pr.get("body") or "",
            "ticket":      ticket,
            "category":    "",
            "status":      "IN_PROGRESS",
            "pr_url":      pr.get("html_url", ""),
            "repo":        repo,
        }
        eid = state.save_event(event, "github_pr")
        if eid:
            log.info("GitHub: new PR — %s", pr.get("title"))
            event["_event_id"] = eid
            event_queue.put(event)

        if latest == since or pr_dt > _parse_iso(latest):
            latest = created_at

    return latest or since


# ── 2. PR review comments on OTHER people's PRs ───────────────────────────────

def _check_pr_comments(repo: str, username: str, token: str,
                       event_queue: queue.Queue, since: str) -> str:
    data = _get(f"/repos/{repo}/pulls/comments", token,
                sort="created", direction="desc", since=since, per_page=PER_PAGE)
    if not data:
        return since

    since_dt  = _parse_iso(since)
    latest    = since
    pr_author_cache: dict[str, str] = {}

    for comment in data:
        created_at = comment.get("created_at", "")
        if not created_at:
            continue
        cmt_dt = _parse_iso(created_at)
        if cmt_dt <= since_dt:
            break

        commenter = (comment.get("user") or {}).get("login", "")
        if commenter.lower() != username.lower():
            continue

        pr_url = comment.get("pull_request_url", "")
        if pr_url not in pr_author_cache:
            pr_data = _get(pr_url, token)
            pr_author_cache[pr_url] = (
                (pr_data or {}).get("user", {}).get("login", "").lower()
            )

        # Skip comments on your own PRs
        if pr_author_cache.get(pr_url) == username.lower():
            continue

        pr_html = comment.get("html_url", "").split("#")[0]
        event = {
            "source":      "github_comment",
            "type":        "Reviews",
            "title":       f"Reviewed PR in {repo}",
            "description": "",
            "ticket":      pr_html,
            "category":    "",
            "status":      "",
            "pr_url":      pr_html,
            "repo":        repo,
        }
        eid = state.save_event(event, "github_comment")
        if eid:
            log.info("GitHub: PR review comment in %s", repo)
            event["_event_id"] = eid
            event_queue.put(event)

        if latest == since or cmt_dt > _parse_iso(latest):
            latest = created_at

    return latest or since


# ── 3. Resolve comments — new commits on PRs with CHANGES_REQUESTED ──────────

def _check_resolve_comments(repo: str, username: str, token: str,
                             event_queue: queue.Queue) -> None:
    """
    For each open PR authored by the user that has at least one
    CHANGES_REQUESTED review, check if new commits have been pushed since
    the last time we checked. If so, fire a "Resolve comments" event.

    State key: f"github_resolve_sha:{repo}:{pr_number}"  →  last seen SHA
    """
    prs = _get(f"/repos/{repo}/pulls", token,
               state="open", per_page=PER_PAGE)
    if not prs:
        return

    for pr in prs:
        author = (pr.get("user") or {}).get("login", "")
        if author.lower() != username.lower():
            continue

        pr_number = pr["number"]
        pr_title  = pr.get("title", f"PR #{pr_number}")
        pr_html   = pr.get("html_url", "")
        branch    = pr.get("head", {}).get("ref", "")
        ticket    = _extract_ticket(branch) or pr_html

        # Check if there's at least one CHANGES_REQUESTED review
        reviews = _get(f"/repos/{repo}/pulls/{pr_number}/reviews", token,
                       per_page=PER_PAGE)
        if not reviews:
            continue

        has_changes_requested = any(
            r.get("state") == "CHANGES_REQUESTED" for r in reviews
        )
        if not has_changes_requested:
            continue

        # Get latest commit on this PR
        commits = _get(f"/repos/{repo}/pulls/{pr_number}/commits", token,
                       per_page=1)
        if not commits:
            continue

        latest_sha = commits[-1].get("sha", "")
        if not latest_sha:
            continue

        cursor_key  = f"github_resolve_sha:{repo}:{pr_number}"
        stored_sha  = state.get_cursor(cursor_key)

        if stored_sha is None:
            # First time we see this PR — store SHA, don't fire yet
            state.set_cursor(cursor_key, latest_sha)
            log.debug("GitHub: tracking resolve-comments for PR #%d (%s)",
                      pr_number, pr_title)
            continue

        if latest_sha == stored_sha:
            # No new commits since last check
            continue

        # New commit on a PR with CHANGES_REQUESTED → "Resolve comments"
        state.set_cursor(cursor_key, latest_sha)

        event = {
            "source":      "github_resolve",
            "type":        "Resolve comments",
            "title":       pr_title,
            "description": f"Pushed fix to PR: {pr_html}",
            "ticket":      ticket,
            "category":    "",
            "status":      "",
            "pr_url":      pr_html,
            "repo":        repo,
        }
        eid = state.save_event(event, "github_resolve")
        if eid:
            log.info("GitHub: resolve-comments push on PR #%d — %s",
                     pr_number, pr_title)
            event["_event_id"] = eid
            event_queue.put(event)


# ── Watcher thread ────────────────────────────────────────────────────────────

class GitHubWatcher(threading.Thread):
    """
    Polls GitHub every `poll_interval` seconds across all configured repos.
    Checks for: new PRs, review comments on others' PRs, and resolve-comment
    pushes on user's own PRs that have change requests.
    """

    def __init__(self, event_queue: queue.Queue, poll_interval: int = 120):
        super().__init__(daemon=True, name="GitHubWatcher")
        self.event_queue  = event_queue
        self.poll_interval = poll_interval
        self._shutdown    = threading.Event()

    def stop(self) -> None:
        self._shutdown.set()

    def run(self) -> None:
        state.init_db()
        log.info("GitHubWatcher started (poll=%ds)", self.poll_interval)
        while not self._shutdown.is_set():
            try:
                self._poll_all()
            except Exception as exc:
                log.warning("GitHubWatcher error: %s", exc, exc_info=True)
            self._shutdown.wait(self.poll_interval)

    def _poll_all(self) -> None:
        c        = cfg.load()
        token    = c["github"].get("token", "")
        username = c["github"].get("username", "")
        repos    = c["github"].get("repos", [])

        if not token:
            log.debug("GitHub token not set — skipping poll")
            return
        if not username:
            log.debug("GitHub username not set — skipping poll")
            return
        if not repos:
            log.debug("No repos configured — skipping poll")
            return

        for repo in repos:
            try:
                self._poll_repo(repo, username, token)
            except Exception as exc:
                log.warning("GitHub: error polling %s: %s", repo, exc)

    def _poll_repo(self, repo: str, username: str, token: str) -> None:
        pr_key  = f"github_pr_cursor:{repo}"
        cmt_key = f"github_cmt_cursor:{repo}"

        pr_since  = state.get_cursor(pr_key)  or "2020-01-01T00:00:00Z"
        cmt_since = state.get_cursor(cmt_key) or "2020-01-01T00:00:00Z"

        new_pr  = _check_new_prs(repo, username, token, self.event_queue, pr_since)
        new_cmt = _check_pr_comments(repo, username, token, self.event_queue, cmt_since)
        _check_resolve_comments(repo, username, token, self.event_queue)

        if new_pr  != pr_since:
            state.set_cursor(pr_key, new_pr)
        if new_cmt != cmt_since:
            state.set_cursor(cmt_key, new_cmt)
