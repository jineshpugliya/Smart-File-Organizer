"""Generate assets/icon.ico (multi-size) so builds never depend on a binary download.

Usage:  python tools/make_icon.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent


def draw(size: int = 256) -> Image.Image:
    k = 4
    s = size * k
    im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([0, 0, s - 1, s - 1], radius=s * 0.22, fill="#3B82F6")
    # folder
    d.rounded_rectangle([s * .16, s * .26, s * .48, s * .38], radius=s * .04, fill="#DBEAFE")
    d.rounded_rectangle([s * .16, s * .32, s * .84, s * .80], radius=s * .06, fill="#EFF6FF")
    # three coloured "sorted" bars
    for i, color in enumerate(("#8B5CF6", "#14B8A6", "#F97316")):
        y = s * (.43 + i * .11)
        d.rounded_rectangle([s * .26, y, s * (.74 - i * .12), y + s * .065], radius=s * .03,
                            fill=color)
    return im.resize((size, size), Image.Resampling.LANCZOS)


def main() -> None:
    out = ROOT / "assets" / "icon.ico"
    out.parent.mkdir(parents=True, exist_ok=True)
    img = draw(256)
    img.save(out, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128),
                         (256, 256)])
    img.save(ROOT / "assets" / "icon.png")
    print(f"Wrote {out}")


if __name__ == "__main__":
    main()
