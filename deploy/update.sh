#!/usr/bin/env bash
# Pull the latest code and restart the bot. Run on the server:  ./deploy/update.sh
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$APP_DIR"
git pull --ff-only
.venv/bin/pip install -q -r requirements.txt
sudo systemctl restart meal-bot
echo "Updated to $(git log -1 --format='%h %s')"
