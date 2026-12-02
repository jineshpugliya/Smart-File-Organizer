# Manual test checklist

Run this before a release, against the **packaged** build
(`dist\SmartFileOrganizer\SmartFileOrganizer.exe`), on a Windows 10 or 11 machine.
The automated suite (`python -m pytest -q`) covers the core logic; this list covers
what only a real desktop, real drives and a human can confirm.

**Setup.** Generate sample data with `python tests\conftest.py C:\Temp\sfo\messy`.
Add some PDFs, an MP4, a `.txt`, an `.mp3` and a `.exe`. Keep a copy of that folder
so you can reset between tests. Use `C:\Temp\sfo\clean` as the destination unless a
step says otherwise.

Mark each box when the result matches **Expect**.

## 0. Install and start

- [ ] `SmartFileOrganizer.exe --self-test` exits with code 0.
      `%APPDATA%\SmartFileOrganizer\self-test.txt` ends with `RESULT: OK`.
- [ ] Double-click the exe. **Expect:** the window opens in under 5 s with no console
      window, and the taskbar shows the app icon, not Python's.
- [ ] Start a second copy. **Expect:** "already running" message; the first copy is
      unaffected.
- [ ] Installer (if built): install, launch from the Start menu, uninstall.
      **Expect:** no leftovers in Program Files. User data in `%APPDATA%` is kept.

## 1. Folder validation

- [ ] Empty fields. **Expect:** "Pick a source folder to begin", and Apply looks
      disabled.
- [ ] Source = destination. **Expect:** error, and Scan shows a red toast.
- [ ] Destination inside source (`messy\out`). **Expect:** error.
- [ ] Source inside a previous destination, i.e. a folder containing
      `.sfo-destination`. **Expect:** error.
- [ ] A destination that doesn't exist yet. **Expect:** amber "will be created on
      Apply".
- [ ] Paste a path with surrounding quotes from Explorer's "Copy as path".
      **Expect:** accepted.
- [ ] Move mode with a read-only source (e.g. a DVD or a share without write
      access). **Expect:** error explaining Move needs write access.

## 2. Scan

- [ ] Scan the sample folder. **Expect:**
  - categories Videos, Documents, Photos/Notes, Photos/General, Needs Review;
  - `broken_image.jpg` is in Needs Review and unchecked;
  - `Thumbs.db` is ignored.
- [ ] Without Tesseract installed, the first scan shows the one-time "OCR is not
      available" dialog. **Open Settings** goes to Photos & OCR. It doesn't appear
      again.
- [ ] Press **Esc** during a scan of a large folder (10k+ files). **Expect:** it stops
      within about 1 s and the UI remains usable.
- [ ] Scan the same folder again. **Expect:** much faster, because photo scores come
      from the cache.
- [ ] A folder containing a junction or symlink that points back to its parent.
      **Expect:** no infinite loop; the link is not followed.
- [ ] A OneDrive folder with online-only files. **Expect:** placeholders are skipped
      and nothing is downloaded (check the OneDrive tray icon).
- [ ] Untick **Include subfolders**. **Expect:** only top-level files are listed.

## 3. Review

- [ ] Click file, folder and category checkboxes. **Expect:** parents become
      tri-state, and the footer count and Apply label update immediately.
- [ ] **Space** and **Delete** on a multi-selection; **Ctrl+A**.
- [ ] Search `report`, then `.pdf`. Click category chips to hide and show
      categories.
- [ ] **Low confidence only**. **Expect:** only amber rows and Needs Review.
- [ ] Right-click a photo, choose *Move to Notes*, then *Reset to automatic*.
- [ ] Right-click, *Exclude all .txt files*, then save it permanently.
      **Expect:** `.txt` appears in Settings → Ignore list.
- [ ] **Exclude types…** dialog: untick `pdf`. **Expect:** all PDFs are unchecked.
- [ ] Settings → move the threshold slider. **Expect:** photos re-label without a
      re-scan, and manual overrides are kept.
- [ ] Select a photo, a video and a PDF. **Expect:** the preview pane shows a
      thumbnail, the video's first frame, and a file icon respectively.
- [ ] **Export plan…** to CSV and open it in Excel. **Expect:** one row per file with
      the action and destination.
- [ ] Switch the theme: Light, Dark, System. **Expect:** the tree, chips and dialogs
      are all restyled.

## 4. Apply (Copy)

- [ ] Apply in Copy mode. **Expect:**
  - the confirm dialog lists the totals;
  - the progress bar shows the file count, bytes and ETA;
  - the result dialog shows the counts;
  - **Open destination** opens Explorer.
- [ ] Check `clean\`. **Expect:** files are in the right folders and timestamps match
      the originals; `messy\` is untouched.
- [ ] **Collisions.** Put `report_1.pdf` in two source subfolders. **Expect:**
      `report_1.pdf` and `report_1_1.pdf`, and nothing overwritten.
- [ ] Existing file in the destination with the same name but different content.
      **Expect:** the new file gets `_1` and the existing file is unchanged (compare
      hashes).
- [ ] **Duplicates** with *Skip duplicates* on: the same file already in the
      destination. **Expect:** marked as a duplicate and skipped.
- [ ] Case-only clash: `Photo.JPG` vs `photo.jpg`. **Expect:** treated as a
      collision.

## 5. Apply (Move)

- [ ] Move within the same drive. **Expect:** near-instant; source files are gone and
      present in the destination.
- [ ] Move across drives (e.g. `D:` to a USB stick). **Expect:** copy, verify, then
      delete; progress shows bytes.
- [ ] **Locked file.** Open a `.docx` in Word, or a `.txt` with an exclusive lock,
      then Move. **Expect:** the file is skipped with "in use" and the run carries on.
- [ ] Rename or delete a source file *after* scanning but *before* Apply.
      **Expect:** "changed or missing since scan", skipped.

## 6. Cancel and crash

- [ ] Cancel during a Copy of a large video (over 2 GB). **Expect:**
  - it stops within a second;
  - no `*.sfo-partial` file remains;
  - the run shows as *cancelled* in History and can be undone.
- [ ] Kill the process in Task Manager mid-Move. Restart the app. **Expect:** History
      shows the run as *interrupted*, and Undo restores everything that was moved.
- [ ] Disk full: copy to a nearly full USB stick. **Expect:**
  - a space warning before Apply;
  - files that don't fit are reported as errors, with no partial files left;
  - the files already copied remain undoable.

## 7. Undo

- [ ] Undo a Copy run. **Expect:** all copies are deleted, and the created folders
      and the `.sfo-destination` marker are removed.
- [ ] Undo a Move run. **Expect:** every file is back in its original subfolder, and
      deleted subfolders are recreated.
- [ ] Undo a Move after putting a different file at one of the original paths.
      **Expect:** that file is restored with a `_1` suffix and nothing is
      overwritten.
- [ ] Edit one copied file, then undo the Copy run. **Expect:** the "modified copies"
      dialog appears. *Skip* keeps the edited file; *Delete anyway* removes it.
- [ ] Undo with one destination file locked. **Expect:**
  - it's reported as failed;
  - the run stays undoable;
  - retrying after unlocking finishes the undo.
- [ ] After a Copy run, delete one original, then undo. **Expect:** that copy is
      listed as "its original no longer exists" and kept by default.
- [ ] After a Copy run, delete one copy and drag its original into the copy's
      place, then undo. **Expect:** listed as "replaced by a different file" and
      kept.
- [ ] Two runs. **Expect:** only the latest one offers Undo (last in, first out).
- [ ] The **↶ Undo** header button and **Ctrl+Z** undo the latest run. The button is
      disabled when there is nothing to undo.

## 8. Edge cases

- [ ] Paths longer than 260 characters (deeply nested folders). **Expect:** scanned,
      copied, moved and undone correctly.
- [ ] Unicode names, e.g. `résumé.pdf`, `写真.jpg`, emoji. **Expect:** handled
      everywhere, including the CSV export.
- [ ] Read-only source file in Move mode, same drive. **Expect:** moved; undo restores
      it.
- [ ] Read-only source file in Move mode, across drives. **Expect:**
  - copied, and the read-only original is **kept**;
  - the result says the original couldn't be deleted;
  - undo removes only the copy.
- [ ] A HEIC photo from an iPhone. **Expect:** a thumbnail is shown and it's
      classified.
- [ ] A camera RAW file (`.CR2` / `.NEF`). **Expect:** Photos/General.
- [ ] 10,000+ files. **Expect:**
  - scan time is dominated by photo analysis;
  - the tree stays responsive while scrolling, toggling and filtering;
  - memory stays under about 500 MB.
- [ ] 150 % and 200 % display scaling. **Expect:** crisp text, readable tree rows, and
      no clipped buttons or labels.
- [ ] A small screen (1366×768). **Expect:** the window fits and nothing is cut off.

## 8b. Keyboard only (unplug the mouse)

- [ ] **Tab / Shift+Tab** cycle through the folder fields, Browse, Include
      subfolders, Copy/Move, Scan, search, the switch, Exclude types, the tree, the
      chips and the header buttons. **Expect:** a visible focus ring, and disabled
      buttons are skipped.
- [ ] Space or Enter presses buttons and toggles checkboxes and switches; Left and
      Right switch Copy/Move.
- [ ] Complete a whole run (F5, review with Space/Delete in the tree, Ctrl+Enter,
      Enter to confirm) and undo it (Ctrl+Z) without the mouse.
- [ ] In Settings, Tab to the threshold slider and change it with the arrow keys.
      Esc closes any dialog.

## 9. Settings and persistence

- [ ] Change options and the ignore list, then restart. **Expect:** they're kept, and
      the last folders are pre-filled.
- [ ] Settings → Photos & OCR → Browse to `tesseract.exe` → **Test**. **Expect:**
      shows the version.
- [ ] **Clear analysis cache**, then re-scan. **Expect:** photos are analysed again.
- [ ] **Reset to defaults**.
- [ ] Corrupt `settings.json` by hand. **Expect:** the app starts with defaults and
      the bad file is kept as `settings.json.corrupt`.
- [ ] Put wrong types in `settings.json`, e.g. `"skip_duplicates": "false"`,
      `"history_limit": true` or `"ignore": {"extensions": "txt"}`. **Expect:** each
      bad value falls back to its default and the app starts normally.
- [ ] Type folder paths and switch Copy/Move. **Expect:** no
      `.sfo-write-test-*` files ever appear in either folder before Apply.
- [ ] `app.log` exists and rotates (2 MB × 4).
