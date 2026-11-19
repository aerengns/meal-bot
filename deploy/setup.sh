#!/usr/bin/env bash
# One-time server setup. Run from inside the cloned repo:  ./deploy/setup.sh
# Safe to run again.
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
APP_USER="$(id -un)"
SERVICE=/etc/systemd/system/meal-bot.service

echo "==> Installing system packages"
sudo apt-get update -qq
sudo apt-get install -y -qq python3 python3-venv git

echo "==> Creating virtualenv and installing requirements"
python3 -m venv "$APP_DIR/.venv"
"$APP_DIR/.venv/bin/pip" install -q --upgrade pip
"$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"

mkdir -p "$APP_DIR/data"
chmod 700 "$APP_DIR/data"

echo "==> Installing systemd service ($SERVICE)"
sed -e "s|__USER__|$APP_USER|g" -e "s|__DIR__|$APP_DIR|g" \
    "$APP_DIR/deploy/meal-bot.service" | sudo tee "$SERVICE" >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable meal-bot >/dev/null

if [[ -f "$APP_DIR/.env" ]]; then
    chmod 600 "$APP_DIR/.env"
    sudo systemctl restart meal-bot
    echo "==> meal-bot started. Follow the logs with: journalctl -u meal-bot -f"
else
    echo "==> No .env yet. Copy it (and data/) from your Mac, then run: sudo systemctl start meal-bot"
fi
