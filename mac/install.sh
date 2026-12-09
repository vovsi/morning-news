#!/bin/bash
# Builds the Morning News agent and starts it at login (LaunchAgent). Run again after changing the agent.
set -euo pipefail
cd "$(dirname "$0")/.."

PORT=$(grep -E '^PORT=' .env 2>/dev/null | tail -1 | cut -d= -f2 | tr -d ' "' || true)
URL="http://127.0.0.1:${PORT:-8765}"
LABEL="local.morning-news.agent"
DIR="$HOME/Library/Application Support/MorningNews"
BIN="$DIR/morning-agent"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG="$HOME/Library/Logs/morning-news-agent.log"

mkdir -p "$DIR" "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
swiftc -O mac/MorningAgent.swift -o "$BIN"

cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>$BIN</string></array>
  <key>EnvironmentVariables</key><dict><key>MORNING_NEWS_URL</key><string>$URL</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict>
</plist>
PLIST

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Agent installed: $BIN"
echo "Log: $LOG"
echo "Turn it on in the site: Settings → Morning run."
