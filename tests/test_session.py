from __future__ import annotations

import csv
import os

from core import config
from core.models import FileItem, ImageAnalysis, PlanEntry
from core.planner import Planner
from core.scanner import ScanResult
from core.session import Filters, ReviewSession
from core.settings import Settings


def make_session(tmp_path, specs) -> ReviewSession:
    """specs: list of (rel_dir, name, category, score or None)."""
    settings = Settings()
    entries = []
    for i, (rel_dir, name, cat, score) in enumerate(specs):
        folder = tmp_path / "src" / rel_dir
        folder.mkdir(parents=True, exist_ok=True)
        p = folder / name
        p.write_bytes(name.encode())
        st = p.stat()
        item = FileItem(str(p), rel_dir, name, os.path.splitext(name)[1][1:].lower(),
                        st.st_size, st.st_mtime_ns)
        e = PlanEntry(i, item, cat, cat)
        if score is not None:
            e.analysis = ImageAnalysis(score=score, reason="test")
        entries.append(e)
    dest = str(tmp_path / "dest")
    s = ReviewSession(settings, str(tmp_path / "src"), dest, "copy", entries, ScanResult(),
                      Planner(dest, settings))
    s.replan()
    return s


SPECS = [
    ("", "a.txt", config.CAT_DOCUMENTS, None),
    ("work", "b.txt", config.CAT_DOCUMENTS, None),
    ("work", "c.pdf", config.CAT_DOCUMENTS, None),
    (os.path.join("work", "deep"), "d.pdf", config.CAT_DOCUMENTS, None),
    ("phone", "page.jpg", config.CAT_NOTES, 0.80),
    ("phone", "unsure.jpg", config.CAT_NOTES, 0.58),
    ("phone", "beach.jpg", config.CAT_GENERAL, 0.20),
]


def test_exclude_extension(tmp_path):
    s = make_session(tmp_path, SPECS)
    changed = s.set_extension_included("txt", False)
    assert len(changed) == 2
    assert all(not e.checked for e in s.entries if e.item.ext == "txt")
    s.replan()
    assert s.summary().selected == 5
    s.set_extension_included(".TXT", True)
    assert all(e.checked for e in s.entries)


def test_exclude_folder_includes_subfolders(tmp_path):
    s = make_session(tmp_path, SPECS)
    changed = s.set_folder_included("work", False)
    names = {s.by_id[i].item.name for i in changed}
    assert names == {"b.txt", "c.pdf", "d.pdf"}
    # root folder only affects files directly in it
    changed = s.set_folder_included("", False)
    assert {s.by_id[i].item.name for i in changed} == {"a.txt"}


def test_override_and_reset(tmp_path):
    s = make_session(tmp_path, SPECS)
    beach = next(e for e in s.entries if e.item.name == "beach.jpg")
    doc = next(e for e in s.entries if e.item.name == "a.txt")
    s.override([beach.id, doc.id], config.CAT_NOTES)
    assert beach.category == config.CAT_NOTES and beach.overridden
    assert doc.category == config.CAT_DOCUMENTS          # only photos can be overridden
    s.replan()
    assert "Notes_and_Documents" in beach.dest_path
    s.reset_override([beach.id])
    assert beach.category == config.CAT_GENERAL and not beach.overridden


def test_threshold_relabels_without_rescan(tmp_path):
    s = make_session(tmp_path, SPECS)
    unsure = next(e for e in s.entries if e.item.name == "unsure.jpg")
    assert s.is_low_confidence(unsure)
    s.set_threshold(0.60)
    assert unsure.category == config.CAT_GENERAL
    s.set_threshold(0.50)
    assert unsure.category == config.CAT_NOTES


def test_threshold_respects_manual_override(tmp_path):
    s = make_session(tmp_path, SPECS)
    unsure = next(e for e in s.entries if e.item.name == "unsure.jpg")
    s.override([unsure.id], config.CAT_NOTES)
    s.set_threshold(0.70)
    assert unsure.category == config.CAT_NOTES


def test_filters_and_groups(tmp_path):
    s = make_session(tmp_path, SPECS)
    s.filters = Filters(text=".pdf")
    assert {e.item.name for e in s.visible_entries()} == {"c.pdf", "d.pdf"}
    s.filters = Filters(low_confidence_only=True)
    assert [e.item.name for e in s.visible_entries()] == ["unsure.jpg"]
    s.filters = Filters(hidden_categories={config.CAT_DOCUMENTS})
    groups = s.groups()
    assert config.CAT_DOCUMENTS not in groups and config.CAT_NOTES in groups
    assert s.check_state(s.entries) == "on"
    s.set_checked([0], False)
    assert s.check_state(s.entries) == "mixed"


def test_export_csv(tmp_path):
    s = make_session(tmp_path, SPECS)
    out = tmp_path / "plan.csv"
    assert s.export_csv(str(out)) == len(SPECS)
    rows = list(csv.reader(open(out, encoding="utf-8-sig")))
    assert rows[0][0] == "Selected" and len(rows) == len(SPECS) + 1


def test_organize_others_respects_user_exclusions(tmp_path):
    s = make_session(tmp_path, [
        ("", "a.xyz", config.CAT_OTHERS, None),
        ("", "b.log", config.CAT_OTHERS, None),
        ("junk", "c.xyz2", config.CAT_OTHERS, None),
    ])
    for e in s.entries:
        e.checked = False
    s.set_extension_included("log", False)
    s.set_folder_included("junk", False)
    changed = s.set_organize_others(True)
    assert {s.by_id[i].item.name for i in changed} == {"a.xyz"}
    assert not s.by_id[1].checked and not s.by_id[2].checked
