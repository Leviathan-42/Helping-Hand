#!/usr/bin/env bash
# ── ClaudePi Setup Script ────────────────────────────────────────────────────
# Run once on the Raspberry Pi 4 after a fresh Raspberry Pi OS Lite install.
# Usage:  chmod +x setup.sh && sudo ./setup.sh
# ─────────────────────────────────────────────────────────────────────────────
set -e

echo "==> Updating package lists..."
apt-get update -y

echo "==> Installing system dependencies..."
apt-get install -y \
    python3-pip \
    python3-venv \
    python3-dev \
    python3-pygame \
    python3-opencv \
    python3-rpi.gpio \
    python3-matplotlib \
    libopencv-dev \
    libatlas-base-dev \
    git \
    cmake \
    build-essential \
    v4l-utils \
    fonts-dejavu-core

# ── ST7789 2.0" IPS display driver ───────────────────────────────────────────
# The 2.0" 320x240 IPS TFT uses the Sitronix ST7789 controller over SPI.
# There is no mainline device-tree overlay for it on Raspberry Pi OS, so we
# build juj/fbcp-ili9341, a userspace daemon that mirrors /dev/fb0 to the
# SPI display at high framerate.
#
# Wiring assumed (change the cmake -D flags below if yours differs):
#   VIN → 3.3V    GND → GND
#   SCLK → GPIO 11   MOSI → GPIO 10   CS → CE0 (GPIO 8)
#   DC  → GPIO 25   RST  → GPIO 24   BL → GPIO 22
echo "==> Enabling SPI..."
raspi-config nonint do_spi 0 || true

# Pick the right config.txt path (Bookworm moved it to /boot/firmware/).
if [ -f /boot/firmware/config.txt ]; then
    BOOT_CONFIG=/boot/firmware/config.txt
else
    BOOT_CONFIG=/boot/config.txt
fi

echo "==> Forcing fb0 to 320x240 in $BOOT_CONFIG (needed when no HDMI is attached)..."
grep -q '^# ClaudePi ST7789' "$BOOT_CONFIG" || cat >> "$BOOT_CONFIG" <<'EOF'

# ClaudePi ST7789 – force framebuffer to the 320x240 display resolution
# so fbcp-ili9341 can mirror fb0 to the SPI TFT 1:1.
hdmi_force_hotplug=1
hdmi_group=2
hdmi_mode=87
hdmi_cvt=320 240 60 1 0 0 0
dtparam=spi=on
EOF

echo "==> Building fbcp-ili9341 for ST7789 320x240..."
if [ ! -d /tmp/fbcp-ili9341 ]; then
    git clone --depth=1 https://github.com/juj/fbcp-ili9341.git /tmp/fbcp-ili9341
fi
mkdir -p /tmp/fbcp-ili9341/build
cd /tmp/fbcp-ili9341/build
cmake \
    -DADAFRUIT_ST7789_240X320=ON \
    -DSPI_BUS_CLOCK_DIVISOR=30 \
    -DGPIO_TFT_DATA_CONTROL=25 \
    -DGPIO_TFT_RESET_PIN=24 \
    -DGPIO_TFT_BACKLIGHT=22 \
    -DSTATISTICS=0 \
    ..
make -j"$(nproc)"
install -Dm755 fbcp-ili9341 /usr/local/bin/fbcp-ili9341
cd -

echo "==> Installing fbcp-ili9341 systemd service..."
cat > /etc/systemd/system/fbcp.service <<'EOF'
[Unit]
Description=fbcp-ili9341 framebuffer mirror for ST7789 TFT
After=local-fs.target

[Service]
Type=simple
ExecStart=/usr/local/bin/fbcp-ili9341
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable fbcp.service

# ── WiFi ─────────────────────────────────────────────────────────────────────
echo "==> Configuring WiFi from config.py..."
SSID=$(python3 -c "import sys; sys.path.insert(0,'$(dirname "$0")'); from config import WIFI_SSID; print(WIFI_SSID)")
PASS=$(python3 -c "import sys; sys.path.insert(0,'$(dirname "$0")'); from config import WIFI_PASSWORD; print(WIFI_PASSWORD)")

WPA_FILE=/etc/wpa_supplicant/wpa_supplicant.conf

cat > "$WPA_FILE" <<EOF
ctrl_interface=DIR=/var/run/wpa_supplicant GROUP=netdev
update_config=1
country=US

network={
    ssid="$SSID"
    psk="$PASS"
    key_mgmt=WPA-PSK
}
EOF

chmod 600 "$WPA_FILE"
echo "    WiFi configured for SSID: $SSID"
wpa_cli -i wlan0 reconfigure || true

# ── Python venv (no pip packages needed — all deps come from apt) ────────────
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
VENV="$SCRIPT_DIR/venv"

echo "==> Creating Python virtual environment at $VENV ..."
python3 -m venv --system-site-packages "$VENV"
"$VENV/bin/pip" install --upgrade pip

# ── Claude Code CLI ───────────────────────────────────────────────────────────
# We shell out to `claude -p … --output-format json` from main.py, so the CLI
# must be installed and authenticated on this Pi. Debian's default Node is too
# old; pull Node 20 from NodeSource then npm-install the CLI globally.
echo "==> Installing Node.js 20 (needed for Claude Code CLI)..."
if ! command -v node >/dev/null 2>&1 || [ "$(node -v | cut -d. -f1 | tr -d v)" -lt 20 ]; then
    curl -fsSL https://deb.nodesource.com/setup_20.x | bash -
    apt-get install -y nodejs
fi

echo "==> Installing @anthropic-ai/claude-code globally..."
npm install -g @anthropic-ai/claude-code

echo ""
echo "==> ACTION REQUIRED: authenticate the Claude CLI."
echo "    The systemd service runs as root, so auth must be stored under"
echo "    /root. After this script finishes:"
echo "        sudo claude login"
echo "    You'll get a browser URL; open it on your laptop and paste the"
echo "    code back into the terminal. Creds go to /root/.claude/."
echo ""

# ── Autostart service ─────────────────────────────────────────────────────────
echo "==> Installing systemd service..."
SERVICE_FILE=/etc/systemd/system/claudepi.service

cat > "$SERVICE_FILE" <<EOF
[Unit]
Description=ClaudePi Algebra Solver
After=network-online.target fbcp.service
Wants=network-online.target fbcp.service

[Service]
Type=simple
User=root
WorkingDirectory=$SCRIPT_DIR
ExecStart=$VENV/bin/python3 $SCRIPT_DIR/main.py
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable claudepi.service
echo "    Service installed. Start now with:  sudo systemctl start claudepi"

echo ""
echo "==> Setup complete!"
echo ""
echo "    Next steps:"
echo "    1. sudo claude login   (authenticate the Claude CLI as root — see above)"
echo "    2. Wire the ST7789 TFT to SPI0 (DC=25 RST=24 BL=22 CS=CE0 MOSI=10 SCLK=11)"
echo "    3. Wire a button between GPIO$( python3 -c "from config import BUTTON_PIN; print(BUTTON_PIN)" 2>/dev/null || echo '17') and GND"
echo "    4. Plug in the USB webcam"
echo "    5. Reboot:  sudo reboot    (required — hdmi_cvt only applies at boot)"
echo "    6. The app and the fbcp mirror will start automatically on boot."
echo ""
