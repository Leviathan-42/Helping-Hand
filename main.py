#!/usr/bin/env python3
"""
ClaudePi – Algebra Problem Solver
=================================
Live camera preview on a 2.0" 320x240 IPS TFT (ST7789 driver).
Press the GPIO button to capture a frame, send it to Claude,
and display the worked solution on-screen. Press the button
again to dismiss the result and return to preview.

Wiring
------
  Button:  one leg → GPIO BUTTON_PIN (BCM), other leg → GND
  Camera:  Waveshare OV5640 5MP USB camera (UVC / V4L2) — any USB 2.0 port
  Display: 2.0" ST7789 IPS over SPI0, mirrored from /dev/fb0 by
           fbcp-ili9341 (installed by setup.sh).
             DC  → GPIO 25   RST → GPIO 24   BL → GPIO 22
             CS  → CE0 (8)   MOSI → 10       SCLK → 11

Run
---
  sudo python3 main.py
(sudo needed to write to the framebuffer)
"""

import os
import sys
import re
import io
import time
import textwrap
import json
import subprocess
import tempfile
import threading

import pygame
import cv2
import RPi.GPIO as GPIO

# ── Optional LaTeX / math renderer ────────────────────────────────────────────
# matplotlib's mathtext turns $\frac{-b \pm \sqrt{b^2-4ac}}{2a}$ into a proper
# 2-D rendered image. The same matplotlib install also renders graphs of
# expressions on demand (see _render_graph_surface). If matplotlib isn't
# available (e.g. before setup.sh runs apt install), fall back to showing
# the raw LaTeX text and skip graphs.
try:
    import matplotlib
    matplotlib.use("Agg")   # headless, no GUI backend
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib.mathtext import MathTextParser
    _math_parser = MathTextParser("bitmap")
    _MATH_AVAILABLE = True
except Exception:
    _math_parser = None
    plt = None
    np = None
    _MATH_AVAILABLE = False

from config import (
    BUTTON_PIN,
    CAMERA_INDEX,
    CAMERA_CAPTURE_W,
    CAMERA_CAPTURE_H,
    CAMERA_WARMUP_FRAMES,
    DISPLAY_W,
    DISPLAY_H,
    SDL_FBDEV,
    CLAUDE_MODEL,
    CLAUDE_TIMEOUT_SEC,
    FONT_SIZE_LARGE,
    FONT_SIZE_BODY,
    FONT_SIZE_SMALL,
)

# ── Colours ──────────────────────────────────────────────────────────────────
BLACK  = (0,   0,   0)
WHITE  = (255, 255, 255)
GREEN  = (0,   200, 80)
YELLOW = (255, 220, 0)
RED    = (220, 50,  50)
GREY   = (40,  40,  40)

# ── State machine ─────────────────────────────────────────────────────────────
STATE_PREVIEW  = "preview"   # showing live camera
STATE_LOADING  = "loading"   # waiting for Claude response
STATE_RESULT   = "result"    # showing answer

state       = STATE_PREVIEW
result_text = ""
result_start_time = 0.0            # when we entered STATE_RESULT (for scroll)
capture_flag = threading.Event()   # set by GPIO ISR, consumed by main thread


# ── GPIO setup ────────────────────────────────────────────────────────────────
def setup_gpio():
    GPIO.setmode(GPIO.BCM)
    GPIO.setup(BUTTON_PIN, GPIO.IN, pull_up_down=GPIO.PUD_UP)
    GPIO.add_event_detect(
        BUTTON_PIN,
        GPIO.FALLING,
        callback=lambda ch: capture_flag.set(),
        bouncetime=300,
    )


# ── Display / pygame setup ────────────────────────────────────────────────────
def setup_display():
    # CLAUDEPI_WINDOWED=1 runs as a 320x240 desktop window — use this when
    # developing over an HDMI monitor / VNC before the ST7789 is wired up.
    windowed = os.environ.get("CLAUDEPI_WINDOWED") == "1"
    if not windowed:
        os.putenv("SDL_VIDEODRIVER", "fbcon")
        os.putenv("SDL_FBDEV", SDL_FBDEV)
        os.putenv("SDL_NOMOUSE", "1")
    pygame.init()
    flags = 0 if windowed else pygame.FULLSCREEN
    screen = pygame.display.set_mode((DISPLAY_W, DISPLAY_H), flags)
    if not windowed:
        pygame.mouse.set_visible(False)
    return screen


# DejaVu Sans Mono covers the Unicode math block: Greek (π α β θ…),
# operators (× ÷ ± ≤ ≥ ≠ ≈ ∞ √ ∫ ∑ ∏), super/subscripts (² ³ ₀ ₁…),
# arrows (→ ← ↑ ↓) and set symbols (∈ ⊂ ∪ ∩). Installed by
# fonts-dejavu-core in setup.sh.
_FONT_MONO        = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
_FONT_MONO_BOLD   = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"


def _load_font(path: str, size: int, sys_bold: bool = False):
    # Load the TTF directly so we don't depend on fontconfig name matching.
    if os.path.exists(path):
        return pygame.font.Font(path, size)
    return pygame.font.SysFont("dejavusansmono", size, bold=sys_bold)


def get_fonts():
    pygame.font.init()
    font_lg   = _load_font(_FONT_MONO_BOLD, FONT_SIZE_LARGE, sys_bold=True)
    font_body = _load_font(_FONT_MONO_BOLD, FONT_SIZE_BODY,  sys_bold=True)
    font_sm   = _load_font(_FONT_MONO,      FONT_SIZE_SMALL)
    return font_lg, font_body, font_sm


# ── Camera helpers ────────────────────────────────────────────────────────────
def open_camera():
    cap = cv2.VideoCapture(CAMERA_INDEX, cv2.CAP_V4L2)
    if not cap.isOpened():
        # fall back to default backend
        cap = cv2.VideoCapture(CAMERA_INDEX)
    # Ask for MJPEG — required to hit 1280x960+ over USB 2.0 on UVC cams
    # like the Waveshare OV5640. Must be set before the resolution.
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH,  CAMERA_CAPTURE_W)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, CAMERA_CAPTURE_H)
    # Discard the first few frames so AE/AWB settles before the user sees preview.
    for _ in range(CAMERA_WARMUP_FRAMES):
        cap.read()
    return cap


def frame_to_pygame_surface(frame):
    """Convert a BGR OpenCV frame to a pygame Surface scaled to the display."""
    frame_rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    # Transpose because pygame expects (width, height, channels)
    surface = pygame.surfarray.make_surface(frame_rgb.swapaxes(0, 1))
    return pygame.transform.scale(surface, (DISPLAY_W, DISPLAY_H))


def frame_to_jpeg_bytes(frame) -> bytes:
    """Encode an OpenCV frame as JPEG bytes.

    The bilateral filter smooths LCD subpixel moiré in flat regions while
    preserving text edges — important when the camera is pointed at a
    computer screen rather than paper.
    """
    cleaned = cv2.bilateralFilter(frame, d=5, sigmaColor=50, sigmaSpace=50)
    success, buf = cv2.imencode(".jpg", cleaned, [cv2.IMWRITE_JPEG_QUALITY, 90])
    if not success:
        raise RuntimeError("Failed to encode frame as JPEG")
    return buf.tobytes()


# ── Claude CLI ────────────────────────────────────────────────────────────────
_ALGEBRA_PROMPT = (
    "You are an algebra tutor. The image is a photograph of a computer "
    "screen showing an algebra problem — expect mild moiré patterns, glare, "
    "and blur from the screen-to-camera capture, and ignore those artifacts.\n\n"
    "WORKING METHOD (do this BEFORE you write any output):\n"
    "1. Read the problem. Write down internally exactly what you see — every "
    "coefficient, sign, and exponent. If a digit or sign is genuinely "
    "ambiguous in the image, pick the most likely reading.\n"
    "2. Solve the problem step by step.\n"
    "3. VERIFY: substitute your final answer(s) back into the ORIGINAL "
    "equation and check that both sides are equal. Do this arithmetic "
    "carefully. If verification fails, throw out your work and redo it.\n"
    "Only after verification passes do you write the output below.\n\n"
    "OUTPUT FORMAT\n"
    "-------------\n"
    "- The display renders each line with a real LaTeX/mathtext engine "
    "(matplotlib). Output **one step per line**, and wrap any line that "
    "contains a mathematical expression in `$...$` LaTeX delimiters. Lines "
    "that are pure short explanations (like 'Factor:' or 'Using quadratic "
    "formula:') stay plain text, NO `$` delimiters.\n"
    "- The FIRST output line must always restate the original problem in "
    "LaTeX so you (and the user) can confirm you read it correctly.\n"
    "- Inside `$...$`, use real LaTeX: \\frac{a}{b} for fractions, \\sqrt{x} "
    "for square roots, x^{2} for exponents, x_{0} for subscripts, \\pm, "
    "\\leq, \\geq, \\neq, \\pi, \\alpha, \\theta, \\infty, \\cdot, etc. "
    "Write 'or' inside math as \\text{ or }.\n"
    "- No preamble, no closing remarks, no markdown (no **bold**, no "
    "headings, no bullet points). Just the worked solution, line by line.\n\n"
    "QUADRATIC EQUATIONS\n"
    "-------------------\n"
    "List EXACTLY the distinct real solutions: two for two real roots, one "
    "for a double root, and 'no real solutions' for a negative discriminant. "
    "Never repeat a root. Never list more than two.\n\n"
    "GRAPHS\n"
    "------\n"
    "When (and ONLY when) the problem benefits from visualization — e.g. it "
    "asks to graph something, it's a system of linear equations (show both "
    "lines + their intersection), it's a quadratic where the parabola helps, "
    "or it's an inequality — emit ONE graph directive on its own line, "
    "AFTER all your worked steps.\n"
    "Format: `[GRAPH: y=<expr1>, y=<expr2>; x=<lo>..<hi>]`\n"
    "Rules for the directive:\n"
    "  • Use real Python syntax inside the expressions: `**` for exponents "
    "(write `x**2`, NOT `x^2`), explicit `*` for multiplication (write "
    "`2*x`, NOT `2x`), `/` for fractions.\n"
    "  • Available functions/constants: sin, cos, tan, exp, log, sqrt, abs, "
    "pi, e. Variable is always `x`.\n"
    "  • Pick an x-range that frames the interesting features (roots, "
    "intersections, vertices) with a little margin — usually `-10..10` is a "
    "fine default; tighter for parabolas, wider if roots are far out.\n"
    "  • Do NOT wrap the directive in `$...$`. It is parsed by the renderer "
    "directly, not by LaTeX.\n"
    "Examples:\n"
    "  `[GRAPH: y=x**2-4; x=-4..4]`\n"
    "  `[GRAPH: y=2*x+1, y=-x+4; x=-5..5]`\n"
    "  `[GRAPH: y=sin(x); x=-6.28..6.28]`\n"
    "If the problem is purely symbolic with nothing meaningful to plot, omit "
    "the directive entirely.\n\n"
    "EXAMPLE (quadratic by factoring)\n"
    "--------------------------------\n"
    "$x^{2} + 5x + 6 = 0$\n"
    "Factor:\n"
    "$(x+2)(x+3) = 0$\n"
    "$x = -2 \\text{ or } x = -3$\n\n"
    "EXAMPLE (quadratic formula)\n"
    "---------------------------\n"
    "$2x^{2} + 3x - 5 = 0$\n"
    "$x = \\frac{-3 \\pm \\sqrt{9 + 40}}{4}$\n"
    "$x = \\frac{-3 \\pm 7}{4}$\n"
    "$x = 1 \\text{ or } x = -\\frac{5}{2}$"
)


def ask_claude(jpeg_bytes: bytes) -> str:
    """Invoke the Claude Code CLI with the captured image and return the text.

    Writes the JPEG to a temp file, references it via Claude Code's `@path`
    attachment syntax in the prompt, runs `claude -p … --output-format json`,
    and extracts the `result` field.
    """
    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
        f.write(jpeg_bytes)
        image_path = f.name

    prompt = f"@{image_path}\n\n{_ALGEBRA_PROMPT}"
    cmd = ["claude", "-p", prompt, "--output-format", "json"]
    if CLAUDE_MODEL:
        cmd += ["--model", CLAUDE_MODEL]

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=CLAUDE_TIMEOUT_SEC,
        )
    finally:
        try:
            os.remove(image_path)
        except OSError:
            pass

    if proc.returncode != 0:
        raise RuntimeError(
            f"claude CLI exited {proc.returncode}: "
            f"{(proc.stderr or proc.stdout).strip()[:300]}"
        )
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"claude CLI returned non-JSON output: {proc.stdout[:300]}"
        ) from exc
    if data.get("is_error"):
        raise RuntimeError(data.get("result") or "claude CLI reported an error")
    return (data.get("result") or "").strip()


# ── Drawing helpers ───────────────────────────────────────────────────────────
def draw_preview(screen, frame, font_sm):
    surf = frame_to_pygame_surface(frame)
    screen.blit(surf, (0, 0))
    # Small hint label
    hint = font_sm.render("[ btn ] capture", True, GREEN)
    screen.blit(hint, (4, DISPLAY_H - hint.get_height() - 4))


def draw_loading(screen, font_lg, font_sm, dots: int):
    screen.fill(BLACK)
    label = font_lg.render("Solving" + "." * (dots % 4), True, YELLOW)
    screen.blit(label, (8, DISPLAY_H // 2 - label.get_height() // 2))
    sub = font_sm.render("Asking Claude...", True, GREY)
    screen.blit(sub, (8, DISPLAY_H // 2 + label.get_height() // 2 + 4))


SCROLL_SPEED_PX_S = 14.0   # slow enough to read while writing
LINE_SPACING      = 4      # pixels between rendered lines in the result
MATH_FONT_SIZE    = 16     # matplotlib mathtext point size
MATH_DPI          = 110    # → math line height ≈ 24 px, close to FONT_SIZE_BODY


def _render_math_surface(latex_with_dollars: str) -> pygame.Surface:
    """Render a `$…$`-wrapped LaTeX expression to a pygame Surface."""
    rgba, _depth = _math_parser.to_rgba(
        latex_with_dollars,
        color="white",
        fontsize=MATH_FONT_SIZE,
        dpi=MATH_DPI,
    )
    h, w = rgba.shape[:2]
    return pygame.image.frombuffer(rgba.tobytes(), (w, h), "RGBA")


# ── Graph directives ──────────────────────────────────────────────────────────
# Claude emits lines like  [GRAPH: y=x**2-4, y=2*x+1; x=-5..5]
# We parse those, evaluate each curve over a numpy linspace, and rasterise to
# a pygame surface so the result scrolls inline with the worked steps.

GRAPH_W       = DISPLAY_W - 8   # leave a 4-px margin on each side
GRAPH_H       = 160             # ~2/3 of the visible content area
_GRAPH_RE     = re.compile(r"^\[GRAPH:\s*(.+?)\s*\]\s*$")
_GRAPH_COLORS = ("#00ff80", "#ffd000", "#ff5050", "#80a0ff")


def _parse_graph_directive(line: str):
    """Parse `[GRAPH: y=expr1, y=expr2; x=lo..hi]` → (curves, xlo, xhi).

    Returns None if the line isn't a graph directive or can't be parsed.
    """
    m = _GRAPH_RE.match(line)
    if not m or ";" not in m.group(1):
        return None
    curves_part, x_part = m.group(1).rsplit(";", 1)

    rng = re.search(
        r"(-?\d+(?:\.\d+)?)\s*(?:\.\.|to|,)\s*(-?\d+(?:\.\d+)?)", x_part
    )
    if not rng:
        return None
    xlo, xhi = float(rng.group(1)), float(rng.group(2))
    if xhi <= xlo:
        return None

    curves = []
    for chunk in curves_part.split(","):
        chunk = re.sub(r"^\s*y\s*=\s*", "", chunk.strip())
        if chunk:
            curves.append(chunk)
    if not curves:
        return None
    return curves, xlo, xhi


def _render_graph_surface(curves, xlo: float, xhi: float) -> pygame.Surface:
    """Plot one or more `y=f(x)` expressions over [xlo, xhi] to a Surface."""
    fig = plt.figure(
        figsize=(GRAPH_W / 100, GRAPH_H / 100), dpi=100, facecolor="black"
    )
    ax = fig.add_subplot(111)
    ax.set_facecolor("black")

    xs = np.linspace(xlo, xhi, 500)
    safe_globals = {"__builtins__": {}}
    safe_locals = {
        "x": xs, "np": np,
        "sin": np.sin, "cos": np.cos, "tan": np.tan,
        "asin": np.arcsin, "acos": np.arccos, "atan": np.arctan,
        "exp": np.exp, "log": np.log, "log10": np.log10,
        "sqrt": np.sqrt, "abs": np.abs,
        "pi": np.pi, "e": np.e,
    }

    plotted_any = False
    for i, expr in enumerate(curves):
        try:
            ys = eval(expr, safe_globals, safe_locals)
            ys = np.asarray(ys, dtype=float)
            # Clip wild asymptotes (e.g. tan, 1/x) so autoscale stays useful.
            yfinite = ys[np.isfinite(ys)]
            if yfinite.size:
                lim = np.percentile(np.abs(yfinite), 98) * 2 + 1
                ys = np.where(np.abs(ys) > lim, np.nan, ys)
            ax.plot(
                xs, ys,
                color=_GRAPH_COLORS[i % len(_GRAPH_COLORS)],
                linewidth=1.6,
            )
            plotted_any = True
        except Exception:
            continue

    if not plotted_any:
        plt.close(fig)
        raise ValueError("no curves rendered")

    ax.axhline(0, color="white", linewidth=0.6)
    ax.axvline(0, color="white", linewidth=0.6)
    ax.grid(True, color="#555555", linewidth=0.4, alpha=0.6)
    ax.tick_params(colors="white", labelsize=7, length=2)
    for spine in ax.spines.values():
        spine.set_color("white")
        spine.set_linewidth(0.6)
    fig.tight_layout(pad=0.3)

    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor="black", dpi=100)
    plt.close(fig)
    buf.seek(0)
    img = pygame.image.load(buf, "graph.png")
    return img.convert_alpha() if pygame.display.get_surface() else img


# Cache for pre-rendered result surfaces, rebuilt whenever the text changes.
_result_items: list = []   # list of (surface, is_math)
_result_items_for = None   # which text these surfaces were rendered from


def _build_result_items(text: str, font_body):
    """Pre-render each solution line to a pygame Surface.

    Lines fully wrapped in `$...$` go through matplotlib's mathtext; every
    other line is rendered with pygame's mono font. Cached between frames so
    the scroll loop doesn't re-render on every tick.
    """
    global _result_items, _result_items_for
    if _result_items_for == text and _result_items:
        return _result_items

    items = []
    char_w = font_body.size("0")[0] or 1
    chars_per_line = max(1, (DISPLAY_W - 8) // char_w)

    for raw_line in text.split("\n"):
        line = raw_line.strip()
        if not line:
            items.append((
                pygame.Surface((1, font_body.get_linesize() // 2), pygame.SRCALPHA),
                False,
            ))
            continue

        # Graph directive — rendered to a bitmap by matplotlib.
        if _MATH_AVAILABLE and line.startswith("[GRAPH"):
            parsed = _parse_graph_directive(line)
            if parsed is not None:
                try:
                    items.append((_render_graph_surface(*parsed), True))
                    continue
                except Exception:
                    # Bad expression — fall through to show the raw directive.
                    pass

        is_math = line.startswith("$") and line.endswith("$") and len(line) > 2
        if is_math and _MATH_AVAILABLE:
            try:
                items.append((_render_math_surface(line), True))
                continue
            except Exception:
                # Claude emitted bad LaTeX — fall through to plain-text render.
                pass

        # Plain text: word-wrap long lines to fit the screen width.
        for wrapped in (textwrap.wrap(line, width=chars_per_line) or [""]):
            items.append((font_body.render(wrapped, True, WHITE), False))

    _result_items = items
    _result_items_for = text
    return items


def draw_result(screen, text: str, font_lg, font_body, font_sm, elapsed: float):
    screen.fill(BLACK)

    hint = font_sm.render("[ btn ] back", True, GREEN)
    hint_y = DISPLAY_H - hint.get_height() - 4

    items = _build_result_items(text, font_body)
    if not items:
        screen.blit(hint, (DISPLAY_W - hint.get_width() - 4, hint_y))
        return

    content_top = 4
    content_bot = hint_y - 4
    content_h   = content_bot - content_top

    heights = [surf.get_height() for surf, _ in items]
    total_h = sum(heights) + LINE_SPACING * max(0, len(items) - 1)

    # Continuous upward marquee: content + one-screen gap, then loops forever.
    gap    = content_h
    cycle  = total_h + gap
    offset = (elapsed * SCROLL_SPEED_PX_S) % cycle

    screen.set_clip(pygame.Rect(0, content_top, DISPLAY_W, content_h))
    for copy in range(2):
        y = content_top - offset + copy * cycle
        for (surf, is_math), h in zip(items, heights):
            if y + h >= content_top and y <= content_bot:
                # Center math expressions (usually narrow); left-align plain
                # text so labels like "Factor:" sit at the margin.
                if is_math and surf.get_width() < DISPLAY_W - 8:
                    x = (DISPLAY_W - surf.get_width()) // 2
                else:
                    x = 4
                screen.blit(surf, (x, int(y)))
            y += h + LINE_SPACING
    screen.set_clip(None)

    screen.blit(hint, (DISPLAY_W - hint.get_width() - 4, hint_y))


# ── Claude worker thread ──────────────────────────────────────────────────────
_claude_result = {"text": None, "error": None}

def claude_worker(jpeg_bytes: bytes):
    global _claude_result
    try:
        _claude_result["text"]  = ask_claude(jpeg_bytes)
        _claude_result["error"] = None
    except Exception as exc:
        _claude_result["text"]  = None
        _claude_result["error"] = str(exc)


# ── Main loop ─────────────────────────────────────────────────────────────────
def main():
    global state, result_text, result_start_time, _claude_result

    setup_gpio()
    screen   = setup_display()
    font_lg, font_body, font_sm = get_fonts()
    cap      = open_camera()
    clock    = pygame.time.Clock()
    dots     = 0
    last_frame = None

    print("ClaudePi running. Press GPIO button to capture.")

    try:
        while True:
            # ── Event pump: ESC quits, SPACE/Q/ENTER fakes a button press ───
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    raise SystemExit
                if event.type == pygame.KEYDOWN:
                    if event.key == pygame.K_ESCAPE:
                        raise SystemExit
                    if event.key in (pygame.K_SPACE, pygame.K_q, pygame.K_RETURN):
                        capture_flag.set()

            # ── STATE: PREVIEW ──────────────────────────────────────────────
            if state == STATE_PREVIEW:
                ok, frame = cap.read()
                if ok:
                    last_frame = frame
                    draw_preview(screen, frame, font_sm)
                else:
                    screen.fill(BLACK)
                    err = font_lg.render("No camera", True, RED)
                    screen.blit(err, (8, DISPLAY_H // 2))

                if capture_flag.is_set():
                    capture_flag.clear()
                    if last_frame is not None:
                        jpeg_bytes = frame_to_jpeg_bytes(last_frame)
                        _claude_result = {"text": None, "error": None}
                        t = threading.Thread(
                            target=claude_worker,
                            args=(jpeg_bytes,),
                            daemon=True,
                        )
                        t.start()
                        state = STATE_LOADING
                        dots  = 0

            # ── STATE: LOADING ──────────────────────────────────────────────
            elif state == STATE_LOADING:
                dots += 1
                draw_loading(screen, font_lg, font_sm, dots)

                if _claude_result["text"] is not None:
                    result_text = _claude_result["text"]
                    result_start_time = time.time()
                    capture_flag.clear()   # ignore any presses during loading
                    state = STATE_RESULT
                elif _claude_result["error"] is not None:
                    result_text = "Error:\n" + _claude_result["error"]
                    result_start_time = time.time()
                    capture_flag.clear()
                    state = STATE_RESULT

            # ── STATE: RESULT ───────────────────────────────────────────────
            elif state == STATE_RESULT:
                draw_result(
                    screen, result_text, font_lg, font_body, font_sm,
                    time.time() - result_start_time,
                )

                # Stay here (auto-scrolling) until the button is pressed again
                if capture_flag.is_set():
                    capture_flag.clear()
                    state = STATE_PREVIEW

            pygame.display.flip()
            clock.tick(20)   # 20 FPS is plenty for this use-case

    finally:
        cap.release()
        GPIO.cleanup()
        pygame.quit()
        print("ClaudePi stopped.")


if __name__ == "__main__":
    main()
