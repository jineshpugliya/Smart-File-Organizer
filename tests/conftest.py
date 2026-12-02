"""Shared fixtures. Sample images are generated, so tests are deterministic and
license-free. Run ``python tests/conftest.py <folder>`` to write them to disk for
manual testing of the app."""

from __future__ import annotations

import os
import random
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

WORDS = ("the quick brown fox jumps over lazy dog meeting notes agenda budget review "
         "project plan action items deadline summary chapter lecture physics energy "
         "equation result total invoice amount paid date customer").split()


def _font(size: int) -> ImageFont.ImageFont:
    for name in ("arial.ttf", "segoeui.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _camera_exif() -> bytes:
    exif = Image.Exif()
    exif[271] = "Apple"
    exif[272] = "iPhone 14"
    return exif.tobytes()


def _noise(img: Image.Image, amount: float, seed: int) -> Image.Image:
    rng = np.random.default_rng(seed)
    arr = np.asarray(img).astype(np.int16)
    arr = arr + rng.normal(0, amount, arr.shape).astype(np.int16)
    return Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))


def _text_lines(draw: ImageDraw.ImageDraw, x0: int, y0: int, width: int, line_h: int,
                lines: int, fill, font, rnd: random.Random) -> None:
    y = y0
    for _ in range(lines):
        text, x = "", x0
        words = []
        while True:
            w = rnd.choice(WORDS)
            trial = " ".join(words + [w])
            if draw.textlength(trial, font=font) > width * rnd.uniform(0.7, 1.0):
                break
            words.append(w)
        text = " ".join(words)
        draw.text((x, y), text, fill=fill, font=font)
        y += line_h


def make_notebook_page(path: Path) -> None:
    rnd = random.Random(1)
    img = Image.new("RGB", (1200, 1600), (246, 243, 232))
    d = ImageDraw.Draw(img)
    for y in range(160, 1560, 48):
        d.line([(40, y), (1160, y)], fill=(150, 180, 220), width=2)
    d.line([(140, 0), (140, 1600)], fill=(220, 120, 120), width=2)
    _text_lines(d, 160, 125, 960, 48, 26, (30, 40, 110), _font(30), rnd)
    img = img.rotate(2, expand=False, fillcolor=(90, 80, 70)).filter(ImageFilter.GaussianBlur(0.8))
    _noise(img, 6, 1).save(path, quality=90, exif=_camera_exif())


def make_printed_document(path: Path) -> None:
    rnd = random.Random(2)
    img = Image.new("RGB", (1240, 1754), "white")
    d = ImageDraw.Draw(img)
    d.text((100, 80), "QUARTERLY REPORT", fill="black", font=_font(56))
    y = 200
    for _ in range(5):
        _text_lines(d, 100, y, 1040, 38, 7, (20, 20, 20), _font(26), rnd)
        y += 7 * 38 + 40
    img.save(path)


def make_whiteboard(path: Path) -> None:
    rnd = random.Random(3)
    img = Image.new("RGB", (1600, 1000), (228, 230, 232))
    d = ImageDraw.Draw(img)
    for i, color in enumerate([(20, 60, 160), (180, 30, 30), (20, 110, 40)]):
        _text_lines(d, 120, 100 + i * 280, 1300, 70, 4, color, _font(48), rnd)
    _noise(img.filter(ImageFilter.GaussianBlur(1.0)), 5, 3).save(path, quality=88)


def make_screenshot(path: Path) -> None:
    rnd = random.Random(4)
    img = Image.new("RGB", (1920, 1080), (250, 250, 250))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, 1920, 60], fill=(40, 90, 200))
    d.rectangle([0, 60, 300, 1080], fill=(235, 238, 242))
    _text_lines(d, 340, 100, 1500, 34, 26, (30, 30, 30), _font(22), rnd)
    img.save(path)


def make_beach(path: Path) -> None:
    w, h = 1600, 1066
    arr = np.zeros((h, w, 3), np.float32)
    for y in range(h):
        if y < h * 0.5:
            t = y / (h * 0.5)
            arr[y] = (90 + 80 * t, 150 + 60 * t, 235 - 10 * t)          # sky
        elif y < h * 0.65:
            arr[y] = (20, 100, 160)                                     # sea
        else:
            arr[y] = (225, 200, 150)                                    # sand
    img = _noise(Image.fromarray(arr.astype(np.uint8)), 7, 5)
    d = ImageDraw.Draw(img)
    d.ellipse([1200, 100, 1350, 250], fill=(255, 240, 180))             # sun
    img.filter(ImageFilter.GaussianBlur(1.2)).save(path, quality=90, exif=_camera_exif())


def make_portrait(path: Path) -> None:
    w, h = 1000, 1333
    rng = np.random.default_rng(6)
    bg = rng.normal(0, 1, (h // 20, w // 20, 3))
    bg = (np.array([70, 110, 60]) + bg * 25).clip(0, 255).astype(np.uint8)
    img = Image.fromarray(bg).resize((w, h), Image.Resampling.BICUBIC)
    d = ImageDraw.Draw(img)
    d.rectangle([180, 950, 820, 1333], fill=(40, 60, 120))              # shirt
    d.rectangle([420, 780, 580, 980], fill=(214, 160, 130))             # neck
    d.ellipse([280, 300, 720, 880], fill=(222, 168, 138))               # face
    d.ellipse([260, 220, 740, 520], fill=(60, 40, 30))                  # hair
    d.ellipse([290, 360, 710, 880], fill=(222, 168, 138))
    for cx in (410, 590):
        d.ellipse([cx - 35, 560, cx + 35, 600], fill="white")
        d.ellipse([cx - 14, 566, cx + 14, 594], fill=(60, 40, 30))
    d.arc([420, 700, 580, 790], 20, 160, fill=(150, 60, 60), width=8)
    _noise(img.filter(ImageFilter.GaussianBlur(2)), 5, 6).save(path, quality=90,
                                                               exif=_camera_exif())


def make_forest(path: Path) -> None:
    rng = np.random.default_rng(7)
    small = rng.normal(0, 1, (60, 90, 3))
    base = np.array([50, 120, 45]) + small * np.array([20, 40, 20])
    img = Image.fromarray(base.clip(0, 255).astype(np.uint8)).resize((1350, 900),
                                                                    Image.Resampling.BICUBIC)
    _noise(img, 12, 7).save(path, quality=90, exif=_camera_exif())


SAMPLES = {
    "notes": {"notebook_page.jpg": make_notebook_page,
              "IMG_20240101_doc.png": make_printed_document,
              "board_photo.jpg": make_whiteboard,
              "Screenshot 2024-05-01 101010.png": make_screenshot},
    "general": {"IMG_4821.jpg": make_beach,
                "IMG_4822.jpg": make_portrait,
                "DSC_0001.jpg": make_forest},
}


def write_samples(folder: Path) -> dict[str, list[Path]]:
    folder.mkdir(parents=True, exist_ok=True)
    out: dict[str, list[Path]] = {"notes": [], "general": [], "corrupt": []}
    for label, makers in SAMPLES.items():
        for name, fn in makers.items():
            p = folder / name
            fn(p)
            out[label].append(p)
    bad = folder / "broken_image.jpg"
    bad.write_bytes(b"\xff\xd8\xff\xe0 this is not really a jpeg" + os.urandom(64))
    out["corrupt"].append(bad)
    return out


@pytest.fixture(autouse=True)
def isolated_app_dir(tmp_path, monkeypatch):
    app_dir = tmp_path / "_appdata"
    monkeypatch.setenv("SFO_APP_DIR", str(app_dir))
    return app_dir


@pytest.fixture(scope="session")
def samples(tmp_path_factory) -> dict[str, list[Path]]:
    return write_samples(tmp_path_factory.mktemp("samples"))


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "sample_images")
    written = write_samples(target)
    print(f"Wrote {sum(len(v) for v in written.values())} sample images to {target.resolve()}")
