"""Draw the PAI app icon at every size the Android app and the web build need.

Run from the repo root: ``.venv/bin/python scripts/generate_app_icons.py``. One drawing (a blue-to-purple square with
"PAI") feeds the Android launcher icons (legacy, adaptive foreground/background), the web icons and the favicon, so every
platform shows the same picture. Replace the look by editing ``draw_*`` below, then rerun and commit the PNGs.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent / "frontend"
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
TOP_LEFT = (37, 99, 235)  # #2563eb
BOTTOM_RIGHT = (124, 58, 237)  # #7c3aed
DOT = (253, 230, 138)
SS = 4  # draw 4x larger, then shrink: smooth edges

ANDROID_LEGACY = {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}
ANDROID_ADAPTIVE = {"mdpi": 108, "hdpi": 162, "xhdpi": 216, "xxhdpi": 324, "xxxhdpi": 432}


def gradient(size: int) -> Image.Image:
    """Diagonal gradient, full square."""
    img = Image.new("RGB", (size, size))
    px = img.load()
    for y in range(size):
        for x in range(size):
            t = (x + y) / (2 * (size - 1))
            px[x, y] = tuple(round(a + (b - a) * t) for a, b in zip(TOP_LEFT, BOTTOM_RIGHT, strict=True))
    return img


def mark(size: int, scale: float) -> Image.Image:
    """The "PAI" lettering and dot on a transparent square; ``scale`` is the share of the width the artwork may use."""
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    font = ImageFont.truetype(FONT, round(size * 0.40 * scale))
    d.text((size / 2, size * (0.5 + 0.02 * scale)), "PAI", font=font, fill="white", anchor="mm")
    r = size * 0.055 * scale
    cx, cy = size / 2 + size * 0.30 * scale, size / 2 - size * 0.27 * scale
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=DOT)
    return layer


def draw_rounded(size: int, radius: float = 0.22) -> Image.Image:
    """Legacy launcher icon: rounded square with the mark."""
    big = size * SS
    img = gradient(big).convert("RGBA")
    img.alpha_composite(mark(big, 1.0))
    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, big - 1, big - 1), radius=big * radius, fill=255)
    img.putalpha(mask)
    return img.resize((size, size), Image.LANCZOS)


def draw_full_bleed(size: int, scale: float) -> Image.Image:
    """Square with no rounding (the platform masks it): adaptive background / maskable web icon."""
    big = size * SS
    img = gradient(big).convert("RGBA")
    img.alpha_composite(mark(big, scale))
    return img.resize((size, size), Image.LANCZOS)


def draw_foreground(size: int) -> Image.Image:
    """Adaptive foreground: only the mark, kept inside the central 66% that no mask ever cuts."""
    big = size * SS
    return mark(big, 0.62).resize((size, size), Image.LANCZOS)


def save(img: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, optimize=True)
    print(f"wrote {path.relative_to(ROOT.parent)}")


def main() -> None:
    res = ROOT / "android/app/src/main/res"
    for dpi, px in ANDROID_LEGACY.items():
        save(draw_rounded(px), res / f"mipmap-{dpi}/ic_launcher.png")
    for dpi, px in ANDROID_ADAPTIVE.items():
        save(draw_foreground(px), res / f"mipmap-{dpi}/ic_launcher_foreground.png")
        save(gradient(px).convert("RGBA"), res / f"mipmap-{dpi}/ic_launcher_background.png")
    anydpi = res / "mipmap-anydpi-v26/ic_launcher.xml"
    anydpi.parent.mkdir(parents=True, exist_ok=True)
    anydpi.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<adaptive-icon xmlns:android="http://schemas.android.com/apk/res/android">\n'
        '    <background android:drawable="@mipmap/ic_launcher_background"/>\n'
        '    <foreground android:drawable="@mipmap/ic_launcher_foreground"/>\n'
        "</adaptive-icon>\n",
        encoding="utf-8",
    )
    print(f"wrote {anydpi.relative_to(ROOT.parent)}")
    web = ROOT / "web"
    for px in (192, 512):
        save(draw_rounded(px), web / f"icons/Icon-{px}.png")
        save(draw_full_bleed(px, 0.8), web / f"icons/Icon-maskable-{px}.png")
    save(draw_rounded(32), web / "favicon.png")


if __name__ == "__main__":
    main()
