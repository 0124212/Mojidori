"""Draw Mojidori's icon files from the same shapes as static/favicon.svg.

    pip install pillow
    python packaging/make_icons.py

Writes packaging/windows/mojidori.ico, packaging/macos/mojidori.icns and
static/icon.png. Run it again only if the logo changes; the results are
committed so that building the app does not need Pillow.
"""

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
BLUE = (47, 91, 234, 255)
WHITE = (255, 255, 255, 255)
# The bars of the favicon on its 32-unit grid: x, top, bottom.
BARS = [(8, 13, 19), (12.5, 9.5, 22.5), (17, 12, 20), (21.5, 7.5, 24.5), (24.5, 13.5, 18.5)]
STROKE = 2.6


def draw(size: int, margin: float = 0.0) -> Image.Image:
    """The icon at `size` pixels; `margin` is the empty border, as a fraction."""
    scale = 4  # draw big, shrink for smooth edges
    full = size * scale
    image = Image.new("RGBA", (full, full), (0, 0, 0, 0))
    pen = ImageDraw.Draw(image)
    inset = full * margin
    unit = (full - 2 * inset) / 32
    pen.rounded_rectangle([inset, inset, full - inset, full - inset], radius=8 * unit, fill=BLUE)
    half = STROKE / 2
    for x, top, bottom in BARS:
        pen.rounded_rectangle(
            [inset + (x - half) * unit, inset + (top - half) * unit,
             inset + (x + half) * unit, inset + (bottom + half) * unit],
            radius=half * unit, fill=WHITE)
    return image.resize((size, size), Image.LANCZOS)


def main() -> None:
    sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
    frames = [draw(s) for s in sizes]
    frames[-1].save(ROOT / "packaging" / "windows" / "mojidori.ico",
                    append_images=frames[:-1], sizes=[(s, s) for s in sizes])
    # macOS icons sit inside the canvas with room for the system's shadow.
    draw(1024, margin=0.1).save(ROOT / "packaging" / "macos" / "mojidori.icns")
    draw(256).save(ROOT / "static" / "icon.png")


if __name__ == "__main__":
    main()
