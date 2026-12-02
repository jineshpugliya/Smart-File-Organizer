from __future__ import annotations

import os

from core import config
from core.models import FileItem, PlanEntry
from core.planner import Planner
from core.settings import Settings
from core.utils import split_ext, suffixed_name


def make_entry(tmp_path, idx, name, category=config.CAT_DOCUMENTS, content=b"data",
               rel_dir="", checked=True) -> PlanEntry:
    folder = tmp_path / "src" / rel_dir if rel_dir else tmp_path / "src"
    folder.mkdir(parents=True, exist_ok=True)
    p = folder / name
    p.write_bytes(content)
    st = p.stat()
    item = FileItem(str(p), rel_dir, name, os.path.splitext(name)[1].lower().lstrip("."),
                    st.st_size, st.st_mtime_ns)
    return PlanEntry(id=idx, item=item, category=category, auto_category=category,
                     checked=checked)


def test_suffix_naming():
    assert suffixed_name("photo.jpg", 1) == "photo_1.jpg"
    assert suffixed_name("archive.tar.gz", 2) == "archive_2.tar.gz"
    assert suffixed_name("README", 1) == "README_1"
    assert split_ext(".env") == (".env", "")


def test_collision_with_existing_file(tmp_path):
    dest = tmp_path / "dest"
    (dest / "Documents").mkdir(parents=True)
    (dest / "Documents" / "a.txt").write_text("existing")
    e = make_entry(tmp_path, 1, "a.txt")
    stats = Planner(str(dest), Settings()).resolve([e])
    assert e.dest_path == str(dest / "Documents" / "a_1.txt")
    assert e.renamed and stats.conflicts == 1


def test_batch_collisions_case_insensitive(tmp_path):
    dest = tmp_path / "dest"
    a = make_entry(tmp_path, 1, "Photo.TXT", rel_dir="x")
    b = make_entry(tmp_path, 2, "photo.txt", rel_dir="y")
    c = make_entry(tmp_path, 3, "PHOTO.txt", rel_dir="z")
    Planner(str(dest), Settings()).resolve([a, b, c])
    names = sorted(os.path.basename(e.dest_path).lower() for e in (a, b, c))
    assert names == ["photo.txt", "photo_1.txt", "photo_2.txt"]


def test_unchecked_entries_do_not_reserve_names(tmp_path):
    dest = tmp_path / "dest"
    a = make_entry(tmp_path, 1, "a.txt", rel_dir="x", checked=False)
    b = make_entry(tmp_path, 2, "a.txt", rel_dir="y")
    Planner(str(dest), Settings()).resolve([a, b])
    assert a.dest_path is None
    assert os.path.basename(b.dest_path) == "a.txt" and not b.renamed


def test_preserve_structure(tmp_path):
    dest = tmp_path / "dest"
    s = Settings(preserve_structure=True)
    e = make_entry(tmp_path, 1, "a.pdf", rel_dir=os.path.join("2024", "taxes"))
    Planner(str(dest), s).resolve([e])
    assert e.dest_path == str(dest / "Documents" / "2024" / "taxes" / "a.pdf")


def test_skip_duplicates(tmp_path):
    dest = tmp_path / "dest"
    (dest / "Documents").mkdir(parents=True)
    (dest / "Documents" / "old.txt").write_bytes(b"same content")
    s = Settings(skip_duplicates=True)
    a = make_entry(tmp_path, 1, "a.txt", content=b"same content", rel_dir="x")
    b = make_entry(tmp_path, 2, "b.txt", content=b"other", rel_dir="x")
    c = make_entry(tmp_path, 3, "c.txt", content=b"other", rel_dir="y")
    d = make_entry(tmp_path, 4, "d.txt", content=b"otheR", rel_dir="y")   # same size
    stats = Planner(str(dest), s).resolve([a, b, c, d])
    assert a.duplicate_of and not a.will_run          # duplicate of existing file
    assert b.duplicate_of is None and b.will_run
    assert c.duplicate_of == b.item.path              # duplicate within the batch
    assert d.duplicate_of is None                     # same size, different content
    assert stats.duplicates == 2


def test_duplicates_off_by_default(tmp_path):
    dest = tmp_path / "dest"
    a = make_entry(tmp_path, 1, "a.txt", content=b"same", rel_dir="x")
    b = make_entry(tmp_path, 2, "b.txt", content=b"same", rel_dir="y")
    Planner(str(dest), Settings()).resolve([a, b])
    assert a.will_run and b.will_run


def test_reresolve_after_exclusion_frees_name(tmp_path):
    dest = tmp_path / "dest"
    a = make_entry(tmp_path, 1, "a.txt", rel_dir="x")
    b = make_entry(tmp_path, 2, "a.txt", rel_dir="y")
    p = Planner(str(dest), Settings())
    p.resolve([a, b])
    assert b.renamed
    a.checked = False
    p.resolve([a, b])
    assert not b.renamed and os.path.basename(b.dest_path) == "a.txt"


def test_duplicate_check_is_size_first(tmp_path, monkeypatch):
    """Only files sharing a size with another file are ever read for hashing."""
    import core.planner as planner_mod
    hashed = []
    real = planner_mod.quick_hash
    monkeypatch.setattr(planner_mod, "quick_hash",
                        lambda path, size: hashed.append(os.path.basename(path)) or real(path, size))
    dest = tmp_path / "dest"
    (dest / "Documents").mkdir(parents=True)
    (dest / "Documents" / "old.txt").write_bytes(b"12345")         # size 5
    (dest / "Documents" / "unrelated.txt").write_bytes(b"x" * 40)   # no same-size source
    entries = [
        make_entry(tmp_path, 1, "a.txt", content=b"12345", rel_dir="x"),     # dup of old.txt
        make_entry(tmp_path, 2, "b.txt", content=b"abcdefg", rel_dir="x"),   # unique size
        make_entry(tmp_path, 3, "c.txt", content=b"zz" * 10, rel_dir="x"),   # size 20
        make_entry(tmp_path, 4, "d.txt", content=b"zz" * 10, rel_dir="y"),   # dup of c in batch
    ]
    stats = Planner(str(dest), Settings(skip_duplicates=True)).resolve(entries)
    assert stats.duplicates == 2
    assert entries[0].duplicate_of.endswith("old.txt")
    assert entries[3].duplicate_of == entries[2].item.path
    assert entries[1].duplicate_of is None and entries[2].duplicate_of is None
    assert "b.txt" not in hashed and "unrelated.txt" not in hashed
    assert sorted(hashed) == ["a.txt", "c.txt", "d.txt", "old.txt"]
