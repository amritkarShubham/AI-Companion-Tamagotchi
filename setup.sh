#!/bin/bash
# Companion Laptop Agent - Setup Script (Linux)
# Run this once to install dependencies and set up the systemd service

set -e
echo "🤖 Setting up Companion Laptop Agent..."

# ── System deps ──────────────────────────────
echo "Installing system dependencies..."
sudo apt-get update -qq
sudo apt-get install -y \
    python3 python3-pip python3-venv \
    xdotool \
    pulseaudio-utils \
    python3-opencv \
    libopencv-dev \
    ffmpeg \
    v4l-utils

# ── Python venv ───────────────────────────────
cd "$(dirname "$0")"
python3 -m venv .venv
source .venv/bin/activate

pip install --quiet \
    requests \
    opencv-python \
    numpy \
    pyaudio \
    speechbrain \
    psutil \
    websockets \
    aiohttp

echo "✅ Python deps installed"

# ── Create state dir ───────────────────────────
mkdir -p ~/.companion
echo "✅ State directory created at ~/.companion"

# ── Systemd user service ───────────────────────
SERVICE_FILE="$HOME/.config/systemd/user/companion-laptop.service"
mkdir -p "$(dirname "$SERVICE_FILE")"
AGENT_PATH="$(pwd)"

cat > "$SERVICE_FILE" << EOF
[Unit]
Description=Companion AI Laptop Agent
After=graphical-session.target
PartOf=graphical-session.target

[Service]
Type=simple
ExecStart=${AGENT_PATH}/.venv/bin/python3 ${AGENT_PATH}/agent.py
WorkingDirectory=${AGENT_PATH}
Restart=on-failure
RestartSec=5
Environment=DISPLAY=:0
Environment=DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/%U/bus

[Install]
WantedBy=graphical-session.target
EOF

systemctl --user daemon-reload
systemctl --user enable companion-laptop.service
echo "✅ Systemd service installed"
echo ""
echo "Commands:"
echo "  Start:   systemctl --user start companion-laptop"
echo "  Stop:    systemctl --user stop companion-laptop"
echo "  Logs:    journalctl --user -u companion-laptop -f"
echo "  Status:  systemctl --user status companion-laptop"
echo ""
echo "Or run directly: python3 agent.py"
