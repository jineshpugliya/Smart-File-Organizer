# Smart File Organizer

A Windows 10/11 desktop app that turns a messy folder into a clean one, **safely**.

Pick a source and a destination, press **Scan**, review the preview, press **Apply**.
Videos, documents and photos are sorted into folders, and photos are split by
*content* into **Notes & Documents** (pages, whiteboards, receipts, screenshots) and
**General** (people, places, everything else) using fully offline image analysis.
Every run is journaled and can be **undone in one click**.

- 100 % offline: no cloud, no telemetry, no accounts.
- Nothing in your folders changes until you click **Apply**.
- Files are never overwritten: name clashes get `_1`, `_2`, …
- Copy (default) or Move, with live progress, ETA and Cancel.
- Undo works for completed, cancelled and even crashed runs.

---

## Quick start (run from source)

Requires **Python 3.10 – 3.12** (64-bit). The python.org installer is recommended
(see *Where your data lives* for why the Microsoft Store build can be confusing).

```bat
cd "Smart File Organizer"
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

Want something to try it on? Generate sample photos (notebook page, document,
whiteboard, screenshot, beach, portrait, forest, plus a corrupt file):

```bat
python tests\conftest.py C:\Temp\sfo_samples
```

## Optional: Tesseract OCR (recommended)

The classifier works without OCR. Tesseract improves accuracy on borderline
photos: it only runs on images whose score is close to the threshold.

1. Download the Windows installer from the UB-Mannheim build:
   <https://github.com/UB-Mannheim/tesseract/wiki>
2. Install it (default location `C:\Program Files\Tesseract-OCR`). The English
   language data is included.
3. The app finds it automatically in the default location or on `PATH`. If it is
   elsewhere, open **Settings → Photos & OCR**, click **Browse…**, select
   `tesseract.exe`, then **Test**.

If Tesseract is missing, the app shows a one-time notice and continues with
image heuristics only.

**Handwriting:** Tesseract is weak on handwriting. For better results, run
`pip install easyocr` and choose **EasyOCR** in Settings. It's slower and pulls in
PyTorch (~1 GB). It downloads its model (~100 MB) once on first use, then works
offline.

## How to use

| Step | What happens |
|---|---|
| **1 Select** | Choose a *Source* (messy) and *Destination* (clean) folder. You can type, Browse, or paste a path. Validation runs as you type. |
| **2 Scan** | Read-only. Walks the source (subfolders optional), sorts files by type and analyses photos in the background. Press **Esc** to cancel. |
| **3 Review** | A tree grouped **Category → source folder → files**. Each row shows its destination and, for photos, the score and *why*. |
| **4 Apply** | Confirm the totals, then copy or move. A progress bar shows files, bytes and ETA; **Cancel** stops after the current chunk. |
| **5 Done** | A summary of what was done and any skipped files, with **Open destination** and **Undo**. The **↶ Undo** button in the header (Ctrl+Z) rolls back the latest run at any time. |

**Keyboard:**
- Tab and Shift+Tab reach every control. Space or Enter activates the focused
  control; arrow keys change sliders and the Copy/Move switch.
- F5 scan · Ctrl+Enter apply · Esc cancel · Ctrl+Z undo · Ctrl+H history ·
  Ctrl+, settings · Ctrl+F search · Ctrl+E export.

### Reviewing and excluding

- Click a checkbox to include or exclude a file, folder or whole category. Parent
  checkboxes are tri-state.
- **Space** toggles the selected rows, **Delete** excludes them, **Ctrl+F** searches
  (type `.pdf` to filter by type).
- Right-click a row to:
  - move photos to **Notes** or **General**, or reset them to automatic;
  - exclude every file with that extension, or that whole source folder;
  - save that exclusion permanently to the **ignore list**.
- **Exclude types…** includes or excludes whole extensions at once.
- **Low confidence only** shows the photos worth checking first (amber rows), plus
  anything in *Needs Review*.
- **Export plan…** saves the full plan to CSV before you apply it.

### Default categories

| Category | Folder | Extensions |
|---|---|---|
| Videos | `Videos/` | mp4 mov avi mkv wmv flv webm m4v mpg mpeg 3gp mts m2ts ts vob |
| Documents | `Documents/` | pdf doc(x) xls(x) ppt(x) txt rtf odt ods odp csv md epub |
| Photos: Notes | `Photos/Notes_and_Documents/` | jpg jpeg png webp bmp tif(f) heic heif gif avif *(by content)* |
| Photos: General | `Photos/General/` | same, plus camera RAW (cr2 cr3 nef arw dng orf rw2 raf…) |
| Needs Review | `Photos/Needs_Review/` | unreadable or corrupt images. **Unchecked by default** |
| Others | `Others/` | everything else. **Unchecked unless "Organise other files" is on** |
| Audio, Archives, Installers | `Audio/` `Archives/` `Installers/` | optional, enable in Settings |

To add a category, append a `CategoryDef` in [core/config.py](core/config.py) (about 5 lines).

### Settings

- **Organise other files**: also move unknown types into `Others/`.
- **Optional categories**: Audio, Archives, Installers.
- **Preserve source subfolder structure**, e.g. `Documents/2024/Taxes/a.pdf`.
- **Skip duplicates**: compares size, then a quick 64 KB head/tail hash, then a full
  BLAKE2b hash. Identical files are left untouched.
- **Skip hidden and system files**.
- **Notes threshold slider**: applies instantly to the current preview.
- **OCR engine** and **Tesseract path**.
- **History length**: keep the last N runs.
- **Ignore list**: extensions, folder names or full paths, and filename patterns.
- **Clear analysis cache** and **Reset to defaults**.

## Safety guarantees

- **Read-only until Apply.** Choosing folders and scanning never write to them.
  Even the write-access check waits until you click Apply.
- **Never overwrites.** Same-drive moves use `os.rename`, which refuses to
  overwrite on Windows. Copies are written to an exclusive `*.sfo-partial` temp
  file, verified, then renamed into place. If a name was taken in the meantime, the
  next free suffix is chosen at write time. Name comparison ignores case.
- **Re-checks before each file.** Files that changed or vanished after the scan
  are skipped and reported.
- **Cross-drive Move** copies, flushes the copy to disk, verifies the size, then
  deletes the original. If the original can't be deleted (locked or read-only), it
  is kept and the file is recorded as a *copy*, so undo stays correct.
- **Crash-safe history.** Every file operation is journaled before and after it
  runs. A crash leaves an *interrupted* run that can still be undone.
- **Undo:**
  - Move runs put files back, recreating folders if needed. If the original path is
    now occupied, the file is restored with a suffix.
  - Copy runs delete only the copies this app created, checked by size, timestamp
    and NTFS file ID. A copy that was modified, replaced by another file, or whose
    original no longer exists is listed with the reason and kept unless you choose
    *Delete anyway*.
  - After a crash, a file whose operation wasn't confirmed is only touched with
    clear evidence: a moved file is moved back, and a copy is deleted only if it is
    byte-identical to its original.
  - Empty folders the run created are removed.
- **Never follows links.** Symlinks and junctions are skipped, as are OneDrive
  "online-only" placeholders, so no surprise downloads.
- **Long paths.** Paths longer than 260 characters work via the `\\?\` prefix.
- **Protected destinations.** A hidden `.sfo-destination` marker stops a destination
  from later being used as a source.
- **Single instance.** Only one copy of the app can run at a time.

## Where your data lives

`%APPDATA%\SmartFileOrganizer\`:

| File | Purpose |
|---|---|
| `settings.json` | Last folders, options, ignore list |
| `history\index.json` + `history\*.jsonl` | Run index and per-run journals (for undo) |
| `analysis_cache.sqlite3` | Cached photo scores, so re-scans are instant |
| `app.log` | Rotating log (2 MB × 4) |

> **Microsoft Store Python:** when you run from source with the Store build of
> Python, Windows silently redirects `%APPDATA%` into the package's private folder
> (`%LOCALAPPDATA%\Packages\PythonSoftwareFoundation…\LocalCache\Roaming`). The
> packaged `.exe` uses the real `%APPDATA%`, so their histories differ. Use the
> python.org installer if that matters. Set `SFO_APP_DIR` to override the location.

## Build a Windows executable

```bat
build.bat
```

This creates a virtual environment, installs pinned dependencies plus PyInstaller,
regenerates the icon, runs the tests and builds `dist\SmartFileOrganizer\SmartFileOrganizer.exe`.
To build manually:

```bat
python -m venv venv
venv\Scripts\activate
pip install -r requirements-build.txt
pyinstaller app.spec --noconfirm --clean
```

[app.spec](app.spec) handles the known pitfalls:

- **CustomTkinter** themes and assets are bundled (`collect_data_files`).
- **OpenCV Haar cascade** XML is copied to `cv2/data`.
- **Tesseract** is an external program. To ship it inside the app, copy the
  contents of `C:\Program Files\Tesseract-OCR` (exe, DLLs, `tessdata\`) into a
  `tesseract\` folder next to `app.spec` before building. It's bundled
  automatically and found via `sys._MEIPASS`. Otherwise users install it
  themselves or set the path in Settings.
- **EasyOCR / PyTorch** are excluded. They add 1 GB or more, so keep them as an
  optional add-on.
- **`--onedir`** is used rather than `--onefile`: faster start-up and far fewer
  antivirus false positives. UPX is off for the same reason.

**Installer (optional):** after `build.bat`, open [installer.iss](installer.iss) in
[Inno Setup 6](https://jrsoftware.org/isinfo.php) and click Compile. The result is
`Output\SmartFileOrganizer-Setup.exe`.

## Development

```bat
pip install -r requirements.txt
python -m pytest -q
```

The test suite (86 tests) covers:

- the scanner: skip rules, hidden files, junctions, ignore list, validation;
- the classifier, using generated notebook, document, whiteboard, screenshot,
  beach, portrait, forest and corrupt images;
- the planner: case-insensitive collisions, compound extensions, duplicates;
- the executor: never overwrite, cancel mid-file, locked files, paths longer than
  260 characters;
- undo round trips for copy, move, modified copies and crashed runs;
- the review session;
- data-safety edge cases (`tests/test_safety.py`):
  - undo never deletes a file the app didn't create, nor the last copy of one;
  - crash recovery, including a lost "done" record and a power cut mid-move;
  - undo refusing to run while the destination drive is disconnected;
  - false duplicates;
  - unusual file names, including 250-character names and paths over 260
    characters in folder validation;
  - corrupt settings;
  - a real cross-drive undo, which runs only when the project and the temp folder
    are on different drives;
- the built-in self-test.

**Built-in diagnostics.** Run `SmartFileOrganizer.exe --self-test` (or
`python main.py --self-test`). It checks OpenCV, Pillow, HEIC support, the face
detector and Tesseract, and classifies two generated images. It exits with 0 or 1
and writes `self-test.txt` next to `app.log`. Use it to confirm that a packaged
build works on a new machine.

Design notes and the scoring formula are in [docs/DESIGN.md](docs/DESIGN.md). The
manual test checklist is in [docs/TEST_CHECKLIST.md](docs/TEST_CHECKLIST.md).

### Project layout

```
main.py                 entry point (logging, single instance, crash handler)
core/                   headless logic, no GUI imports, fully unit-tested
  config.py             categories, extensions, weights, thresholds
  settings.py           settings.json + ignore list
  scanner.py            read-only walk + validation
  image_analyzer.py     Notes vs General scoring (Pillow + OpenCV + optional OCR)
  classifier.py         extension routing + parallel photo analysis
  planner.py            destinations, collisions, duplicates
  session.py            review state: checks, filters, overrides, summary, CSV
  fileops.py            copy/move primitives that can never overwrite
  executor.py           applies the plan, progress, cancel, journaling
  history.py            run journal + undo
  cache.py              SQLite analysis cache
  utils.py              long paths, hashing, formatting, logging
  selftest.py           --self-test diagnostics
ui/                     CustomTkinter front end
  app_window.py         main window, worker threads, queue polling
  theme.py              colours, fonts, ttk styling, generated icons
  widgets/              folder picker, preview tree, preview pane, filter bar,
                        progress, stepper, toast, tooltip, dialogs, settings, history
tests/                  pytest suite + synthetic sample image generator
tools/make_icon.py      regenerates assets/icon.ico
app.spec, build.bat, installer.iss   packaging
```

## Troubleshooting

| Problem | Fix |
|---|---|
| "Tesseract OCR was not found" | Install it (see above) or set the path in Settings → Photos & OCR → Test. |
| HEIC photos land in *Needs Review* | `pip install pillow-heif` (included in requirements.txt). |
| A photo is in the wrong folder | Right-click → *Move to Notes / General*, or adjust the threshold in Settings. |
| "Permission denied / file in use" in the results | Close the program using the file and run again; the file was skipped safely. |
| Two windows won't open | Only one instance can run at a time, by design. |
| Photos are not being sorted / exe misbehaves on a new PC | Run `SmartFileOrganizer.exe --self-test` and check `self-test.txt`. |
| Something else | See `%APPDATA%\SmartFileOrganizer\app.log`. |
