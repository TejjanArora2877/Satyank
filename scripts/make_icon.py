"""Draws Satyank's app icon (backend/assets/satyank.ico) from the brand mark.

The mark is the same as the favicon in frontend/index.html: a #2b50d8 rounded square
with a white check, on a 32-unit grid. Run again after changing the mark:

    python scripts/make_icon.py
"""
from pathlib import Path

from PIL import Image, ImageDraw

ACCENT = (43, 80, 216, 255)
WHITE = (255, 255, 255, 255)
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
SUPERSAMPLE = 1024  # drawn large, then scaled down, for smooth edges at every size
OUT = Path(__file__).resolve().parent.parent / "backend" / "assets" / "satyank.ico"


def draw_mark(px: int) -> Image.Image:
    u = px / 32  # one unit of the 32-unit grid
    img = Image.new("RGBA", (px, px), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, px - 1, px - 1), radius=9 * u, fill=ACCENT)
    points = [(9 * u, 16.5 * u), (13.5 * u, 21 * u), (23 * u, 11.5 * u)]
    width = round(3 * u)
    d.line(points, fill=WHITE, width=width, joint="curve")
    r = width / 2  # round caps
    for x, y in (points[0], points[-1]):
        d.ellipse((x - r, y - r, x + r, y + r), fill=WHITE)
    return img


def main() -> None:
    big = draw_mark(SUPERSAMPLE)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    big.resize((256, 256), Image.Resampling.LANCZOS).save(OUT, sizes=[(s, s) for s in SIZES])
    print(f"Wrote {OUT}")


if __name__ == "__main__":
    main()
