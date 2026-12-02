"""Single source of truth for categories, extensions, thresholds and defaults.

Adding a category takes about five lines: append a :class:`CategoryDef` to
``CATEGORIES`` (and, if it is optional, it automatically gets a Settings toggle).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

APP_NAME = "Smart File Organizer"
APP_ID = "SmartFileOrganizer"


def app_data_dir() -> Path:
    """Return (and create) ``%APPDATA%/SmartFileOrganizer``.

    ``SFO_APP_DIR`` overrides the location, which tests use to stay isolated.
    """
    override = os.environ.get("SFO_APP_DIR")
    if override:
        base = Path(override)
    else:
        root = os.environ.get("APPDATA") or str(Path.home() / ".config")
        base = Path(root) / APP_ID
    base.mkdir(parents=True, exist_ok=True)
    return base


# --------------------------------------------------------------------------- #
# Categories
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class CategoryDef:
    key: str
    label: str
    dest: str                       # relative destination folder, "/" separated
    extensions: frozenset[str]      # lowercase, without dot
    color: str                      # chip / icon colour
    optional: bool = False          # needs a Settings toggle to be active
    content_classified: bool = False


def _ext(*items: str) -> frozenset[str]:
    return frozenset(e.lower().lstrip(".") for e in items)


VIDEO_EXT = _ext("mp4", "mov", "avi", "mkv", "wmv", "flv", "webm", "m4v", "mpg",
                 "mpeg", "3gp", "mts", "m2ts", "ts", "vob")
DOCUMENT_EXT = _ext("pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "rtf",
                    "odt", "ods", "odp", "csv", "md", "epub")
# Images whose content is analysed (Notes vs General).
IMAGE_EXT = _ext("jpg", "jpeg", "png", "webp", "bmp", "tif", "tiff", "heic", "heif",
                 "gif", "avif")
# Camera RAW files: always "General", never decoded (large, slow, need extra codecs).
RAW_EXT = _ext("cr2", "cr3", "nef", "arw", "dng", "orf", "rw2", "raf", "srw", "pef")
HEIC_EXT = _ext("heic", "heif")
AUDIO_EXT = _ext("mp3", "wav", "flac", "aac", "ogg", "m4a", "wma", "opus", "aiff")
ARCHIVE_EXT = _ext("zip", "rar", "7z", "tar", "gz", "bz2", "xz", "tgz", "iso")
INSTALLER_EXT = _ext("exe", "msi", "msix", "appx", "appxbundle")

CAT_VIDEOS = "videos"
CAT_DOCUMENTS = "documents"
CAT_NOTES = "photos_notes"
CAT_GENERAL = "photos_general"
CAT_REVIEW = "needs_review"
CAT_AUDIO = "audio"
CAT_ARCHIVES = "archives"
CAT_INSTALLERS = "installers"
CAT_OTHERS = "others"

CATEGORIES: tuple[CategoryDef, ...] = (
    CategoryDef(CAT_VIDEOS, "Videos", "Videos", VIDEO_EXT, "#8B5CF6"),
    CategoryDef(CAT_DOCUMENTS, "Documents", "Documents", DOCUMENT_EXT, "#3B82F6"),
    CategoryDef(CAT_NOTES, "Photos / Notes & Documents", "Photos/Notes_and_Documents",
                IMAGE_EXT, "#14B8A6", content_classified=True),
    CategoryDef(CAT_GENERAL, "Photos / General", "Photos/General",
                IMAGE_EXT | RAW_EXT, "#F97316", content_classified=True),
    CategoryDef(CAT_REVIEW, "Needs Review", "Photos/Needs_Review", frozenset(), "#6B7280"),
    CategoryDef(CAT_AUDIO, "Audio", "Audio", AUDIO_EXT, "#EC4899", optional=True),
    CategoryDef(CAT_ARCHIVES, "Archives", "Archives", ARCHIVE_EXT, "#A16207", optional=True),
    CategoryDef(CAT_INSTALLERS, "Installers", "Installers", INSTALLER_EXT, "#DC2626",
                optional=True),
    CategoryDef(CAT_OTHERS, "Others", "Others", frozenset(), "#64748B"),
)

CATEGORY_BY_KEY: dict[str, CategoryDef] = {c.key: c for c in CATEGORIES}
OPTIONAL_CATEGORIES: tuple[CategoryDef, ...] = tuple(c for c in CATEGORIES if c.optional)
# Categories whose files start *unchecked* so they stay untouched unless opted in.
UNCHECKED_BY_DEFAULT = frozenset({CAT_REVIEW})

LOW_CONFIDENCE_COLOR = "#F59E0B"
ACCENT_COLOR = "#3B82F6"

# Compound extensions: the collision suffix goes before these, e.g. a_1.tar.gz
COMPOUND_EXTENSIONS: tuple[str, ...] = (".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst")

# --------------------------------------------------------------------------- #
# Scanner skip rules
# --------------------------------------------------------------------------- #

SKIP_DIR_NAMES = frozenset(n.lower() for n in (
    "$recycle.bin", "system volume information", "$windows.~bt", "$windows.~ws",
    "windowsapps", "config.msi",
))
SKIP_FILE_NAMES = frozenset(n.lower() for n in ("thumbs.db", "desktop.ini", "ehthumbs.db",
                                                ".ds_store", "icon\r"))
SKIP_FILE_PATTERNS: tuple[str, ...] = ("~$*", "*.tmp", "*.temp", "*.crdownload",
                                       "*.part", "*.partial", "*.sfo-partial", "*.lnk")
DESTINATION_MARKER = ".sfo-destination"

# Windows file attribute flags
FILE_ATTRIBUTE_READONLY = 0x1
FILE_ATTRIBUTE_HIDDEN = 0x2
FILE_ATTRIBUTE_SYSTEM = 0x4
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
FILE_ATTRIBUTE_OFFLINE = 0x1000
FILE_ATTRIBUTE_RECALL_ON_OPEN = 0x40000
FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
CLOUD_PLACEHOLDER_MASK = (FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_RECALL_ON_OPEN
                          | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS)

# --------------------------------------------------------------------------- #
# Image analysis
# --------------------------------------------------------------------------- #

ANALYZER_VERSION = 3          # bump to invalidate cached scores after retuning
ANALYSIS_MAX_EDGE = 800       # long edge of the downscaled copy used for analysis
OCR_MAX_EDGE = 1600           # OCR needs a bit more resolution than the heuristics
DEFAULT_THRESHOLD = 0.55
OCR_BAND = 0.20               # run OCR when |score - threshold| <= OCR_BAND
LOW_CONFIDENCE_BAND = 0.10    # "low confidence" when |score - threshold| <= this
LOGISTIC_GAIN = 4.0           # notes_score = 1 / (1 + exp(-GAIN * S))
OCR_TIMEOUT_SECONDS = 30

# Evidence weights. Each signal produces evidence in [-1, 1]; S = sum(w * e).
WEIGHTS: dict[str, float] = {
    "filename": 0.18,   # whole-token keyword match
    "exif": 0.05,       # camera EXIF -> General (deliberately weak)
    "screenshot": 0.12, # PNG/WebP without camera EXIF, screen-like size
    "paper": 0.22,      # bright, low-saturation dominant background
    "saturation": 0.10, # overall colourfulness (low -> Notes)
    "lines": 0.12,      # ruled horizontal lines (Hough)
    "text": 0.26,       # text-like ink blobs from adaptive threshold
    "skin": 0.20,       # skin-tone area (damped on paper / strong text)
    "face": 0.45,       # Haar face detection -> strongly General
    "nature": 0.18,     # smooth sky / greenery regions
    "ocr": 0.55,        # OCR word count + text area
}

NOTES_KEYWORDS = frozenset({
    "scan", "scanned", "scans", "screenshot", "screenshots", "screen", "capture",
    "note", "notes", "doc", "docs", "document", "documents", "whiteboard", "board",
    "receipt", "receipts", "invoice", "invoices", "bill", "page", "pages", "slide",
    "slides", "lecture", "notebook", "handwritten", "homework", "assignment", "form",
    "letter", "passport", "certificate", "statement", "contract", "memo",
    "camscanner", "ocr",
})
GENERAL_KEYWORDS = frozenset({
    "beach", "holiday", "vacation", "trip", "selfie", "portrait", "family", "party",
    "wedding", "birthday", "pano", "panorama", "sunset", "sunrise", "travel", "dog", "cat",
})
SCREEN_SIZES = frozenset({
    (1280, 720), (1366, 768), (1440, 900), (1536, 864), (1600, 900), (1680, 1050),
    (1920, 1080), (1920, 1200), (2560, 1440), (2560, 1600), (2880, 1800), (3840, 2160),
    (1170, 2532), (1080, 2400), (1080, 2340), (1284, 2778), (1179, 2556), (1290, 2796),
    (1080, 1920), (750, 1334), (828, 1792), (1242, 2688), (1440, 3200), (1440, 3120),
})

# --------------------------------------------------------------------------- #
# Execution
# --------------------------------------------------------------------------- #

COPY_CHUNK_SIZE = 4 * 1024 * 1024
QUICK_HASH_BYTES = 64 * 1024
FREE_SPACE_MARGIN = 50 * 1024 * 1024     # keep at least 50 MB free
MAX_IMAGE_WORKERS = 4
DEFAULT_HISTORY_LIMIT = 20

# --------------------------------------------------------------------------- #
# Default settings
# --------------------------------------------------------------------------- #

OCR_ENGINES = ("tesseract", "easyocr", "none")
THEMES = ("System", "Light", "Dark")
MODES = ("copy", "move")
