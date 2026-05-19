# Helping Hand

A Raspberry Pi-powered algebra problem solver that uses a physical button, a USB camera, and Claude AI to photograph a problem on screen and display a fully worked solution on a compact TFT display.

## How It Works

1. Point the USB camera at an algebra problem on a screen or piece of paper.
2. Press the GPIO button — the app captures a frame and sends it to Claude.
3. Claude reads the problem, solves it step by step, and verifies the answer.
4. The worked solution scrolls on the 2.0" 320×240 IPS TFT display, with proper LaTeX-rendered math and optional graphs.
5. Press the button again to return to the live camera preview.

## Hardware

| Component | Details |
|---|---|
| Raspberry Pi 4 | Any RAM variant |
| Camera | Waveshare OV5640 5MP USB (UVC/V4L2) — any USB 2.0 port |
| Display | 2.0" 320×240 IPS TFT (ST7789 driver) over SPI0 |
| Button | Momentary push-button: one leg → GPIO 17 (BCM), other → GND |

### Display Wiring (SPI0)

| TFT Pin | GPIO (BCM) |
|---|---|
| DC | 25 |
| RST | 24 |
| BL (backlight) | 22 |
| CS | CE0 (8) |
| MOSI | 10 |
| SCLK | 11 |

## Software Stack

- **Python 3** — main application (`main.py`)
- **pygame** — display rendering and event loop
- **OpenCV** — camera capture and image preprocessing
- **matplotlib** — LaTeX mathtext rendering and graph plotting
- **RPi.GPIO** — GPIO button interrupt
- **Claude Code CLI** (`@anthropic-ai/claude-code`) — AI backend, invoked via subprocess

Authentication is handled once via `sudo claude login`; no API key is stored in the code.

## Setup

### 1. Clone and run the setup script

```bash
git clone https://github.com/your-username/Helping-Hand.git
cd Helping-Hand
chmod +x setup.sh
sudo ./setup.sh
```

`setup.sh` will:
- Install all system dependencies (Python, OpenCV, pygame, matplotlib, etc.)
- Build and install `fbcp-ili9341` (framebuffer mirror for the ST7789 display)
- Configure `/boot/firmware/config.txt` for 320×240 HDMI output
- Install Node.js 20 and the Claude Code CLI (`@anthropic-ai/claude-code`)
- Create a Python virtual environment
- Register and enable `claudepi.service` and `fbcp.service` as systemd services

### 2. Configure WiFi and settings

Edit `config.py` before running `setup.sh` (or after, then re-run the WiFi section):

```python
WIFI_SSID     = "YourNetworkName"
WIFI_PASSWORD = "YourNetworkPassword"
BUTTON_PIN    = 17   # BCM pin for the capture button
CAMERA_INDEX  = 0    # /dev/video index of the USB webcam
```

### 3. Authenticate Claude

```bash
sudo claude login
```

Open the printed URL on your laptop and paste the code back. Credentials are stored under `/root/.claude/`.

### 4. Reboot

```bash
sudo reboot
```

The `fbcp` and `claudepi` services start automatically on boot.

## Running Manually (Development)

Run in a windowed mode on any machine with a display (no TFT required):

```bash
CLAUDEPI_WINDOWED=1 python3 main.py
```

Press **Space**, **Enter**, or **Q** to simulate a button press.

## Configuration Reference

All tuneable values live in `config.py`:

| Variable | Default | Description |
|---|---|---|
| `BUTTON_PIN` | `17` | BCM GPIO pin for the capture button |
| `CAMERA_INDEX` | `0` | V4L2 device index |
| `CAMERA_CAPTURE_W/H` | `1280×960` | Capture resolution (MJPEG required at this size over USB 2.0) |
| `CAMERA_WARMUP_FRAMES` | `5` | Frames to discard on open so AE/AWB can settle |
| `DISPLAY_W/H` | `320×240` | TFT resolution |
| `SDL_FBDEV` | `/dev/fb0` | Framebuffer device |
| `CLAUDE_MODEL` | `"opus"` | Claude model alias or full ID (`""` = CLI default) |
| `CLAUDE_TIMEOUT_SEC` | `90` | Subprocess timeout in seconds |

## Project Structure

```
Helping-Hand/
├── main.py           # Application entry point and main loop
├── config.py         # Hardware and model configuration
├── requirements.txt  # Python package reference (deps installed via apt)
├── setup.sh          # One-shot setup script for Raspberry Pi OS
└── README.md
```

## License

MIT
