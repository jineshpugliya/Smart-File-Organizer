# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for Smart File Organizer.

Build:   pyinstaller app.spec --noconfirm
Output:  dist/SmartFileOrganizer/SmartFileOrganizer.exe   (one-folder build)

Handles the known pitfalls:
* CustomTkinter theme JSON + assets  -> collect_data_files("customtkinter")
* OpenCV Haar cascade XML            -> copied into cv2/data
* Tesseract (external program)       -> bundled automatically if a "tesseract"
  folder (tesseract.exe + tessdata) exists next to this spec; otherwise users
  install it or set its path in Settings.
* EasyOCR / PyTorch                  -> excluded (1 GB+); optional add-on only.
"""

import os
from pathlib import Path

import cv2
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH)
APP_NAME = "SmartFileOrganizer"

datas = []
datas += collect_data_files("customtkinter")
datas.append((str(ROOT / "assets"), "assets"))

cascade = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
if cascade.exists():
    datas.append((str(cascade), "cv2/data"))

# Optional bundled Tesseract: put tesseract.exe, its DLLs and tessdata/ in ./tesseract
tess_dir = ROOT / "tesseract"
if (tess_dir / "tesseract.exe").exists():
    datas.append((str(tess_dir), "tesseract"))

hiddenimports = []
try:
    hiddenimports += collect_submodules("pillow_heif")
except Exception:
    pass

excludes = ["torch", "torchvision", "easyocr", "matplotlib", "scipy", "pandas",
            "IPython", "notebook", "pytest"]

a = Analysis(
    ["main.py"],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name=APP_NAME,
    icon=str(ROOT / "assets" / "icon.ico"),
    console=False,              # --noconsole
    disable_windowed_traceback=False,
    upx=False,                  # UPX increases antivirus false positives
    version=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name=APP_NAME,
)
