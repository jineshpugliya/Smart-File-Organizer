from __future__ import annotations

import os

import pytest

from core import config
from core.cache import AnalysisCache
from core.classifier import Classifier, label_for_score
from core.image_analyzer import ImageAnalyzer, combine
from core.models import FileItem
from core.settings import Settings


def item_for(path) -> FileItem:
    st = os.stat(path)
    name = os.path.basename(path)
    return FileItem(path=str(path), rel_dir="", name=name,
                    ext=os.path.splitext(name)[1].lower().lstrip("."),
                    size=st.st_size, mtime_ns=st.st_mtime_ns)


@pytest.fixture(params=["none", "tesseract"])
def analyzer(request):
    # "none" proves the heuristics alone are good enough; "tesseract" uses OCR if
    # it is installed on this machine (it silently falls back otherwise).
    return ImageAnalyzer(ocr_engine=request.param)


def test_notes_images_score_as_notes(samples, analyzer):
    for path in samples["notes"]:
        a = analyzer.analyze(item_for(path))
        assert a.error is None, a.reason
        assert a.score is not None and a.score >= config.DEFAULT_THRESHOLD, \
            f"{path.name}: {a.score:.3f} ({a.reason}) {a.evidence}"
        assert a.reason


def test_general_images_score_as_general(samples, analyzer):
    for path in samples["general"]:
        a = analyzer.analyze(item_for(path))
        assert a.error is None, a.reason
        assert a.score is not None and a.score < config.DEFAULT_THRESHOLD, \
            f"{path.name}: {a.score:.3f} ({a.reason}) {a.evidence}"


def test_corrupt_image_needs_review(samples):
    a = ImageAnalyzer(ocr_engine="none").analyze(item_for(samples["corrupt"][0]))
    assert a.score is None and a.error
    assert label_for_score(a.score, 0.55) == config.CAT_REVIEW


def test_extension_routing():
    s = Settings()
    c = Classifier(s, None)
    assert c.route("mp4") == config.CAT_VIDEOS
    assert c.route("MKV".lower()) == config.CAT_VIDEOS
    assert c.route("pdf") == config.CAT_DOCUMENTS
    assert c.route("jpg") == "image"
    assert c.route("cr2") == config.CAT_GENERAL
    assert c.route("mp3") == config.CAT_OTHERS          # optional category disabled
    s.optional_categories[config.CAT_AUDIO] = True
    assert c.route("mp3") == config.CAT_AUDIO
    assert c.route("xyz") == config.CAT_OTHERS


def test_classify_defaults(samples, tmp_path):
    files = []
    for name in ("movie.mp4", "report.pdf", "song.mp3", "thing.xyz"):
        p = tmp_path / name
        p.write_bytes(b"x" * 10)
        files.append(item_for(p))
    files.append(item_for(samples["corrupt"][0]))
    files.append(item_for(samples["notes"][0]))
    entries = Classifier(Settings(), ImageAnalyzer(ocr_engine="none")).classify(files)
    by_name = {e.item.name: e for e in entries}
    assert by_name["movie.mp4"].category == config.CAT_VIDEOS and by_name["movie.mp4"].checked
    assert by_name["thing.xyz"].category == config.CAT_OTHERS
    assert not by_name["thing.xyz"].checked                  # organize others is OFF
    assert by_name["broken_image.jpg"].category == config.CAT_REVIEW
    assert not by_name["broken_image.jpg"].checked           # needs review unchecked
    assert by_name["notebook_page.jpg"].category == config.CAT_NOTES


def test_cache_roundtrip(samples, tmp_path):
    cache = AnalysisCache(tmp_path / "c.sqlite3")
    an = ImageAnalyzer(ocr_engine="none", cache=cache)
    item = item_for(samples["general"][0])
    first = an.analyze(item)
    cache.flush()
    second = an.analyze(item)
    assert second.score == first.score and second.reason == first.reason
    cache.close()


def test_combine_is_monotonic():
    assert combine({}) == pytest.approx(0.5)
    assert combine({"text": 1.0}) > 0.5 > combine({"face": -1.0})


def test_filename_keyword_whole_token(tmp_path):
    from core.image_analyzer import ImageAnalyzer as IA
    ev, notes = {}, {}
    IA._stage0(FileItem("x", "", "doctor_visit.jpg", "jpg", 1, 1), {}, (10, 10, 3), ev, notes)
    assert "filename" not in ev
    IA._stage0(FileItem("x", "", "doc_12.jpg", "jpg", 1, 1), {}, (10, 10, 3), ev, notes)
    assert ev["filename"] == 1.0
