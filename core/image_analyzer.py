"""Offline "Notes & Documents" vs "General photo" scoring.

Layered pipeline, cheapest first:

* Stage 0 - metadata: whole-token filename keywords, camera EXIF, screenshot hints.
* Stage 1 - OpenCV heuristics on a <= 800 px copy: paper background, colourfulness,
  ruled lines, text-line structure, skin tones, faces, sky/greenery.
* Stage 2 - OCR (Tesseract or EasyOCR), only when the heuristic score is within
  ``OCR_BAND`` of the threshold.

Each signal yields evidence ``e`` in [-1, 1] (positive = Notes). The weighted sum
``S = sum(w * e)`` is squashed with a logistic: ``score = 1 / (1 + exp(-4 S))``.
Images are always decoded with Pillow (Unicode and ``\\\\?\\`` paths work) and
handed to OpenCV as NumPy arrays.
"""

from __future__ import annotations

import io
import logging
import math
import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from typing import Any, Optional

import numpy as np
from PIL import Image, ImageOps

from . import config
from .cache import AnalysisCache
from .models import FileItem, ImageAnalysis
from .utils import long_path, no_window_flags, resource_path

log = logging.getLogger(__name__)

try:
    import cv2  # type: ignore
    cv2.setNumThreads(1)            # one thread per worker; we parallelise per image
    _CV2_ERROR: Optional[str] = None
except ImportError as exc:          # pragma: no cover - dependency missing
    cv2 = None  # type: ignore
    _CV2_ERROR = str(exc)

try:
    import pillow_heif  # type: ignore
    pillow_heif.register_heif_opener()
    HEIF_AVAILABLE = True
except Exception:                   # noqa: BLE001 - optional dependency, any failure = off
    HEIF_AVAILABLE = False

try:  # AVIF is built into Pillow >= 11.2; older versions may have the plugin.
    import pillow_avif  # type: ignore  # noqa: F401
except Exception:                   # noqa: BLE001
    pass

Image.MAX_IMAGE_PIXELS = 400_000_000    # allow big panoramas, still stop bombs

_TOKEN_RE = re.compile(r"[a-z]+")
_EXIF_MAKE, _EXIF_MODEL, _EXIF_SOFTWARE = 271, 272, 305
_EXIF_IFD, _GPS_IFD = 0x8769, 0x8825
_EXIF_FOCAL = 37386


# --------------------------------------------------------------------------- #
# OCR engines
# --------------------------------------------------------------------------- #

@dataclass
class OcrResult:
    words: int
    mean_conf: float
    area_ratio: float


def find_tesseract(custom_path: str = "") -> Optional[str]:
    """Locate tesseract.exe: Settings path, bundled copy, PATH, default installs."""
    candidates: list[str] = []
    # Explorer's "Copy as path" wraps the path in quotes
    custom_path = (custom_path or "").strip().strip('"').strip()
    if custom_path:
        candidates.append(custom_path)
        if os.path.isdir(custom_path):
            candidates.append(os.path.join(custom_path, "tesseract.exe"))
    candidates.append(str(resource_path("tesseract/tesseract.exe")))
    which = shutil.which("tesseract")
    if which:
        candidates.append(which)
    for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env)
        if base:
            candidates.append(os.path.join(base, "Tesseract-OCR", "tesseract.exe"))
            candidates.append(os.path.join(base, "Programs", "Tesseract-OCR", "tesseract.exe"))
    for cand in candidates:
        if cand and os.path.isfile(cand):
            return cand
    return None


class TesseractOcr:
    name = "tesseract"

    def __init__(self, exe: str) -> None:
        self.exe = exe
        self._env = dict(os.environ)
        self._env["OMP_THREAD_LIMIT"] = "1"
        tessdata = os.path.join(os.path.dirname(exe), "tessdata")
        if os.path.isdir(tessdata):
            # The language data next to *this* tesseract.exe always wins: a global
            # TESSDATA_PREFIX left by another install may hold an incompatible
            # version. Without local tessdata the user's variable is kept.
            self._env["TESSDATA_PREFIX"] = tessdata

    def version(self) -> str:
        out = subprocess.run([self.exe, "--version"], capture_output=True, timeout=10,
                             creationflags=no_window_flags(), env=self._env)
        text = (out.stdout or out.stderr).decode("utf-8", "replace").splitlines()
        return text[0] if text else "tesseract"

    def read(self, gray: np.ndarray) -> OcrResult:
        buf = io.BytesIO()
        Image.fromarray(gray).save(buf, format="PNG")
        proc = subprocess.run(
            [self.exe, "stdin", "stdout", "--psm", "3", "tsv"],
            input=buf.getvalue(), capture_output=True, timeout=config.OCR_TIMEOUT_SECONDS,
            creationflags=no_window_flags(), env=self._env)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.decode("utf-8", "replace").strip()[:200]
                               or f"tesseract exit code {proc.returncode}")
        h, w = gray.shape[:2]
        words, confs, area = 0, [], 0
        for line in proc.stdout.decode("utf-8", "replace").splitlines()[1:]:
            parts = line.split("\t")
            if len(parts) < 12 or parts[0] != "5":
                continue
            text = parts[11].strip()
            try:
                conf = float(parts[10])
                bw, bh = int(parts[8]), int(parts[9])
            except ValueError:
                continue
            if conf < 30 or sum(ch.isalnum() for ch in text) < 2:
                continue
            words += 1
            confs.append(conf)
            area += bw * bh
        return OcrResult(words, float(np.mean(confs)) if confs else 0.0,
                         min(1.0, area / float(max(1, w * h))))


class EasyOcrEngine:
    name = "easyocr"
    _reader: Any = None
    _lock = threading.Lock()

    @classmethod
    def available(cls) -> bool:
        try:
            import easyocr  # type: ignore  # noqa: F401
            return True
        except Exception:   # noqa: BLE001
            return False

    def read(self, gray: np.ndarray) -> OcrResult:
        with EasyOcrEngine._lock:
            if EasyOcrEngine._reader is None:
                import easyocr  # type: ignore
                model_dir = str(config.app_data_dir() / "easyocr_models")
                EasyOcrEngine._reader = easyocr.Reader(
                    ["en"], gpu=False, model_storage_directory=model_dir, verbose=False)
            results = EasyOcrEngine._reader.readtext(gray)
        h, w = gray.shape[:2]
        words, confs, area = 0, [], 0.0
        for box, text, conf in results:
            if conf < 0.3:
                continue
            n = max(1, len(str(text).split()))
            words += n
            confs.append(conf * 100)
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
            area += (max(xs) - min(xs)) * (max(ys) - min(ys))
        return OcrResult(words, float(np.mean(confs)) if confs else 0.0,
                         min(1.0, area / float(max(1, w * h))))


# --------------------------------------------------------------------------- #
# Analyzer
# --------------------------------------------------------------------------- #

class ImageAnalyzer:
    """Scores images. Thread-safe: one instance is shared by the worker pool."""

    def __init__(self, ocr_engine: str = "tesseract", tesseract_path: str = "",
                 threshold: float = config.DEFAULT_THRESHOLD,
                 cache: Optional[AnalysisCache] = None) -> None:
        self.threshold = threshold
        self.cache = cache
        self.ocr: Any = None
        self.ocr_mode = 0
        self.ocr_notice: Optional[str] = None
        self._local = threading.local()
        if ocr_engine == "easyocr":
            if EasyOcrEngine.available():
                self.ocr, self.ocr_mode = EasyOcrEngine(), 2
            else:
                self.ocr_notice = ("EasyOCR is not installed; using Tesseract instead. "
                                   "Install it with: pip install easyocr")
                ocr_engine = "tesseract"
        if ocr_engine == "tesseract":
            exe = find_tesseract(tesseract_path)
            if exe:
                self.ocr, self.ocr_mode = TesseractOcr(exe), 1
            else:
                self.ocr_notice = ("Tesseract OCR was not found, so photos are classified "
                                   "with image heuristics only. Install Tesseract (see README) "
                                   "or set its path in Settings for better accuracy.")
        self._ocr_failures = 0

    # ------------------------------------------------------------------ #
    @property
    def ocr_name(self) -> str:
        return getattr(self.ocr, "name", "none") if self.ocr else "none"

    def _cascade(self) -> Any:
        if cv2 is None:
            return None
        c = getattr(self._local, "cascade", None)
        if c is None:
            c = False
            try:
                path = os.path.join(cv2.data.haarcascades, "haarcascade_frontalface_default.xml")
                if not os.path.isfile(path):
                    path = str(resource_path("cv2/data/haarcascade_frontalface_default.xml"))
                cc = cv2.CascadeClassifier(path)
                c = cc if not cc.empty() else False
            except (cv2.error, AttributeError, OSError) as exc:
                log.warning("Face detector unavailable: %s", exc)
            self._local.cascade = c
        return c or None

    # ------------------------------------------------------------------ #
    def analyze(self, item: FileItem) -> ImageAnalysis:
        if self.cache is not None:
            cached = self.cache.get(item.path, item.size, item.mtime_ns, self.ocr_mode)
            if cached is not None and not self._needs_ocr(cached):
                return cached
        try:
            result = self._analyze_uncached(item)
        except Exception as exc:  # noqa: BLE001 - never crash on a bad image
            log.exception("Analysis failed for %s", item.path)
            result = ImageAnalysis(score=None, reason=f"Could not analyse: {exc}",
                                   error=str(exc))
        if self.cache is not None and result.error is None:
            self.cache.put(item.path, item.size, item.mtime_ns, self.ocr_mode, result)
        return result

    def _needs_ocr(self, a: ImageAnalysis) -> bool:
        return (self.ocr is not None and a.score is not None and not a.ocr_used
                and abs(a.score - self.threshold) <= config.OCR_BAND
                and a.error is None)

    def _analyze_uncached(self, item: FileItem) -> ImageAnalysis:
        if cv2 is None:
            return ImageAnalysis(score=None, reason=f"OpenCV unavailable: {_CV2_ERROR}",
                                 error="opencv missing")
        if item.ext in config.HEIC_EXT and not HEIF_AVAILABLE:
            return ImageAnalysis(score=None, reason="HEIC support not installed "
                                 "(pip install pillow-heif)", error="heic unsupported")
        loaded = load_for_analysis(item.path)
        if isinstance(loaded, str):
            return ImageAnalysis(score=None, reason=loaded, error=loaded)
        rgb_big, meta = loaded

        evidence: dict[str, float] = {}
        notes: dict[str, str] = {}
        self._stage0(item, meta, rgb_big.shape, evidence, notes)
        rgb = downscale(rgb_big, config.ANALYSIS_MAX_EDGE)
        self._stage1(rgb, evidence, notes)
        score = combine(evidence)

        ocr_used = False
        if self.ocr is not None and abs(score - self.threshold) <= config.OCR_BAND \
                and self._ocr_failures < 5:
            gray_big = cv2.cvtColor(downscale(rgb_big, config.OCR_MAX_EDGE),
                                    cv2.COLOR_RGB2GRAY)
            try:
                ocr = self.ocr.read(gray_big)
                ocr_used = True
                e = 1.5 * (0.6 * clamp(ocr.words / 15.0, 0, 1)
                           + 0.4 * clamp(ocr.area_ratio / 0.08, 0, 1)) - 0.5
                if e > 0 and ocr.mean_conf < 45:
                    e *= 0.5
                evidence["ocr"] = clamp(e, -1, 1)
                notes["ocr"] = f"OCR found {ocr.words} word{'s' if ocr.words != 1 else ''}"
                score = combine(evidence)
            except Exception as exc:  # noqa: BLE001 - OCR is optional: any failure
                # (e.g. a torch/EasyOCR internal error) falls back to the heuristic
                # score instead of sending the photo to Needs Review.
                self._ocr_failures += 1
                log.warning("OCR failed for %s: %s", item.path, exc)

        return ImageAnalysis(score=round(score, 4), reason=build_reason(evidence, notes),
                             ocr_used=ocr_used,
                             evidence={k: round(v, 3) for k, v in evidence.items()})

    # ------------------------------------------------------------------ #
    @staticmethod
    def _stage0(item: FileItem, meta: dict[str, Any], shape: tuple[int, ...],
                evidence: dict[str, float], notes: dict[str, str]) -> None:
        stem = os.path.splitext(item.name)[0].lower()
        tokens = set(_TOKEN_RE.findall(stem))
        if tokens & config.NOTES_KEYWORDS:
            evidence["filename"] = 1.0
            notes["filename"] = f"filename mentions '{sorted(tokens & config.NOTES_KEYWORDS)[0]}'"
        elif tokens & config.GENERAL_KEYWORDS:
            evidence["filename"] = -1.0
            notes["filename"] = f"filename mentions '{sorted(tokens & config.GENERAL_KEYWORDS)[0]}'"

        camera = meta.get("camera", False)
        if camera:
            evidence["exif"] = -1.0 if (meta.get("gps") or meta.get("focal")) else -0.5
            notes["exif"] = "camera EXIF"

        h, w = meta.get("orig_size", (shape[0], shape[1]))
        software = str(meta.get("software", "")).lower()
        if not camera:
            screen = (w, h) in config.SCREEN_SIZES or (h, w) in config.SCREEN_SIZES
            if screen or "screenshot" in software or "snipping" in software:
                evidence["screenshot"] = 1.0
                notes["screenshot"] = "screenshot-sized image"
            elif item.ext in ("png", "webp", "bmp", "gif"):
                evidence["screenshot"] = 0.5
                notes["screenshot"] = f"app-generated {item.ext.upper()}"

    def _stage1(self, rgb: np.ndarray, evidence: dict[str, float],
                notes: dict[str, str]) -> None:
        h, w = rgb.shape[:2]
        hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
        hue, sat, val = hsv[..., 0], hsv[..., 1], hsv[..., 2]
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

        # --- paper background -------------------------------------------------
        white = (sat < 50) & (val > 165)
        cream = (hue >= 15) & (hue <= 35) & (sat < 110) & (val > 185)
        paper_mask = white | cream
        paper = float(paper_mask.mean())
        dark = float(((val < 70) & (sat < 60)).mean())
        if dark > 0.55 and paper < 0.25:          # blackboard / dark-mode screenshot
            paper_e = clamp((dark - 0.55) / 0.3, 0, 1) * 0.6
            gray_for_text = 255 - gray
            notes["paper"] = "dark uniform background"
        else:
            paper_e = clamp((paper - 0.30) / 0.30, -1, 1)
            gray_for_text = gray
            notes["paper"] = ("paper-like background" if paper_e > 0
                              else "no paper-like background")
        evidence["paper"] = paper_e

        # --- colourfulness (Hasler & Suesstrunk) ------------------------------
        r, g, b = (rgb[..., i].astype(np.float32) for i in range(3))
        rg, yb = r - g, 0.5 * (r + g) - b
        colorful = math.sqrt(rg.std() ** 2 + yb.std() ** 2) \
            + 0.3 * math.sqrt(rg.mean() ** 2 + yb.mean() ** 2)
        evidence["saturation"] = clamp((32.0 - colorful) / 25.0, -1, 1)
        notes["saturation"] = "low colour" if colorful < 32 else "colourful"

        # --- ruled lines (only meaningful on paper-like images) ----------------
        lines = None
        if paper_e > -0.5:
            edges = cv2.Canny(gray, 50, 150)
            lines = cv2.HoughLinesP(edges, 1, np.pi / 180, threshold=80,
                                    minLineLength=int(w * 0.35), maxLineGap=12)
        rows: set[int] = set()
        if lines is not None:
            for x1, y1, x2, y2 in lines[:, 0]:
                if abs(y2 - y1) <= max(2, 0.03 * abs(x2 - x1)):
                    rows.add(int((y1 + y2) / 2) // 6)
        ruled = len(rows)
        evidence["lines"] = clamp((ruled - 2) / 8.0, 0, 1)
        if ruled >= 3:
            notes["lines"] = f"{ruled} ruled lines"

        # --- text-line structure ----------------------------------------------
        # Text sits on a uniform background; natural textures (foliage, hair,
        # fabric) also produce character-sized blobs but on a busy background.
        local_std = cv2.blur(cv2.absdiff(gray, cv2.blur(gray, (7, 7))), (7, 7))
        uniform = float((local_std < 6).mean())
        text_lines, text_area = detect_text_lines(gray_for_text)
        combined = 0.6 * clamp(text_lines / 12.0, 0, 1) + 0.4 * clamp(text_area / 0.15, 0, 1)
        text_e = clamp(1.4 * combined - 0.3, -0.3, 1)
        if text_e > 0:
            text_e *= clamp((uniform - 0.15) / 0.35, 0.15, 1.0)
        evidence["text"] = text_e
        notes["text"] = (f"{text_lines} text-like lines" if text_lines
                         else "no text structure")
        text_pos = max(0.0, text_e)

        # --- skin tones (excluding paper-like pixels) ------------------------
        ycc = cv2.cvtColor(rgb, cv2.COLOR_RGB2YCrCb)
        cr, cb = ycc[..., 1], ycc[..., 2]
        skin = ((cr >= 138) & (cr <= 175) & (cb >= 85) & (cb <= 128)
                & (sat >= 50) & (val >= 60) & ((hue <= 22) | (hue >= 170)) & ~paper_mask)
        skin_ratio = float(skin.mean()) * (1.0 - text_pos)
        evidence["skin"] = -clamp((skin_ratio - 0.04) / 0.20, 0, 1)
        if skin_ratio > 0.06:
            notes["skin"] = "skin tones"

        # --- faces ---------------------------------------------------------------
        # Skipped when paper + text evidence is already decisive (early stop).
        cascade = self._cascade()
        face_e = 0.0
        if cascade is not None and not (paper_e > 0.5 and text_e > 0.6):
            small = downscale(gray, 480)
            sh, sw = small.shape[:2]
            min_side = max(20, min(sh, sw) // 12)
            try:
                faces = cascade.detectMultiScale(small, scaleFactor=1.12, minNeighbors=6,
                                                 minSize=(min_side, min_side))
            except cv2.error:
                faces = ()
            if len(faces):
                area = sum(int(fw) * int(fh) for _, _, fw, fh in faces) / float(sh * sw)
                face_e = -clamp(area / 0.02, 0.4, 1.0) * (1.0 - 0.6 * text_pos)
                notes["face"] = f"{len(faces)} face{'s' if len(faces) > 1 else ''} detected"
        evidence["face"] = face_e

        # --- sky / greenery ----------------------------------------------------
        sky = (hue >= 90) & (hue <= 130) & (sat > 40) & (val > 90)
        green = (hue >= 33) & (hue <= 85) & (sat > 60) & (val > 40)
        smooth_sky = sky & (local_std < 6)
        nature = float(smooth_sky.mean()) + float(green.mean())
        evidence["nature"] = -clamp((nature - 0.05) / 0.30, 0, 1)
        if nature > 0.1:
            notes["nature"] = "sky / greenery"


# --------------------------------------------------------------------------- #
# Helpers (module level so tests can use them)
# --------------------------------------------------------------------------- #

def clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else hi if x > hi else x


def combine(evidence: dict[str, float]) -> float:
    s = sum(config.WEIGHTS.get(k, 0.0) * v for k, v in evidence.items())
    return 1.0 / (1.0 + math.exp(-config.LOGISTIC_GAIN * s))


_LABELS = {
    "filename": "filename", "exif": "camera EXIF", "screenshot": "screenshot",
    "paper": "background", "saturation": "colour", "lines": "ruled lines",
    "text": "text", "skin": "skin tones", "face": "faces", "nature": "sky / greenery",
    "ocr": "OCR",
}


def build_reason(evidence: dict[str, float], notes: dict[str, str]) -> str:
    contrib = sorted(((config.WEIGHTS.get(k, 0) * v, k) for k, v in evidence.items()),
                     key=lambda t: -abs(t[0]))
    parts = []
    for c, k in contrib:
        if abs(c) < 0.02:
            continue
        parts.append(notes.get(k, _LABELS.get(k, k)))
        if len(parts) == 3:
            break
    return ", ".join(parts) if parts else "no strong signals"


def downscale(rgb: np.ndarray, max_edge: int) -> np.ndarray:
    h, w = rgb.shape[:2]
    scale = max_edge / float(max(h, w))
    if scale >= 1.0:
        return rgb
    return cv2.resize(rgb, (max(1, int(w * scale)), max(1, int(h * scale))),
                      interpolation=cv2.INTER_AREA)


def detect_text_lines(gray: np.ndarray) -> tuple[int, float]:
    """Count text-line-shaped blobs built from character-sized components.

    Returns (line_count, fraction of the image covered by those lines).
    """
    h, w = gray.shape[:2]
    n = float(h * w)
    blur = cv2.GaussianBlur(gray, (3, 3), 0)
    binary = cv2.adaptiveThreshold(blur, 255, cv2.ADAPTIVE_THRESH_MEAN_C,
                                   cv2.THRESH_BINARY_INV, 25, 15)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(binary, connectivity=8)
    if count <= 1:
        return 0, 0.0
    bw, bh, area = stats[:, 2], stats[:, 3], stats[:, 4]
    fill = area / np.maximum(1, bw * bh)
    aspect = bw / np.maximum(1, bh)
    keep = ((area >= 6) & (bh >= 4) & (bh <= max(6, 0.06 * h)) & (bw <= 0.15 * w)
            & (aspect >= 0.08) & (aspect <= 12) & (fill >= 0.08) & (fill <= 0.95))
    keep[0] = False
    if keep.sum() < 8:
        return 0, 0.0
    chars = (keep[labels]).astype(np.uint8) * 255
    med_h = float(np.median(bh[keep]))
    kx = int(clamp(med_h * 1.6, 5, 40))
    merged = cv2.dilate(chars, cv2.getStructuringElement(cv2.MORPH_RECT, (kx, 1)))
    merged = cv2.morphologyEx(merged, cv2.MORPH_CLOSE,
                              cv2.getStructuringElement(cv2.MORPH_RECT, (kx, 3)))
    c2, _, st2, _ = cv2.connectedComponentsWithStats(merged, connectivity=8)
    lines, covered = 0, 0.0
    for i in range(1, c2):
        x, y, lw, lh, la = st2[i]
        if lw >= max(4 * lh, 0.06 * w) and lh <= max(8, 0.08 * h) and lh >= 3:
            if la / float(lw * lh) >= 0.35:
                lines += 1
                covered += lw * lh
    return lines, min(1.0, covered / n)


def load_for_analysis(path: str) -> "tuple[np.ndarray, dict[str, Any]] | str":
    """Decode with Pillow, fix orientation, flatten alpha onto white.

    Returns ``(rgb_array <= OCR_MAX_EDGE, metadata)`` or an error message.
    """
    try:
        with Image.open(long_path(path)) as im:
            meta: dict[str, Any] = {"orig_size": (im.height, im.width)}
            try:
                exif = im.getexif()
                meta["camera"] = bool(exif.get(_EXIF_MAKE) or exif.get(_EXIF_MODEL))
                meta["software"] = exif.get(_EXIF_SOFTWARE, "")
                try:
                    meta["gps"] = bool(exif.get_ifd(_GPS_IFD))
                    meta["focal"] = bool(exif.get_ifd(_EXIF_IFD).get(_EXIF_FOCAL))
                except (KeyError, AttributeError, TypeError, ValueError):
                    pass
            except (AttributeError, OSError, ValueError, TypeError, SyntaxError):
                meta["camera"] = False
            try:
                im.seek(0)
            except EOFError:
                pass
            if im.format == "JPEG":
                im.draft("RGB", (config.OCR_MAX_EDGE, config.OCR_MAX_EDGE))
            im = ImageOps.exif_transpose(im) or im
            if im.mode in ("RGBA", "LA", "P", "PA") or "transparency" in im.info:
                im = im.convert("RGBA")
                bg = Image.new("RGBA", im.size, (255, 255, 255, 255))
                bg.alpha_composite(im)
                im = bg
            im = im.convert("RGB")
            im.thumbnail((config.OCR_MAX_EDGE, config.OCR_MAX_EDGE), Image.Resampling.LANCZOS)
            arr = np.asarray(im, dtype=np.uint8).copy()
    except Image.DecompressionBombError:
        return "Image is too large to analyse safely"
    except FileNotFoundError:
        return "File not found"
    except PermissionError:
        return "Permission denied"
    except (OSError, ValueError, SyntaxError, TypeError, EOFError) as exc:
        return f"Unreadable or corrupt image ({exc.__class__.__name__})"
    if arr.ndim != 3 or arr.shape[0] < 8 or arr.shape[1] < 8:
        return "Image is too small to analyse"
    return arr, meta
