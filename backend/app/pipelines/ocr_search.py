"""Bounded, disposable search text. Never retain page rasters or word boxes here."""
from collections import OrderedDict
from pathlib import Path
from threading import Lock

from app.citation_text import fold_text
from app.pipelines.page_ocr import PageOcr, read_cached

# 1024 ordinary pages; cap oversized entries too. Keep only strings, and
# invalidate automatically on atomic replacement, even for equal-size edits.
_cache: OrderedDict[tuple, str] = OrderedDict()
_lock = Lock()


def _key(root: Path, sha: str, page: int):
    path = root / "ocr" / "pages" / f"{page}.json"
    try:
        stat = path.stat()
    except OSError:
        return None
    if getattr(stat, "st_flags", 0) & 0x40000000:
        return None
    return (path, sha, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def _text(record: PageOcr):
    return fold_text("\n".join(line.text for line in record.lines))


def _remember(key: tuple, text: str):
    if len(text) > 8192:
        return
    with _lock:
        _cache[key] = text.lower()
        _cache.move_to_end(key)
        if len(_cache) > 1024:
            _cache.popitem(last=False)


def published(root: Path, record: PageOcr):
    # Called under archive_lock just after os.replace.
    key = _key(root, record.source_sha256, record.page_num)
    if key:
        _remember(key, _text(record))


def match_page(root: Path, sha: str, page: int, needle: str):
    key = _key(root, sha, page)
    if not key:
        return None
    with _lock:
        cached = _cache.get(key)
        if cached is not None:
            _cache.move_to_end(key)
    if cached is not None and needle not in cached:
        return None
    # Always take coordinates, provenance and snippet from the same fresh version.
    record = read_cached(root, sha, page)
    if not record:
        return None
    text = _text(record)
    if cached is None:
        _remember(key, text)
    position = text.lower().find(needle)
    if position < 0:
        return None
    box = next((line.bbox for line in record.lines if needle in fold_text(line.text).lower()), None)
    return record, text[max(0, position-45):position+120], box
