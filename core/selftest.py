"""Built-in diagnostics: ``SmartFileOrganizer.exe --self-test``.

Generates two neutral-named images (a text page and a landscape) in a temp folder,
classifies them and checks the results. Proves that a packaged build has working
Pillow / OpenCV / face-detector / OCR wiring without needing the test suite.
"""

from __future__ import annotations

import os
import tempfile
import time

from core import __version__, config


def _make_images(folder: str) -> tuple[str, str]:
    import cv2
    import numpy as np

    page = np.full((1100, 850, 3), 250, np.uint8)
    for i, y in enumerate(range(110, 1000, 42)):
        text = f"Meeting notes item {i + 1}: review budget and send the summary"
        cv2.putText(page, text[: 30 + (i * 7) % 25], (70, y), cv2.FONT_HERSHEY_SIMPLEX,
                    0.8, (30, 30, 30), 2, cv2.LINE_AA)
    rng = np.random.default_rng(7)
    land = np.zeros((600, 900, 3), np.uint8)
    land[:300] = (235, 170, 90)                      # sky (BGR)
    land[300:] = (40, 150, 60)                       # grass
    noise = rng.integers(-25, 25, (300, 900, 3))
    land[300:] = np.clip(land[300:].astype(int) + noise, 0, 255).astype(np.uint8)
    p1, p2 = os.path.join(folder, "image_a.jpg"), os.path.join(folder, "image_b.jpg")
    cv2.imwrite(p1, page)
    cv2.imwrite(p2, land)
    return p1, p2


def run_self_test() -> tuple[bool, list[str]]:
    lines = [f"{config.APP_NAME} {__version__} self-test"]
    ok = True
    try:
        import cv2
        import PIL
        lines.append(f"OpenCV {cv2.__version__}, Pillow {PIL.__version__}")
        from core.image_analyzer import HEIF_AVAILABLE, ImageAnalyzer, find_tesseract
        from core.models import FileItem

        from core.settings import SettingsStore
        tess = find_tesseract(SettingsStore().load().tesseract_path)
        lines.append(f"HEIC support: {'yes' if HEIF_AVAILABLE else 'no'}")
        lines.append(f"Tesseract: {tess or 'not found (heuristics only)'}")
        analyzer = ImageAnalyzer(ocr_engine="tesseract" if tess else "none")
        lines.append(f"Face detector: {'ok' if analyzer._cascade() else 'UNAVAILABLE'}")  # noqa: SLF001
        if not analyzer._cascade():  # noqa: SLF001
            ok = False

        with tempfile.TemporaryDirectory(prefix="sfo_selftest_") as tmp:
            notes_img, general_img = _make_images(tmp)
            for path, want in ((notes_img, "notes"), (general_img, "general")):
                st = os.stat(path)
                item = FileItem(path=path, rel_dir="", name=os.path.basename(path),
                                ext="jpg", size=st.st_size, mtime_ns=st.st_mtime_ns)
                t0 = time.perf_counter()
                a = analyzer.analyze(item)
                ms = (time.perf_counter() - t0) * 1000
                got = None if a.score is None else (
                    "notes" if a.score >= config.DEFAULT_THRESHOLD else "general")
                passed = got == want
                ok &= passed
                lines.append(f"{'PASS' if passed else 'FAIL'}  expected {want:<7} got "
                             f"{got} score={a.score} ({ms:.0f} ms)  {a.reason}")
    except Exception as exc:  # noqa: BLE001 - diagnostics must report, not crash
        ok = False
        lines.append(f"FAIL  {type(exc).__name__}: {exc}")
    lines.append("RESULT: " + ("OK" if ok else "FAILED"))
    return ok, lines
