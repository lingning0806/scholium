"""Scanner junk TOC filtering and deterministic structural digest utilities."""
from __future__ import annotations

import hashlib
import json
import re

from app.schemas.bookpack import TocDocument, TocNode

JUNK_TOC_TITLE_RE = re.compile(
    r"^(?:image|img|scan|page|pg|pic|photo|seite|p|图|页|扫描)\s*[-_#.]?\s*\d{1,5}$",
    re.IGNORECASE,
)


def flatten_toc_nodes(nodes: list[TocNode]) -> list[TocNode]:
    """Flatten nested TocNode list in pre-order traversal."""
    flat: list[TocNode] = []
    stack = list(reversed(nodes))
    while stack:
        node = stack.pop()
        flat.append(node)
        if node.children:
            stack.extend(reversed(node.children))
    return flat


def is_scanner_junk_toc(toc: TocDocument, page_count: int) -> bool:
    """Detect synthetic per-page scanner bookmarks such as 'Image 0001', 'Scan 002'."""
    flat = flatten_toc_nodes(toc.nodes)
    if len(flat) < 8:
        return False
    levels = {n.level for n in flat}
    if len(levels) > 2:
        return False
    junk_hits = sum(1 for n in flat if JUNK_TOC_TITLE_RE.fullmatch(n.title.strip()))
    if junk_hits / len(flat) < 0.75:
        return False
    single_page_hits = sum(1 for n in flat if (n.end_page - n.start_page) <= 0)
    if single_page_hits / len(flat) < 0.85:
        return False
    # Guard against short multi-part catalogs unless coverage matches scanned pagination.
    if page_count > 0 and len(flat) < min(15, max(8, page_count // 2)):
        return junk_hits / len(flat) >= 0.90
    return True


def effective_toc(toc: TocDocument, page_count: int) -> tuple[TocDocument, bool]:
    """Return a clean TocDocument (stripping scanner junk bookmarks) and whether junk was filtered."""
    if is_scanner_junk_toc(toc, page_count):
        return TocDocument(doc_slot=toc.doc_slot, nodes=[]), True
    return toc, False


def toc_structure_digest(toc: TocDocument) -> str:
    """Compute deterministic 8-hex-char digest of TOC structure for cache invalidation."""
    flat = flatten_toc_nodes(toc.nodes)
    if not flat:
        return "empty"
    rows = [
        (n.node_id, n.level, n.start_page, n.end_page, n.title.strip())
        for n in flat
    ]
    raw = json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:8]
