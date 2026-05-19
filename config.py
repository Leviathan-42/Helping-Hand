# ── ClaudePi Configuration ──────────────────────────────────────────────────

# This project shells out to the Claude Code CLI (`claude -p …
# --output-format json`) instead of calling the Anthropic API directly,
# so there's no API key here — authenticate once on the Pi with
# `claude login` and the CLI stores credentials for you.

# WiFi (used by the wpa_supplicant template — fill in and run setup.sh)
WIFI_SSID     = "YourNetworkName"
WIFI_PASSWORD = "YourNetworkPassword"

# GPIO pin number (BCM) wired to your capture button (other leg to GND)
BUTTON_PIN = 17

# USB webcam index (0 = first /dev/video* device).
# If wrong, run `v4l2-ctl --list-devices` on the Pi — the Waveshare OV5640
# shows up as "USB Camera" and you want the index for its /dev/videoN entry.
CAMERA_INDEX = 0

# Capture resolution. The Waveshare OV5640 is a 5MP sensor; 1280x960 is a
# good balance — sharp enough for handwritten algebra to survive the JPEG
# round-trip to Claude, small enough to stay snappy on a Pi over USB 2.0.
# Requires MJPEG mode (set in open_camera); YUYV can't sustain this over USB 2.
CAMERA_CAPTURE_W = 1280
CAMERA_CAPTURE_H = 960

# Discard this many frames after opening the camera so auto-exposure / white
# balance can settle before the first preview frame is shown.
CAMERA_WARMUP_FRAMES = 5

# Display resolution of the 2.0" 320x240 IPS TFT (ST7789)
DISPLAY_W = 320
DISPLAY_H = 240

# Framebuffer device. fbcp-ili9341 (installed by setup.sh) mirrors the
# primary framebuffer to the SPI display, so we render to /dev/fb0.
SDL_FBDEV = "/dev/fb0"

# Claude model to use. Passed as `--model` to the CLI. Accepts short aliases
# ("opus", "sonnet", "haiku") or full IDs ("claude-haiku-4-5").
#
# Opus is the most accurate at multi-step algebra and at reading noisy
# screen photos, so it's the right default for "press button, get a
# correct answer" UX. Set to "" to use the CLI's configured default.
CLAUDE_MODEL = "opus"

# Max seconds to wait for the CLI to return before giving up with an error.
# Cold-start + API call for an algebra problem is typically 5–15s; 90 is
# comfortable headroom.
CLAUDE_TIMEOUT_SEC = 90

# Font sizes (tuned for a 2.0" IPS — glyphs are ~0.125 mm/px, so pt ≈ mm/8)
FONT_SIZE_LARGE = 20   # title bar ("Solution:")
FONT_SIZE_BODY  = 26   # scrolling solution text — ~3.3 mm tall, readable close-up
FONT_SIZE_SMALL = 12   # corner hint ("[ btn ] back")
