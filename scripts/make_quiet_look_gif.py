"""Make ``assets/quiet_look.gif``, the README's tour of PAI in the quiet look: desktop app, mobile app, web app, admin panel.

The desktop and mobile frames are the app's golden test images (``frontend/test/goldens/quiet_*``), so they follow the
screens whenever the goldens are regenerated. The web app and admin panel have no goldens: their frames are screenshots
kept in ``assets/screens/`` (``web_*.png``, ``admin_*.png``, 1280x800); a section without any is left out.

    .venv/bin/python scripts/make_quiet_look_gif.py [--seconds 2.2] [--width 960]

Needs Pillow and ``ffmpeg`` on PATH.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

REPO = Path(__file__).resolve().parent.parent
GOLDENS = REPO / "frontend/test/goldens"
SCREENS = REPO / "assets/screens"
OUTPUT = REPO / "assets/quiet_look.gif"
FONT = REPO / "frontend/assets/fonts/Inter-SemiBold.ttf"

CANVAS = (1280, 880)  # a 1280x800 screen under an 80 px caption bar
BAR = 80
BACKGROUND = (17, 17, 19)
CAPTION = (236, 236, 240)
ACCENT = (37, 99, 235)  # the quiet look's blue

DESKTOP = [
    "home",
    "assistant",
    "request_timeline",
    "approval",
    "activity",
    "voice",
    "devices",
    "capabilities",
    "documents",
    "notes",
    "automations",
    "agents",
    "transfers",
    "terminal",
    "settings",
]
PHONE_GROUPS = [["home", "assistant", "approval"], ["voice", "activity", "devices"], ["notes", "documents", "settings"]]


def _caption(frame: Image.Image, title: str, detail: str) -> None:
    """Draw the section bar: a blue mark, the section name and what the frame shows."""
    draw = ImageDraw.Draw(frame)
    big = ImageFont.truetype(str(FONT), 30)
    small = ImageFont.truetype(str(FONT), 20)
    draw.rounded_rectangle((32, 26, 44, 54), radius=4, fill=ACCENT)
    draw.text((60, 22), title, font=big, fill=CAPTION)
    draw.text((60 + draw.textlength(title, font=big) + 20, 31), detail, font=small, fill=(150, 150, 160))


def _screen_frame(screen: Path, title: str, detail: str) -> Image.Image:
    frame = Image.new("RGB", CANVAS, BACKGROUND)
    img = Image.open(screen).convert("RGB")
    img.thumbnail((CANVAS[0], CANVAS[1] - BAR), Image.Resampling.LANCZOS)
    frame.paste(img, ((CANVAS[0] - img.width) // 2, BAR))
    _caption(frame, title, detail)
    return frame


def _phones_frame(screens: list[Path], detail: str) -> Image.Image:
    frame = Image.new("RGB", CANVAS, BACKGROUND)
    height = CANVAS[1] - BAR - 30
    phones = [Image.open(s).convert("RGB") for s in screens]
    phones = [p.resize((round(p.width * height / p.height), height), Image.Resampling.LANCZOS) for p in phones]
    gap = 48
    x = (CANVAS[0] - sum(p.width for p in phones) - gap * (len(phones) - 1)) // 2
    for phone in phones:
        rounded = Image.new("L", phone.size, 0)
        ImageDraw.Draw(rounded).rounded_rectangle((0, 0, *phone.size), radius=28, fill=255)
        frame.paste(phone, (x, BAR + 10), rounded)
        x += phone.width + gap
    _caption(frame, "Mobile app", detail)
    return frame


def _label(stem: str) -> str:
    return stem.split("_", 1)[-1].lstrip("0123456789_").replace("_", " ").capitalize()


def frames() -> list[Image.Image]:
    """Every frame of the tour, in order: desktop, mobile, web, admin."""
    out = [
        _screen_frame(GOLDENS / f"quiet_{name}_desktop_dark.png", "Desktop app", _label(f"x_{name}"))
        for name in DESKTOP
    ]
    out += [
        _phones_frame(
            [GOLDENS / f"quiet_{n}_phone_dark.png" for n in group], " · ".join(_label(f"x_{n}") for n in group)
        )
        for group in PHONE_GROUPS
    ]
    for prefix, title in (("web", "Web app"), ("admin", "Admin panel")):
        out += [_screen_frame(p, title, _label(p.stem)) for p in sorted(SCREENS.glob(f"{prefix}_*.png"))]
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seconds", type=float, default=2.2, help="time each frame is shown")
    parser.add_argument("--width", type=int, default=960, help="width of the GIF in pixels")
    args = parser.parse_args()
    if shutil.which("ffmpeg") is None:
        sys.exit("ffmpeg is not on PATH")
    with tempfile.TemporaryDirectory() as tmp:
        for i, frame in enumerate(frames()):
            frame.save(Path(tmp) / f"{i:03d}.png")
        graph = (
            f"fps=10,scale={args.width}:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128:stats_mode=diff[p];"
            "[b][p]paletteuse=dither=none:diff_mode=rectangle"
        )
        subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-y",
                "-framerate",
                f"1/{args.seconds}",
                "-i",
                f"{tmp}/%03d.png",
                "-vf",
                graph,
                "-loop",
                "0",
                str(OUTPUT),
            ],
            check=True,
        )
    print(f"wrote {OUTPUT.relative_to(REPO)} ({OUTPUT.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
