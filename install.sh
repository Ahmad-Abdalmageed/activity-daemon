#!/usr/bin/env bash
# install.sh — Install the activity daemon and register it as a login service.
#
# Usage:
#   bash install.sh          # install + register autostart
#   bash install.sh --no-service   # install only (no autostart)

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NO_SERVICE=false
for arg in "$@"; do
  [[ "$arg" == "--no-service" ]] && NO_SERVICE=true
done

echo ""
echo "=== Activity Daemon Installer ==="
echo ""

# ── 1. Python 3.13 check ─────────────────────────────────────────────────────

PYTHON=$(command -v python3.13 || true)
if [[ -z "$PYTHON" ]]; then
  echo "✗  Python 3.13 is required but was not found."
  echo "   Install it via: brew install python@3.13"
  exit 1
fi

PY_VERSION=$("$PYTHON" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
echo "✓  Python $PY_VERSION found at $PYTHON"

# ── 2. Create virtual environment ────────────────────────────────────────────

VENV_DIR="$SCRIPT_DIR/venv"

if [[ ! -d "$VENV_DIR" ]]; then
  echo ""
  echo "Creating virtual environment at $VENV_DIR ..."
  "$PYTHON" -m venv "$VENV_DIR"
  echo "✓  Virtual environment created"
else
  echo "✓  Virtual environment already exists"
fi

# Use the venv's Python and pip from here on
VENV_PYTHON="$VENV_DIR/bin/python"
VENV_PIP="$VENV_DIR/bin/pip"

# ── 3. Install package into venv ─────────────────────────────────────────────

echo ""
echo "Installing Python dependencies..."
"$VENV_PIP" install --quiet --upgrade pip
"$VENV_PIP" install --quiet -e "$SCRIPT_DIR"
echo "✓  Package installed"

ACTIVITY_DAEMON_BIN="$VENV_DIR/bin/activity-daemon"

# ── 4. Create config if needed ───────────────────────────────────────────────

DAEMON_DIR="$HOME/.activity-daemon"
CONFIG="$DAEMON_DIR/config.yaml"
mkdir -p "$DAEMON_DIR"

if [[ ! -f "$CONFIG" ]]; then
  echo ""
  echo "Creating default config at $CONFIG ..."
  "$VENV_PYTHON" -c "from activity_daemon import config as c; c.save(c.load())"
  echo "✓  Config created"
else
  echo "✓  Config already exists at $CONFIG"
fi

# ── 5. Add venv bin to shell PATH ────────────────────────────────────────────

SHELL_RC=""
if [[ -f "$HOME/.zshrc" ]]; then
  SHELL_RC="$HOME/.zshrc"
elif [[ -f "$HOME/.bashrc" ]]; then
  SHELL_RC="$HOME/.bashrc"
fi

EXPORT_LINE="export PATH=\"$VENV_DIR/bin:\$PATH\""
if [[ -n "$SHELL_RC" ]] && ! grep -qF "$VENV_DIR/bin" "$SHELL_RC"; then
  echo "" >> "$SHELL_RC"
  echo "# activity-daemon" >> "$SHELL_RC"
  echo "$EXPORT_LINE" >> "$SHELL_RC"
  echo "✓  Added venv bin to $SHELL_RC"
  echo "   Run: source $SHELL_RC"
fi

# ── 6. Service registration ───────────────────────────────────────────────────

if [[ "$NO_SERVICE" == "true" ]]; then
  echo ""
  echo "Skipping service registration (--no-service)."
else
  OS="$(uname -s)"

  if [[ "$OS" == "Darwin" ]]; then
    # ── macOS: launchd ───────────────────────────────────────────────────────
    PLIST_DIR="$HOME/Library/LaunchAgents"
    PLIST="$PLIST_DIR/com.activitydaemon.plist"
    mkdir -p "$PLIST_DIR"

    cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.activitydaemon</string>

    <key>ProgramArguments</key>
    <array>
        <string>${ACTIVITY_DAEMON_BIN}</string>
        <string>start</string>
    </array>

    <key>RunAtLoad</key>
    <true/>

    <key>KeepAlive</key>
    <false/>

    <key>StandardOutPath</key>
    <string>${DAEMON_DIR}/launchd.log</string>

    <key>StandardErrorPath</key>
    <string>${DAEMON_DIR}/launchd.log</string>
</dict>
</plist>
PLIST

    launchctl unload "$PLIST" 2>/dev/null || true
    launchctl load -w "$PLIST"
    echo ""
    echo "✓  Registered as launchd agent (auto-starts on login)"
    echo "   Plist: $PLIST"

  elif [[ "$OS" == "Linux" ]]; then
    # ── Linux: systemd user service ──────────────────────────────────────────
    SYSTEMD_DIR="$HOME/.config/systemd/user"
    SERVICE="$SYSTEMD_DIR/activity-daemon.service"
    mkdir -p "$SYSTEMD_DIR"

    cat > "$SERVICE" <<UNIT
[Unit]
Description=Activity Daemon — auto-log GitHub and Slack activity
After=network.target

[Service]
Type=simple
ExecStart=${ACTIVITY_DAEMON_BIN} start
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
UNIT

    systemctl --user daemon-reload
    systemctl --user enable activity-daemon
    systemctl --user start activity-daemon
    echo ""
    echo "✓  Registered as systemd user service (auto-starts on login)"
    echo "   Service: $SERVICE"
  else
    echo "⚠  Unknown OS ($OS) — skipping service registration."
    echo "   Start manually: activity-daemon start"
  fi
fi

# ── 7. First-run guidance ─────────────────────────────────────────────────────

echo ""
echo "══════════════════════════════════════════════════"
echo "  Installation complete!"
echo ""
echo "  Reload your shell first:"
echo "    source ~/.zshrc   (or ~/.bashrc)"
echo ""
echo "  Then complete setup:"
echo ""
echo "  1. Set your GitHub token:"
echo "       activity-daemon config github-token"
echo ""
echo "  2. Set your GitHub username:"
echo "       activity-daemon config github-user <your-username>"
echo ""
echo "  3. Add repos to watch:"
echo "       activity-daemon config repos add owner/repo"
echo ""
echo "  4. Start the daemon:"
echo "       activity-daemon start"
echo ""
echo "  5. Check status:"
echo "       activity-daemon status"
echo "══════════════════════════════════════════════════"
echo ""
