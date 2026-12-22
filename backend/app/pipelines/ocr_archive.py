"""Local page versions. Publish a new active view only after archiving both sides."""
from __future__ import annotations

import hashlib
import threading
from datetime import datetime, timezone
from pathlib import Path

from app.pipelines import page_ocr, ocr_search
from app.pipelines.page_ocr import Engine, OcrError, PageOcr, read_cached
from app.pipelines.page_repair import RepairConflict, check_source
from app.schemas.bookpack import BookManifest
from app.storage.pack_store import PackStore, atomic_write_json

engine_slot = threading.BoundedSemaphore(1)
archive_lock = threading.RLock()


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def version_id(record: PageOcr) -> str:
    # Preserve filenames written before the optional refinement field existed.
    exclude = {"refinement"} if record.refinement is None else set()
    return hashlib.sha256(record.model_dump_json(exclude=exclude).encode()).hexdigest()


def _path(root: Path, page: int, key: str) -> Path:
    return root / "ocr" / "versions" / str(page) / (key + ".json")


def _archive(root: Path, record: PageOcr):
    path = _path(root, record.page_num, version_id(record))
    if not path.exists():
        atomic_write_json(path, record)


def versions(root: Path, sha: str, page: int) -> dict[str, PageOcr]:
    records = {}
    for path in (root / "ocr" / "versions" / str(page)).glob("*.json"):
        try:
            if getattr(path.stat(), "st_flags", 0) & 0x40000000:
                continue
            record = PageOcr.model_validate_json(path.read_bytes())
            if record.source_sha256 != sha or record.page_num != page:
                continue
            key = version_id(record)
            # Keep backward compatibility with legacy archive hashes (before refinement / override_native fields)
            legacy_hashes = {key}
            if record.refinement is None and not record.override_native:
                legacy_hashes.add(hashlib.sha256(record.model_dump_json(exclude={"refinement", "override_native"}).encode()).hexdigest())
                legacy_hashes.add(hashlib.sha256(record.model_dump_json(exclude={"override_native"}).encode()).hexdigest())
                legacy_hashes.add(hashlib.sha256(record.model_dump_json().encode()).hexdigest())
            elif record.refinement is None:
                legacy_hashes.add(hashlib.sha256(record.model_dump_json().encode()).hexdigest())
            if path.stem in legacy_hashes:
                records[path.stem] = record
        except (ValueError, OSError):
            continue
    current = read_cached(root, sha, page)
    if current:
        if current not in records.values():
            records[version_id(current)] = current
    return records


def _publish(root: Path, prev: PageOcr | None, record: PageOcr, *, choose: bool) -> PageOcr:
    target = root / "ocr" / "pages" / f"{record.page_num}.json"
    if target.exists() and getattr(target.stat(), "st_flags", 0) & 0x40000000:
        raise RepairConflict("识别文件尚未下载，请先在本机保留副本。")
    if prev:
        _archive(root, prev)
    _archive(root, record)
    if prev and prev.corrected and not choose:
        return prev
    atomic_write_json(target, record)
    ocr_search.published(root, record)
    return record


def archive_candidate(root: Path, sha: str, page: int, expected: str,
                      candidate: PageOcr) -> tuple[str, PageOcr]:
    """Archive a Stage-2 crop-refinement candidate under ocr/versions without changing active view."""
    with archive_lock:
        prev = read_cached(root, sha, page)
        if (prev.revision if prev else "") != expected:
            raise RepairConflict("本页版本已变化，请刷新后重新核对。")
        target = root / "ocr" / "pages" / f"{page}.json"
        if target.exists() and getattr(target.stat(), "st_flags", 0) & 0x40000000:
            raise RepairConflict("识别文件尚未下载，请先在本机保留副本。")
        if prev:
            _archive(root, prev)
        _archive(root, candidate)
        return version_id(candidate), candidate


def revise(root: Path, sha: str, page: int, expected: str, texts: list[str] | None,
           version: str | None) -> PageOcr:
    with archive_lock:
        prev = read_cached(root, sha, page)
        if (prev.revision if prev else "") != expected:
            raise RepairConflict("本页版本已变化，请刷新后重新核对。")
        if version:
            selected = versions(root, sha, page).get(version)
            if not selected:
                raise OcrError("未找到与本书匹配的历史版本。")
        else:
            if not prev or not texts or len(texts) != len(prev.lines):
                raise OcrError("请逐行核对并保留原图行数。")
            lines = []
            for original, text in zip(prev.lines, texts):
                text = text.strip()
                if not text or "\n" in text or "\r" in text:
                    raise OcrError("每个识别行需保留一行文字。")
                lines.append(original if text == original.text else
                             original.model_copy(update={"text": text, "words": []}))
            selected = prev.model_copy(update={
                "corrected": True,
                "override_native": prev.override_native,
                "lines": lines,
                "created_at": now(),
                "parent_revision": prev.revision,
            })
        return _publish(root, prev, selected, choose=True)


def recognize_page(
    store: PackStore,
    manifest: BookManifest,
    page: int,
    engine: Engine,
    language: str,
    *,
    force: bool = False,
    batch: bool = False,
    override_native: bool = False,
    edition_id: str = "primary",
) -> PageOcr:
    """Caller owns engine_slot. A concurrent manual correction always wins."""
    root = store.ocr_root(manifest.book_id, edition_id)
    _, resolved = store.resolve_edition(manifest.book_id, edition_id)
    doc = resolved.doc
    sha = doc.sha256
    pdf = check_source(manifest, edition_id=edition_id)
    prev = read_cached(root, sha, page)
    if (
        prev
        and not force
        and (batch or (prev.engine, prev.language) == (engine, language))
        and (not override_native or prev.override_native)
    ):
        return prev
    lines = page_ocr.recognize(pdf, page, engine, language, store.settings.tesseract_bin)
    if not lines:
        raise OcrError("本页未识别到文字，请核对原图和识别语言。")
    return publish_batch_record(
        store,
        manifest,
        edition_id,
        page,
        engine,
        language,
        lines,
        pdf=pdf,
        prev=prev,
        override_native=override_native,
    )


def publish_batch_record(
    store: PackStore,
    manifest: BookManifest,
    edition_id: str,
    page: int,
    engine: Engine,
    language: str,
    lines: list[page_ocr.OcrLine],
    *,
    pdf: Path | None = None,
    prev: PageOcr | None = None,
    override_native: bool = False,
) -> PageOcr:
    """Publish recognized lines for any edition under archive_lock while honoring manual revisions."""
    root = store.ocr_root(manifest.book_id, edition_id)
    _, resolved = store.resolve_edition(manifest.book_id, edition_id)
    doc = resolved.doc
    sha = doc.sha256
    if pdf is None:
        pdf = check_source(manifest, edition_id=edition_id)
    if prev is None:
        prev = read_cached(root, sha, page)
    record = PageOcr(
        version=1,
        source_sha256=sha,
        page_num=page,
        engine=engine,
        language=language,
        created_at=now(),
        lines=lines,
        override_native=override_native,
    )
    with archive_lock:
        _, latest_res = store.resolve_edition(manifest.book_id, edition_id)
        if latest_res.doc != doc or check_source(manifest, edition_id=edition_id) != pdf:
            raise RepairConflict("识别期间原件发生变化，结果未保存。")
        current = read_cached(root, sha, page)
        if current != prev:
            _archive(root, record)
            raise RepairConflict("本页已切换版本，新结果已另存。")
        return _publish(root, current, record, choose=False)
