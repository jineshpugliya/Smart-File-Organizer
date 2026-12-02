# Smart File Organizer: Master Build Prompt (v3)

> **v3 changes:** fixes from the design review are folded into the sections below and summarised in **Section 11 (Engineering Decisions)**. Section 11 wins wherever wording elsewhere is ambiguous.

Copy everything below the line into your AI coding assistant. The "Tuning Knobs" section at the end is where you adjust behavior later without rewriting the prompt.

---

## 1. Role

You are a senior Python desktop-application engineer who specializes in Windows GUI apps, file-system safety and offline computer vision. Write production-quality, modular, type-hinted and documented code. Prefer simple, readable solutions over clever ones.

## 2. Project Summary

Build **Smart File Organizer**, a Windows 10/11 desktop app. The user picks a messy source folder and a clean destination folder. The app scans the source, categorizes every file, shows a **reviewable preview**, and only then copies or moves the approved files. Photos are split by content into *Notes & Documents* and *General* using fully offline analysis. Every run is logged so it can be **undone in one click**.

**Hard rules**
- 100% offline. No cloud APIs, no telemetry, no paid services.
- **Nothing in the source or destination folders changes until the user clicks "Apply".** Scan and preview are read-only for user folders (the app's own cache, settings and log files in `%APPDATA%` are the only writes).
- Never overwrite user data. Name collisions get a numeric suffix. The only deletions ever performed are: (a) the original file in Move mode, *after* a verified copy, and (b) copies this app created, during Undo.
- The UI must never freeze. All heavy work runs in background threads.

## 3. Tech Stack

| Concern | Choice | Notes |
|---|---|---|
| Language | Python 3.10+ | Type hints everywhere |
| GUI | **CustomTkinter** | Light/dark theme, modern look. (PyQt6 is an acceptable alternative, but pick one and stay consistent.) |
| Image I/O | Pillow (+ optional `pillow-heif`) | Thumbnails, EXIF, HEIC; decode via Pillow before passing NumPy arrays to OpenCV (handles Windows Unicode/`\\?\` paths) |
| Vision | OpenCV (`opencv-python-headless`) + NumPy | Heuristics (accepts NumPy arrays from Pillow, never `cv2.imread` on raw paths) |
| OCR | **Tesseract as default** (called directly via `subprocess` with TSV output — no `pytesseract` dependency needed), EasyOCR as optional | See 5.3; run Tesseract with `CREATE_NO_WINDOW`, `OMP_THREAD_LIMIT=1` and a timeout |
| Concurrency | `threading` + `queue.Queue` | UI updates only via `after()` polling |
| Packaging | PyInstaller | Instructions in section 9 |

## 4. Architecture

Separate the UI from the logic. The core must run headless, so it can be unit-tested without a window.

```
smart_file_organizer/
├── main.py                     # entry point, launches the App
├── requirements.txt
├── README.md
├── app.spec                    # PyInstaller spec
├── assets/
│   └── icon.ico                # provide or generate a fallback icon so PyInstaller builds cleanly
├── core/
│   ├── config.py               # extension maps, thresholds, defaults (single source of truth)
│   ├── settings.py             # settings.json and reusable ignore list (%APPDATA%/SmartFileOrganizer/)
│   ├── cache.py                # SQLite/JSON cache for image analysis scores and quick hashes
│   ├── models.py               # dataclasses: FileItem, Category, PlanEntry, RunRecord
│   ├── scanner.py              # folder walk, recursive toggle, skip rules, cloud placeholder check
│   ├── classifier.py           # extension routing, calls image_analyzer for photos
│   ├── image_analyzer.py       # note/document vs general photo scoring
│   ├── planner.py              # builds the move/copy plan, resolves name collisions & duplicates
│   ├── executor.py             # copy/move with progress callbacks and cancellation
│   ├── history.py              # run index + per-run JSONL journal, undo logic
│   ├── session.py              # headless review state: plan entries, check states, filters, summary
│   ├── selftest.py             # --self-test diagnostics for packaged builds
│   └── utils.py                # safe paths (\\?\), hashing, logging setup
├── ui/
│   ├── app_window.py           # main window and layout (thin: delegates to core.session)
│   ├── widgets/
│   │   ├── folder_picker.py
│   │   ├── preview_tree.py     # themed ttk.Treeview with tri-state checkboxes & lazy child loading
│   │   ├── thumbnail_pane.py
│   │   ├── filter_bar.py
│   │   ├── progress_panel.py   # footer progress bar, ETA, cancel
│   │   ├── stepper.py, toast.py, tooltip.py, keyboard.py
│   │   ├── settings_dialog.py
│   │   ├── history_dialog.py
│   │   └── dialogs.py          # confirmation, result summary, modified-file undo prompt, extension picker
│   └── theme.py                # colors, fonts, spacing constants, ttk styling, checkbox icons
├── tools/make_icon.py          # regenerates assets/icon.ico
├── installer.iss               # optional Inno Setup script
└── tests/
    ├── conftest.py             # generates synthetic sample images (deterministic, license-free)
    ├── test_scanner.py
    ├── test_classifier.py
    ├── test_planner.py
    ├── test_executor.py
    └── test_undo.py
```

**Data flow:** `Scan → Classify → Plan (preview) → User review → Execute → Log → (Undo)`

## 5. Functional Requirements

### 5.1 Source and destination
- Two folder pickers with a path text field and a "Browse" button. (Explorer drag-and-drop via `windnd`/`tkinterdnd2` is optional; omit in v1 if keeping PyInstaller packaging minimal.)
- Toggle: **"Include subfolders"** (default ON).
- Validation: `source != destination`, destination must not be inside source (prevents infinite loops), warn/block if source is inside a managed destination folder, and both must exist and be writable. Show a clear inline error.
- Skip by default: hidden and system files, `$RECYCLE.BIN`, `System Volume Information`, the destination folder itself, OneDrive cloud-only placeholder files (`FILE_ATTRIBUTE_OFFLINE` / `FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS`, to avoid triggering surprise cloud downloads), and temporary files (`~$*`, `*.tmp`, `Thumbs.db`, `desktop.ini`).
- Remember the last-used folders and settings in `settings.json` (stored in `%APPDATA%/SmartFileOrganizer/`).

### 5.2 Categorization (all extension maps live in `config.py` and are editable)

By default, files are **flattened** into their category destination folder (name collisions get `_1`, `_2`, …). Optionally provide a Settings toggle **"Preserve source subfolder structure"** (default OFF).

| Category | Destination folder | Extensions (case-insensitive) |
|---|---|---|
| Videos | `Videos/` | mp4, mov, avi, mkv, wmv, flv, webm, m4v, mpg, mpeg, 3gp |
| Documents | `Documents/` | pdf, doc, docx, xls, xlsx, ppt, pptx, txt, rtf, odt, ods, csv, md |
| Photos: Notes | `Photos/Notes_and_Documents/` | jpg, jpeg, png, webp, bmp, tiff, heic *(classified by content)* |
| Photos: General | `Photos/General/` | same image extensions *(classified by content)* |
| Needs Review | `Photos/Needs_Review/` | corrupt/unreadable images (or `.heic` when `pillow-heif` is unavailable). **Unchecked by default** so they stay untouched unless opted in |
| Other | `Others/` | everything else. **Optional**, with a toggle "Organize other files" (default OFF, so unknown files stay untouched) |

Optional extras behind toggles (default OFF): Audio, Archives, Installers. Design `config.py` so adding a category takes about 5 lines.

### 5.3 Photo content classification (the "AI" part)

Use a **layered scoring pipeline**, cheapest check first, and stop early when the answer is confident. Each image produces a `notes_score` from 0 to 1, a `label`, and a short `reason` string that is shown in the preview. The reason makes the result easy to verify.

**Stage 0: Quick metadata hints (very cheap)**
- Filename keywords add a small boost: `scan`, `screenshot`, `note`, `doc`, `whiteboard`, `receipt`, `invoice`, `page`, `IMG_` (neutral).
- EXIF: a camera make/model with GPS and a lens focal length leans toward **General**. No EXIF, or an app-generated PNG, leans toward Notes/Screenshots.

**Stage 1: OpenCV heuristics (fast, on a downscaled copy, long edge ≤ 800 px)**
- *Color profile:* low saturation, with a bright, dominant paper or whiteboard background (white, cream, yellow-lined) → higher score.
- *Edge and line structure:* the Hough line transform finds many horizontal ruled lines; text-like horizontal edge density → higher score.
- *Adaptive-threshold ink ratio:* a small proportion of dark pixels spread in text-like blobs → higher score.
- *Skin and natural-texture check:* a large skin-tone region or face detection (Haar cascade, bundled with OpenCV) → strongly pushes toward **General**. Smooth sky or greenery gradients also push toward General.

**Stage 2: OCR text density (only for images still in the uncertain band, 0.35 to 0.65)**
- Run OCR on the downscaled grayscale image. Compute: `word_count`, `average confidence`, and `text area ratio` (the fraction of the image covered by text boxes).
- Printed text detects well. **Handwriting is weak in Tesseract**, so offer the **EasyOCR** option (toggle in Settings: "Better handwriting detection (slower, larger download)" — note that EasyOCR requires either a one-time model download when enabled or pre-bundled local weights to remain 100% offline).
- Strong text evidence (for example ≥ 15 words and a text area ratio above about 8%) pushes toward **Notes**.
- Fail gracefully: if Tesseract is not installed, skip Stage 2, show a one-time notice with install help, and continue with heuristics only. When calling Tesseract on Windows, pass `CREATE_NO_WINDOW` and set `OMP_THREAD_LIMIT=1` so worker threads do not flash console windows or oversubscribe CPU cores.

**Final decision**
- Weighted blend of the stages → `notes_score`. Default threshold `0.55` → *Notes_and_Documents*, otherwise *General*. Changing the threshold in Settings re-evaluates cached `notes_score` values immediately without re-scanning.
- Images with `0.45 ≤ score ≤ 0.65` are flagged **"Low confidence"** (amber badge) so the user knows what to check first.
- Allow the user to **right-click → "Move to Notes / General"** to override a single item, or multi-select to override many.
- Cache results by (path, size, mtime) in SQLite or JSON (`core/cache.py`) so re-scans are instant.
- Process images in a `ThreadPoolExecutor`. Cap workers at `min(4, cpu_count)`. Always decode via Pillow first (with optional `pillow-heif`), fix EXIF orientation, and pass a downscaled NumPy array to OpenCV so Windows Unicode/`\\?\` paths and memory stay safe.
- Corrupt or unreadable images → category `Needs Review` (unchecked by default), never a crash.

### 5.4 Preview, review and exclude (before any disk change)

**Main review screen layout**

```
┌───────────────────────────────────────────────────────────────────────┐
│ Header: app name · [Theme toggle] · [Settings] · [History]            │
├───────────────────────────────────────────────────────────────────────┤
│ Source  [ C:\Messy ........................ ] [Browse]  ☑ Subfolders  │
│ Dest    [ D:\Clean ........................ ] [Browse]               │
│ Mode: (•) Copy  ( ) Move          [ Scan ]                            │
├──────────────────────────────────────────┬────────────────────────────┤
│ Filter bar: search · category chips ·    │  PREVIEW PANE              │
│ show "Low confidence only"               │  ┌──────────────────────┐  │
│ ┌──────────────────────────────────────┐ │  │   thumbnail          │  │
│ │ ☑ Videos (42)                        │ │  └──────────────────────┘  │
│ │    ☑ holiday.mp4   → Videos/         │ │  Name, size, date          │
│ │ ☑ Documents (118)                    │ │  Category + reason         │
│ │ ☑ Photos / Notes_and_Documents (57)  │ │  Notes score bar           │
│ │    ☑ page_scan.jpg  ⚠ low conf.      │ │  [Move to Notes][General]  │
│ │ ☑ Photos / General (230)             │ │  [Open file location]      │
│ └──────────────────────────────────────┘ │                            │
├──────────────────────────────────────────┴────────────────────────────┤
│ Summary: 447 files · 3.2 GB · 12 excluded · 5 name conflicts          │
│ [ ████████░░░░ 62% · 277/447 · ETA 00:41 ]  [Cancel]   [ Apply ▶ ]    │
└───────────────────────────────────────────────────────────────────────┘
```

**Behavior**
- A tree grouped by category → source subfolder → files (each file row shows its destination), built with a custom-themed `ttk.Treeview` using custom checkbox icons (unchecked / checked / partial tri-state).
- Columns: Name, Original folder, Size, Date, Destination, Confidence/Reason.
- **Exclusion tools:**
  - Uncheck any single file, a whole category, or a whole source subfolder.
  - **"Exclude extension…"** (for example, uncheck every `.txt`) via right-click or a filter chip.
  - **"Exclude this folder"** via right-click.
  - Exclusions can be saved as a reusable ignore list.
- **Thumbnail pane:** click an image row to see a large preview (Pillow, with EXIF orientation fixed, lazy loaded and cached). Videos show a placeholder icon or the first frame via OpenCV. Show the classification reason and score.
- Live summary footer: count and size of the selected files, excluded count, and conflict count.
- **Virtualize or lazy-load** the list (insert only top-level category/folder nodes initially and populate child file rows lazily on expand, in small `after()` batches if a node is huge) so 50,000 files do not freeze the UI.
- "Apply" is disabled until a scan has run and at least one file is checked. Clicking it opens a **confirmation dialog** with the totals and the Copy/Move mode (a warning for Move). After Apply finishes (especially in Move mode), clear or invalidate the applied items so Apply cannot be clicked again on stale source paths without re-scanning.

### 5.5 Safe execution and undo

**Execution**
- **Copy** (default, safest) or **Move**. For Move use `os.rename` (it raises `FileExistsError` on Windows instead of overwriting). **Never use `os.replace` or `shutil.move`/`shutil.copy2` onto a final path — both can silently overwrite.** If `os.rename` fails with "not same device", copy, verify the size, then delete the original. If deleting the original fails, the entry is recorded as a `copy` so undo stays correct.
- Copies are written in chunks to `<target>.sfo-partial` opened with exclusive create (`'xb'`), timestamps copied with `shutil.copystat`, then renamed into place with `os.rename`. Cancel is checked between chunks; partial files are removed.
- Every source file is re-checked (exists, same size and mtime as at scan time) right before it is processed; changed or vanished files are skipped and reported.
- **Collision handling & duplicates:** if the destination name exists, append `_1`, `_2`, … Never overwrite. When **"Skip duplicates"** is enabled, compare against existing files in the target destination folder and earlier files in the same batch using **size + quick partial head/tail hash (64 KB) → full `blake2b`/`sha256` hash** only on size+partial matches (keeps large video scans fast). Skipped duplicates are marked in the preview/summary and left untouched.
- Real progress bar, with files done / total, bytes, current file name and ETA. A **Cancel** button stops cleanly after the current file and keeps a valid history (`"status": "cancelled"`) for what was already done.
- Per-file errors (permission denied, file in use, path too long) are collected, shown in a summary dialog at the end and never stop the whole run. Support long paths with the `\\?\` prefix.
- Check free disk space before starting (Copy mode, or cross-drive Move) and warn if it is insufficient.

**History and undo**
- Each run is recorded in `%APPDATA%/SmartFileOrganizer/history/`: a small `index.json` of run metadata (written atomically: temp file, then replace) plus one append-only `<run>.jsonl` journal per run. A `begin` line is appended before every file operation and a `done` line after it, so a crash can never lose track of moved files. The logical shape of a run is still the schema below.
- `run_id` is a timestamp plus a short random suffix (two runs in the same second never collide).
- Schema (`status` is `"in_progress"`, `"completed"`, `"cancelled"`, `"interrupted"` (found `in_progress` at next start-up), or `"undone"`; `created_dirs` records new folders created during the run; entries also record `mtime_ns` of the new file):

```json
{
  "runs": [
    {
      "run_id": "2026-12-02T22:47:10",
      "mode": "copy",
      "source_root": "C:\\Messy",
      "dest_root": "D:\\Clean",
      "status": "completed",
      "created_dirs": [
        "D:\\Clean\\Photos",
        "D:\\Clean\\Photos\\Notes_and_Documents"
      ],
      "entries": [
        {
          "original_path": "C:\\Messy\\a\\scan1.jpg",
          "new_path": "D:\\Clean\\Photos\\Notes_and_Documents\\scan1.jpg",
          "action": "copy",
          "size": 245123,
          "category": "Photos/Notes_and_Documents",
          "done": true
        }
      ]
    }
  ]
}
```

- **"Undo Last Run"** button (also in a History dialog that lists past runs; finds the latest run whose `status` is `"completed"` or `"cancelled"` and marks it `"undone"` once finished):
  - Move runs → move each `done: true` file back to `original_path`. If that path is now occupied, restore with a suffix and report it.
  - Move runs recreate missing original parent folders. Source folders emptied by a Move are **not** deleted.
  - Copy runs → delete only the copies created by that run (`done: true`), only if they still match the recorded size **and mtime**. If any copied files differ (modified afterwards), prompt the user to **Skip modified files (recommended)** or **Delete anyway** before deleting them.
  - Remove only empty folders listed in `created_dirs` (processed deepest-first).
  - Show a result summary (restored / skipped / failed).
- Keep the last N runs (default 20). The history dialog offers undo for the latest run only, to keep it safe and predictable.

## 6. UI/UX Design Guidelines

- **Look:** CustomTkinter, system-following light/dark theme with a manual toggle. One accent color (suggested: `#3B82F6` blue). Rounded corners, 8 px spacing grid, Segoe UI font.
- **Category colors** (used in chips and tree icons): Videos purple, Documents blue, Notes teal, General orange, Needs Review gray, Low confidence amber.
- **Flow as a stepper:** `1 Select → 2 Scan → 3 Review → 4 Apply → 5 Done`. The current step is highlighted.
- **Empty states:** friendly hints ("Pick a source folder to begin").
- **Feedback:** inline validation messages, non-blocking toasts, a spinner while scanning, and a final success screen with "Open destination folder" and "Undo" buttons.
- **Accessibility:** full keyboard navigation (Tab, Space to toggle checks, Delete to exclude), tooltips, and high-DPI awareness on Windows (`ctypes.windll.shcore.SetProcessDpiAwareness(1)`).
- **Settings dialog:** confidence threshold slider, OCR engine, Tesseract path (with Browse and Test), "Organize other files", optional categories (Audio/Archives/Installers), "Preserve source subfolder structure", skip hidden/system files, skip-duplicates, history length, ignore-list management, and reset to defaults.
- CustomTkinter already sets per-monitor DPI awareness; do not call `SetProcessDpiAwareness` a second time. Scale `ttk.Treeview` row height and fonts with CustomTkinter's widget scaling.

## 7. Non-Functional Requirements

- **Responsive:** scanning and classification run in worker threads. Communicate through a queue, and update the UI only on the main thread.
- **Performance target:** 10,000 files scanned in a reasonable time. The UI stays interactive throughout.
- **Reliability:** every file operation sits in try/except with specific exceptions. Use Python `logging` with a rotating log file (`app.log`).
- **Security/privacy:** no network calls. Never follow symlinks **or junctions** (on Python 3.10/3.11 `DirEntry.is_symlink()` is `False` for junctions, so check `st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT`). Symlinked files themselves are skipped.
- **Single instance:** a named mutex prevents two app instances writing history at the same time.
- **Testability:** `core/` has no GUI imports. Include `pytest` tests for the classifier (using sample images), planner collision logic, and the undo round trip using temp directories.

## 8. Deliverables (in this order)

1. A short **design summary**: architecture decisions and the scoring formula with default weights.
2. The **full project tree** (as in section 4).
3. **Complete code for every file**, one file per code block with its path as a heading. No placeholders, no "TODO: implement" stubs, no omitted sections.
4. `requirements.txt` with **exact pinned versions (`==`)** of a tested set. Note: NumPy 2.x requires `opencv-python-headless>=4.10`. `pillow-heif` (HEIC) is optional; EasyOCR is optional and kept out of the default requirements.
5. `README.md` with setup and usage, including **how to install Tesseract on Windows** (the UB-Mannheim installer, plus adding it to PATH or pointing the app at `tesseract.exe` in Settings).
6. **Packaging instructions** (section 9).
7. A **manual test checklist** that covers: copy mode, move mode, undo for both, name collisions, cancel mid-run, a locked file, an unreadable image, a destination inside the source, a 10k-file folder.

## 9. Packaging Requirements (PyInstaller)

Provide exact commands and an `app.spec`:

```bat
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt pyinstaller
pyinstaller --noconsole --onedir --name SmartFileOrganizer --icon assets\icon.ico ^
  --collect-all customtkinter main.py
```

Explain and handle these known pitfalls:
- CustomTkinter needs its theme and asset files bundled (`--collect-all customtkinter` or `datas` in the spec).
- OpenCV's Haar cascade XML files must be included (`cv2.data.haarcascades`).
- **Tesseract is an external program.** Either bundle `tesseract.exe` plus `tessdata` inside the app folder and resolve it with a `resource_path()` helper that handles `sys._MEIPASS`, or let the user set the path in Settings.
- EasyOCR plus PyTorch makes the build very large (1 GB or more). Recommend `--onedir` and keeping EasyOCR as an optional add-on, not part of the default build.
- Recommend `--onedir` over `--onefile` for faster startup and fewer antivirus false positives.
- Optional: an Inno Setup script for a proper installer.

## 10. Acceptance Criteria (the build is "done" when…)

- [ ] Scan on a mixed folder fills the preview in a background thread without freezing the window.
- [ ] Every file appears in the preview with a destination. Nothing on disk changes before "Apply".
- [ ] Unchecking a file, an extension or a folder reliably excludes it.
- [ ] Clicking an image row shows its thumbnail, category, score and reason.
- [ ] A photo of a notebook page lands in `Photos/Notes_and_Documents`. A beach or portrait photo lands in `Photos/General`.
- [ ] Copy and Move both work, with a live progress bar and a working Cancel.
- [ ] No file is ever overwritten. Collisions get a suffix.
- [ ] "Undo Last Run" restores the exact previous state for both Copy and Move runs.
- [ ] The app starts and works after PyInstaller packaging on a clean Windows machine, including **without Tesseract installed** (heuristics only, one-time notice).
- [ ] Undo works for cancelled and interrupted (crashed) runs, not only completed ones.
- [ ] "Needs Review" and "Others" are unchecked by default.
- [ ] "Skip duplicates" leaves identical files untouched and reports them.
- [ ] Case-only name clashes (`Photo.JPG` vs `photo.jpg`) are treated as collisions.
- [ ] Paths longer than 260 characters are copied, moved and undone correctly.
- [ ] Scan/analysis can be cancelled.

## 11. Engineering Decisions (v3 review fixes)

**File safety**
1. No API that can overwrite is used on a final path (`os.replace`, `shutil.move`, `shutil.copy2`). Same-volume move = `os.rename`; copy = chunked write to an exclusive `.sfo-partial` temp, then `os.rename`. If the final name was taken in the meantime, the next free suffix is chosen at write time.
2. Name comparison is case-insensitive (`os.path.normcase`). Suffix goes before the full compound extension: `archive.tar.gz` → `archive_1.tar.gz`, `photo.jpg` → `photo_1.jpg`.
3. Source files are re-validated (size + mtime) immediately before each operation.
4. Cross-volume Move whose original cannot be deleted is downgraded to a recorded `copy` and reported.
5. History is journaled per file (`begin`/`done` lines) and is undoable after cancel or crash.
6. "Source inside a managed destination" means the source is inside a folder that contains the `.sfo-destination` marker file the app writes to every destination root; this is blocked.

**Classifier**
7. The EXIF "camera" signal has a very small weight (phone photos of notebook pages carry full camera EXIF). No EXIF on a PNG/screenshot is a moderate Notes signal.
8. Skin-tone evidence is ignored on low-saturation paper-like pixels and is damped when strong text evidence exists (cream/yellow paper sits in the skin HSV range). Face detection is the strong "General" signal.
9. Bands are relative to the threshold `t`: OCR runs when `|score − t| ≤ 0.20`; "low confidence" is `|score − t| ≤ 0.10`. Moving the threshold re-labels instantly; images that never got OCR keep their heuristic score.
10. Filename keywords match whole tokens (`doc` matches `doc_12.jpg` but not `doctor.jpg`).
11. Scoring: each signal yields evidence `e ∈ [−1, 1]`; `S = Σ wᵢ·eᵢ`; `notes_score = 1 / (1 + e^(−4·S))`. Weights live in `config.py`. `ANALYZER_VERSION` is part of the cache key so retuning invalidates old scores.
12. Extra formats: `gif`, `avif` (analysed); RAW `cr2, cr3, nef, arw, dng, orf, rw2, raf` → Photos/General without analysis; videos add `mts, m2ts, ts, vob`.
13. Scan and analysis are cancellable. OpenCV is limited to one thread per worker (`cv2.setNumThreads(1)`); EasyOCR uses one shared reader behind a lock.

**UI / architecture**
14. Check state lives in a headless `core/session.py` model, never in the tree widget, so lazy loading, filters, tri-state and "exclude folder" all operate on data.
15. Tree grouping is **Category → source subfolder → files**, which makes "exclude a whole source subfolder" a single click.
16. Every exclusion/override re-runs collision resolution (fast, cached directory listings and hashes).
17. Extras: export the plan to CSV before Apply; synthetic test images generated by `tests/conftest.py`.

**Verification-pass fixes (v4)**
19. Undo only acts on a file it can prove it created:
    - Copies are checked by size, mtime and NTFS file ID.
    - A copy is also held back when its original is gone.
    - After a crash, unconfirmed operations are recovered only for `interrupted` runs.
    - A copy is removed only if it is byte-identical to its original.
    - Failed operations are journaled as `fail`, so they are never treated as pending.
20. Cross-volume moves fsync the journal `begin` line and the copied data before the original is deleted. A failed cross-volume undo removes the copy it just restored, so retries don't create duplicates.
21. Duplicate detection is size-first: files are hashed only on a size match. Files ≤ 128 KB are hashed completely, so the quick hash is exact for them.
22. Validation while typing and Scan never write to the user's folders; the write-access probe runs only at Apply. Changing "Include subfolders" invalidates the preview.
23. Saving Settings re-applies "Organise other files" and the threshold only when they changed, and never re-includes files excluded by extension or folder.
24. `settings.json` is type-checked field by field; JSON and journal files are ASCII-escaped; paths keep trailing dots and spaces (`normpath`, not `abspath`).
25. Keyboard access:
    - `ui/widgets/keyboard.py` puts every CustomTkinter control in the Tab order, with a focus ring and Space/Enter or arrow-key activation.
    - The header has an Undo button (Ctrl+Z); Ctrl+H opens History and Ctrl+, opens Settings.
26. `--self-test` checks that a packaged build can load its libraries and classify two generated images.

**Environment note**
18. The Microsoft Store build of Python redirects `%APPDATA%` writes into its private package folder, so settings/history created while running from source live in a different place than the packaged `.exe` uses. Use the python.org installer for development if this matters.

---

## Tuning Knobs (edit these to change the result without rewriting the prompt)

| What you want | Change this |
|---|---|
| Different GUI toolkit | Section 3, GUI row (CustomTkinter ↔ PyQt6) |
| More or fewer categories | Section 5.2 table and the "Optional extras" line |
| Stricter or looser note detection | Section 5.3, final-decision threshold and the uncertain band |
| Better handwriting accuracy | Section 5.3, enable EasyOCR by default (larger build) |
| Smaller, simpler first version | Ask the AI to build only sections 5.1, 5.2 and 5.5 first, then add 5.3 and 5.4 in a second pass |
| Different look | Section 6 (accent color, theme) |

## Suggested workflow for using this prompt

1. Paste the whole prompt. If the answer is too long and gets cut off, reply "continue from the last file" and keep going.
2. Alternatively, ask for **phase 1** (`core/` plus tests), run the tests, then ask for **phase 2** (`ui/`), then **phase 3** (packaging). Smaller steps are easier to check and debug.
3. Test on a **copy** of a real messy folder first, in Copy mode.