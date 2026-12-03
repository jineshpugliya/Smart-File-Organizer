# Smart File Organizer: design notes

This document explains *why* the code is shaped the way it is. For usage, see the
[README](../README.md). For the original specification, see [plan.md](../plan.md).

## 1. Layers

```
ui/  (CustomTkinter, main thread only)
 │   App ── queue.Queue ◄── worker threads (scan / apply / undo / thumbnails)
 ▼
core/session.py      ReviewSession: checks, filters, overrides, summary, CSV (no Tk)
core/scanner.py      read-only walk          core/classifier.py   routing + photo pool
core/planner.py      destinations, dupes     core/image_analyzer.py  Notes vs General
core/executor.py     apply plan              core/history.py      journal + undo
core/fileops.py      copy/move primitives    core/cache.py, settings.py, utils.py
```

- **`core/` never imports Tk.** Everything that decides *what happens to files* can be
  tested headlessly: 86 pytest tests run in about 18 s.
- **The review state lives in `ReviewSession`, not in widgets.** The tree is a
  view: it renders rows from the session and calls `set_checked`, `override` or
  `set_extension_included` back on it. The summary, CSV export and Apply all read
  the same model, so the UI can't drift from what will actually be applied.

## 2. Threading model

- Scan, classification, apply, undo and thumbnail decoding run on worker threads.
  Workers never touch widgets; they post tuples to a `queue.Queue`.
- `App._poll` drains the queue every 40 ms. Progress messages are coalesced: only
  the latest one per tick is rendered, while non-progress messages are delivered in
  order.
- **Garbage collection is driven manually from the main thread.** Destroyed
  CustomTkinter widgets form reference cycles. If Python's cyclic GC happened to
  run on a worker thread, their finalisers would call into Tcl from the wrong
  thread and crash the interpreter. In testing this caused real access violations.
  `gc.disable()` is set at start-up, and `_poll` runs `gc.collect(1)` every 50
  ticks and a full collection every 750.
- Photo analysis uses a `ThreadPoolExecutor` with `min(4, cpu_count)` workers.
  OpenCV and NumPy release the GIL. The Haar cascade is per-thread because
  `CascadeClassifier` is not thread-safe. Submission is bounded so a 100k-photo
  folder doesn't queue 100k futures. Cancel stops promptly.
- Tesseract is launched with `OMP_THREAD_LIMIT=1` so four parallel OCR processes
  don't each spawn N OpenMP threads.

## 3. File safety

The hard rule: **no user file is ever overwritten or deleted**, except the
original after a verified cross-drive copy (Move mode), and the app's own copies
during undo.

| Concern | Mechanism |
|---|---|
| Overwrite on move | `os.rename`, never `os.replace`/`shutil.move`. On Windows `os.rename` raises `FileExistsError` if the target exists. |
| Overwrite on copy | Data is written to `<target>.sfo-partial` opened with mode `'xb'` (exclusive create), the size is verified, then `copystat` and `os.rename` move it into place, which again refuses to overwrite. On failure the temp file is removed, but only if this call created it. |
| Read-only until Apply | Validation while typing and Scan never write to the chosen folders. The write-access probe (a temp file created and deleted) runs only at Apply. |
| Race between plan and apply | The collision suffix is planned, but if `FileExistsError` occurs at write time the next free `_N` name is chosen then and there. |
| Case-insensitive names | Collisions and duplicate indexes use `os.path.normcase` keys. |
| Compound extensions | `archive.tar.gz` → `archive_1.tar.gz`, not `archive.tar_1.gz`. |
| Source changed after scan | Each file is re-`stat`ed before acting; size/mtime drift or disappearance is skipped and reported. |
| Cross-drive move | The journal's `begin` line is fsynced first. Then: copy, fsync the data, verify the size, delete the source. If the delete fails (file locked or read-only), the entry is recorded as a **copy** and the original is kept, so undo deletes the copy rather than "restoring" over the original. |
| Unusual names | Trailing dots and spaces in names are preserved: paths are normalised with `normpath`, not `abspath`, which would strip them. Journal and JSON files are written ASCII-escaped, so names with unpaired surrogates, which NTFS allows, can always be recorded. |
| Links | Reparse points (symlinks, junctions) are detected via `FILE_ATTRIBUTE_REPARSE_POINT` and never followed, preventing loops and escapes. |
| Cloud placeholders | `RECALL_ON_DATA_ACCESS` / `OFFLINE` attributes are skipped, so no surprise OneDrive downloads. |
| Destination inside source | Rejected at validation. A `.sfo-destination` marker also stops a previous destination being picked as a source later. |
| Long paths | All filesystem calls go through `long_path()` (`\\?\` prefix). Displayed paths use `plain_path()`. |
| Two instances | Named mutex `Local\SmartFileOrganizer_Instance`. |

## 4. History and undo

```
history/
  index.json                      atomic (write temp + os.replace), list of run metas
  2026-12-03T10-15-42_ab12.jsonl  one journal per run
```

The journal is **append-only JSON lines**, one `RunEntry` per operation:

```
{"t":"begin","i":17,"original_path":"…","new_path":"…\\a.jpg","action":"move",
 "size":…,"category":"Photos/General","temp_path":"…\\a.jpg.sfo-partial",…}   before
{"t":"done","i":17,…,"new_path":"…\\a_1.jpg","mtime_ns":…,"file_id":…}       after success
{"t":"fail","i":18}                         the operation failed and placed nothing
{"t":"dir","path":"…"}                      a folder the run created
{"t":"marker","path":"…\\.sfo-destination"} a marker the run created
```

- Every line is flushed. `fsync` runs at most once per second, plus at the end.
  Before a cross-drive move, which deletes the original, the `begin` line is
  fsynced first.
- On start-up, `recover_interrupted()` turns runs still marked `in_progress` into
  `interrupted` and rebuilds their file count from the journal. They remain
  undoable.
- `load_run` tolerates a torn last line. A `begin` with neither `done` nor `fail` is
  *pending*. Only a crash can leave one, so pending entries are considered **only
  for `interrupted` runs**, and only with unambiguous evidence:
  - **Move:** if the original is gone and the file is at its destination, it is
    moved back, even if it was edited since. Moving back never deletes anything.
  - **Copy, or a cross-drive move that stopped before deleting the original:** the
    destination file is removed only if it is byte-identical to the original.
  - **Power cut in a cross-drive move:** if the original is gone and only the
    complete `.sfo-partial` exists (the rename into place was lost), that temp
    file is moved back as the original.
  - Other `.sfo-partial` files are removed only while a complete copy exists
    elsewhere.
  - Anything ambiguous is kept and listed in the undo report, never skipped
    silently.
- If the `done` line can't be written after a file was placed (for example, the
  system drive is full), the run stops and is saved as `interrupted`, so the
  recovery above applies to that file.
- Undo refuses to start while the destination folder or the source drive is
  unavailable (unplugged USB drive, sleeping NAS). Otherwise every file would look
  "missing" and the run would be marked undone for good.
- Undo is **LIFO**: only the latest undoable run can be undone, because later runs
  may depend on files an earlier one placed.
- **Copy undo** deletes a copy only if all of these hold:
  - its size and mtime match the journal. If only the mtime differs and the copy
    is still byte-identical to its original, it counts as unchanged: FAT and exFAT
    drives shift every mtime by an hour after a daylight-saving change;
  - its NTFS file ID still matches, so a different file moved into its place is
    not mistaken for the copy;
  - its original still exists, otherwise the copy may now be the only one.

  Anything else is listed with the reason and kept unless the user chooses
  *Delete anyway*.
- **Move undo across drives:** the original's read-only flag is cleared before it
  is deleted. If the organised file still can't be deleted, the copy just restored
  is removed again, so retries never leave `a_1`, `a_2`… behind. That happens only
  while the organised file is verifiably still there: a delete can fail after it
  actually happened (a lost network reply), and then the restored file is the only
  copy. On a retry, an original that is byte-identical to the organised file means
  an earlier undo already copied it back, so only the organised duplicate is
  removed.
- A run is marked `undone` only if nothing failed. Otherwise it stays undoable so
  the user can retry after closing whatever locked the files. The run's
  `.sfo-destination` marker is removed once none of its files remain and no other
  undoable run uses the same destination.
- Temp names: `name + .sfo-partial`, or `.sfo-<hash>.sfo-partial` when the name is
  too long (244+ characters) to take the suffix within NTFS's 255-character limit.

## 5. Notes vs General scoring

Every image produces a set of **evidence values** `e ∈ [-1, 1]`, where positive
means Notes and negative means General. They're combined linearly and squashed:

```
S     = Σ  w_k · e_k
score = 1 / (1 + exp(-4 · S))          # 0..1, ≥ threshold → Notes
```

The default threshold is **0.55**, adjustable live in Settings. Scores are shown
as `0.86 · reason`.

| Evidence | Weight | Signal |
|---|---|---|
| `filename` | 0.18 | Whole-token keyword: *scan, screenshot, notes, receipt, whiteboard, doc…* → +1; *beach, holiday, selfie, family…* → −1 |
| `exif` | 0.05 | Camera EXIF → −0.5, or −1 with GPS/focal length. Deliberately weak, because phone photos of documents also have camera EXIF. |
| `screenshot` | 0.12 | No camera EXIF and a common screen resolution or screenshot software tag → +1; PNG/WebP/BMP/GIF → +0.5 |
| `paper` | 0.22 | Share of white/cream low-saturation pixels: `(p − 0.30)/0.30`. A dark uniform background (blackboard, dark mode) gives up to +0.6. |
| `saturation` | 0.10 | Hasler–Süsstrunk colourfulness `C`: `(32 − C)/25` |
| `lines` | 0.12 | Horizontal Hough lines spanning ≥35 % of width, only on paper-like images: `(n − 2)/8` |
| `text` | 0.26 | Text-line blobs from adaptive threshold + morphology, **weighted by background uniformity** so foliage and fabric textures don't look like text |
| `skin` | 0.20 | YCrCb skin pixels, excluding paper pixels, damped by text evidence → up to −1 |
| `face` | 0.45 | Haar frontal faces on a 480 px copy → −0.4…−1 by face area, damped by text. Skipped when paper > 0.5 and text > 0.6. |
| `nature` | 0.18 | Smooth sky + greenery share → up to −1 |
| `ocr` | 0.55 | Only when `|score − threshold| ≤ 0.20` and OCR is available: words and text area, halved if mean confidence < 45 |

- **Stage 0** reads only metadata (filename, EXIF, dimensions).
- **Stage 1** runs on an 800 px copy. Images are decoded with Pillow, then
  `exif_transpose` is applied (phone photos are often stored sideways). Alpha is
  flattened onto **white**, so transparent screenshots don't read as black.
- **Stage 2 (OCR)** runs on a 1600 px copy. Tesseract is called directly as a
  subprocess (TSV output, `CREATE_NO_WINDOW`, 30 s timeout) instead of via
  pytesseract. This avoids a dependency, the console flash and temp files.
- **Low confidence** means `|score − threshold| ≤ 0.10`. These rows are amber and
  can be filtered with *Low confidence only*.
- **Unreadable images** (corrupt, truncated, unsupported HEIC) go to
  **Needs Review**, unchecked, rather than being guessed.
- Results are cached in SQLite, keyed by `(path, size, mtime_ns, ANALYZER_VERSION,
  ocr_mode)`. Bump `ANALYZER_VERSION` in `core/config.py` after retuning to
  invalidate old scores. A cached heuristic-only score is upgraded with OCR on a
  later scan once OCR becomes available.

**Tuning.** All weights and bands live in `core/config.py`. The synthetic test
images in `tests/conftest.py` currently score as follows (heuristics only, neutral
filenames): notes 0.86–0.95, general 0.07–0.21. `tests/test_classifier.py` locks
that separation in.

## 6. Planner performance

Planning must stay interactive for 10k+ files, so `Planner.resolve()` is linear.

- Destination directories are listed once (`_listing`: name → path, size, mtime) and
  cached per target directory.
- Collision suffixes continue from a per-`(dir, name)` counter instead of probing
  `_1, _2, …` again for every file.
- Duplicates are found **size first**. A file is read only when another file of
  exactly the same size exists, in its target folder or earlier in the batch.
  Then the quick hash is compared (head and tail 64 KB; files up to 128 KB are
  hashed completely), and a quick-hash match is confirmed with a full BLAKE2b
  hash. Each file is hashed at most once, and hashes are cached by
  `(path, size, mtime)`. Re-planning after a click therefore does almost no I/O on
  the UI thread.
- `resolve()` accepts the scan's cancel event, so Esc also stops the planning step.

Measured on 12 000 files: scan 0.22 s, plan 0.24 s, toggle and refresh 0.34 s,
filter 0.09 s.

## 7. Preview tree performance

`ttk.Treeview` is fast, but inserting 50k rows up front isn't.

- **Lazy children.** Folders are inserted with a dummy child, and their files are
  inserted when the folder is opened, in batches of 400 per tick. On first load
  categories start expanded. A category with a single source folder fills that
  folder straight away, also in batches, so a flat folder shows its files without
  an extra click and the UI still never blocks.
- **Row cache.** `_render` memoises `(state, values, tags)` per row, and a
  refresh only calls `tree.item()` for rows whose tuple changed.
- **Visible rows first.** On refresh, rows currently on screen are updated
  synchronously. The rest are updated in chunks of 300, one chunk per `after(1)`
  tick, so the UI stays responsive.
- Checkbox images (checked, unchecked, mixed, each with a colour dot or folder glyph)
  are drawn once with Pillow and cached per theme. On a theme change the old set is
  kept alive until the tree has switched, to avoid "image doesn't exist" errors.

### Keyboard access

CustomTkinter 5.2 controls are drawn on canvases that Tk's Tab traversal skips.
`ui/widgets/keyboard.py` walks the window and every dialog and, for each button,
checkbox, switch, slider, segmented button and option menu:

- puts it in the Tab order, skipping it while it is disabled or hidden;
- draws a focus ring while it has focus;
- activates it with Space or Enter (arrow keys for sliders and segmented buttons).

Shortcuts:

- F5 scan, Ctrl+Enter apply, Esc cancel / close dialog;
- Ctrl+Z undo, Ctrl+H history, Ctrl+, settings;
- Ctrl+F search, Ctrl+E export;
- in the tree: Space toggle, Delete exclude, Ctrl+A select all, Shift+F10 menu.

## 8. Packaging

- **One-folder PyInstaller build.** It starts faster than `--onefile` and triggers
  far fewer antivirus false positives. UPX is disabled for the same reason.
- `app.spec` bundles the CustomTkinter data files, the Haar cascade XML, and
  optionally a `tesseract/` folder. `find_tesseract()` checks, in order: the
  Settings path, the bundled copy in `sys._MEIPASS`, `PATH`, then
  `Tesseract-OCR` under Program Files, Program Files (x86) and LocalAppData.
- PyTorch and EasyOCR are excluded. EasyOCR is an optional `pip install` for
  source users who want better handwriting recognition.
- Settings, history, cache and log live in `%APPDATA%\SmartFileOrganizer`. The
  `SFO_APP_DIR` environment variable overrides this, and the tests use it to stay
  hermetic.
