"""Extension routing plus content classification of photos."""

from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from typing import Callable, Optional

from . import config
from .image_analyzer import ImageAnalyzer
from .models import FileItem, ImageAnalysis, PlanEntry
from .settings import Settings

log = logging.getLogger(__name__)

ProgressFn = Callable[[int, int, str], None]   # (done, total, current name)


def label_for_score(score: Optional[float], threshold: float) -> str:
    if score is None:
        return config.CAT_REVIEW
    return config.CAT_NOTES if score >= threshold else config.CAT_GENERAL


def is_low_confidence(entry: PlanEntry, threshold: float) -> bool:
    a = entry.analysis
    return (a is not None and a.score is not None and not entry.overridden
            and abs(a.score - threshold) <= config.LOW_CONFIDENCE_BAND)


class Classifier:
    def __init__(self, settings: Settings, analyzer: Optional[ImageAnalyzer]) -> None:
        self.settings = settings
        self.analyzer = analyzer

    def route(self, ext: str) -> str:
        """Category key for an extension; ``"image"`` means "needs content analysis"."""
        if ext in config.IMAGE_EXT:
            return "image"
        if ext in config.RAW_EXT:
            return config.CAT_GENERAL
        for cat in config.CATEGORIES:
            if cat.content_classified or not cat.extensions:
                continue
            if ext in cat.extensions and self.settings.category_enabled(cat.key):
                return cat.key
        return config.CAT_OTHERS

    def default_checked(self, category: str) -> bool:
        if category in config.UNCHECKED_BY_DEFAULT:
            return False
        if category == config.CAT_OTHERS:
            return self.settings.organize_others
        return True

    def classify(self, items: list[FileItem], cancel: Optional[threading.Event] = None,
                 progress: Optional[ProgressFn] = None) -> list[PlanEntry]:
        entries: list[PlanEntry] = []
        images: list[PlanEntry] = []
        for idx, item in enumerate(items):
            route = self.route(item.ext)
            if route == "image":
                entry = PlanEntry(id=idx, item=item, category=config.CAT_REVIEW,
                                  auto_category=config.CAT_REVIEW)
                images.append(entry)
            else:
                entry = PlanEntry(id=idx, item=item, category=route, auto_category=route,
                                  checked=self.default_checked(route))
                if item.ext in config.RAW_EXT:
                    entry.analysis = ImageAnalysis(score=None, reason="Camera RAW file")
            entries.append(entry)

        total = len(images)
        if total:
            self._analyze_images(images, cancel, progress)
        return entries

    def _analyze_images(self, images: list[PlanEntry], cancel: Optional[threading.Event],
                        progress: Optional[ProgressFn]) -> None:
        threshold = self.settings.threshold
        total = len(images)

        def apply(entry: PlanEntry, analysis: ImageAnalysis) -> None:
            entry.analysis = analysis
            cat = label_for_score(analysis.score, threshold)
            entry.category = entry.auto_category = cat
            entry.checked = self.default_checked(cat)

        if self.analyzer is None:
            for e in images:
                apply(e, ImageAnalysis(score=None, reason="Image analysis unavailable",
                                       error="no analyzer"))
            return

        workers = max(1, min(config.MAX_IMAGE_WORKERS, os.cpu_count() or 1))
        done = 0
        last = 0.0
        pending: dict[Future, PlanEntry] = {}
        queue = iter(images)
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="analyze") as pool:
            def submit_next() -> bool:
                try:
                    entry = next(queue)
                except StopIteration:
                    return False
                pending[pool.submit(self.analyzer.analyze, entry.item)] = entry
                return True

            for _ in range(workers * 2):
                if not submit_next():
                    break
            while pending:
                finished, _ = wait(list(pending), timeout=0.2, return_when=FIRST_COMPLETED)
                for fut in finished:
                    entry = pending.pop(fut)
                    try:
                        apply(entry, fut.result())
                    except Exception as exc:  # noqa: BLE001
                        log.exception("Analyzer crashed on %s", entry.item.path)
                        apply(entry, ImageAnalysis(score=None, reason=str(exc), error=str(exc)))
                    done += 1
                    if not (cancel is not None and cancel.is_set()):
                        submit_next()
                now = time.monotonic()
                if progress is not None and (now - last > 0.1 or not pending):
                    last = now
                    name = next(iter(pending.values())).item.name if pending else ""
                    progress(done, total, name)
        if self.analyzer.cache is not None:
            self.analyzer.cache.flush()
