#!/bin/bash
# Stops and removes the Morning News agent.
set -euo pipefail
LABEL="local.morning-news.agent"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
rm -rf "$HOME/Library/Application Support/MorningNews"
echo "Agent removed."
