#!/bin/bash
# SWIFT AI Bot - VPS installer (Ubuntu/Debian, run as root)
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"

apt update
apt install -y python3 python3-venv python3-pip tesseract-ocr fonts-dejavu-core

python3 -m venv "$DIR/venv"
"$DIR/venv/bin/pip" install -r "$DIR/requirements.txt"

cat > /etc/systemd/system/swiftbot.service <<UNIT
[Unit]
Description=SWIFT AI Bot
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=$DIR
ExecStart=$DIR/venv/bin/python $DIR/bot.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl enable swiftbot
systemctl restart swiftbot
systemctl status swiftbot --no-pager
