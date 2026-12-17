"""Read-only geometric semantic reflow builder for text-layer and OCR PDF pages."""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, replace

from app.citation_text import fold_text
from app.ingest.reading_order import DOT_LEADER, line_bands, reading_columns
from app.schemas.bookpack import PageBlock, PageData, ReflowBlock, ReflowPage

_CJK_OR_PUNCT_RE = re.compile(
    r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af，。！？；：、（）「」『』〔〕【】《》“”‘’—…·]"
)
_SENTENCE_END_RE = re.compile(r"[。！？.!?…]+(?:[」』”’）)\]]+)?\s*$")
_ASCII_HYPHEN_END_RE = re.compile(r"[A-Za-z]-$")
_ASCII_WORD_START_RE = re.compile(r"^[A-Za-z]")
_FOOTNOTE_PREFIX_RE = re.compile(
    r"^(?:[*\u2020\u2021\u2460-\u2473]|〔\d+〕|\[\d+\]|\(\d+\)|\d{1,3}[.、\s])"
)
_PAGE_NUMBER_ONLY_RE = re.compile(r"^(?:-?\s*\d{1,4}\s*-?|[ivxlcdm]+)$", re.IGNORECASE)


_MARGIN_RE = re.compile(
    r"(?:原\s*\d+(?:\s*[/\-–—]\s*\d+)?|[AB](?:\d{1,4}[ivxlcdm]*|[ivxlcdm]+)(?:\s*/\s*[AB](?:\d{1,4}[ivxlcdm]*|[ivxlcdm]+))?|[ivxlcdm]+)",
    re.IGNORECASE,
)
_CHAPTER_RE = re.compile(
    r"^(?:第\s*[一二三四五六七八九十百零〇\d]+\s*[章篇节编部卷]|(?:Chapter|Part|Book|Kapitel|Teil)\s+"
    r"|§|[一二三四五六七八九十]+[、.]|[IVXLCDM]+[.、\s]|\d+(?:\.\d+)*[、.\s])", re.IGNORECASE,
)


@dataclass(frozen=True)
class _Line:
    block_id: str
    kind: str
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    sublines: int = 1
    trimmed: bool = False
    numbered_header: bool = False

    @property
    def box(self) -> tuple[float, float, float, float]:
        return self.x0, self.y0, self.x1, self.y1

    @property
    def mid(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def height(self) -> float:
        return max(0.001, (self.y1 - self.y0) / max(1, self.sublines))

    @property
    def width(self) -> float:
        return max(0.0, self.x1 - self.x0)


def _norm_title(text: str) -> str:
    return re.sub(r"[\s·•\-—–:：()（）\[\]]+", "", text).lower()


def _join_lines(left: str, right: str) -> str:
    a = left.rstrip()
    b = right.lstrip()
    if not a:
        return b
    if not b:
        return a
    if _ASCII_HYPHEN_END_RE.search(a) and _ASCII_WORD_START_RE.match(b):
        return a[:-1] + b
    if _CJK_OR_PUNCT_RE.match(a[-1]) or _CJK_OR_PUNCT_RE.match(b[0]):
        return a + b
    return f"{a} {b}"


def _join_block_lines(parts: list[str]) -> str:
    merged = parts[0]
    for nxt in parts[1:]:
        merged = _join_lines(merged, nxt)
    return merged


def _union_bbox(lines: list[_Line]) -> list[float]:
    return [
        round(min(ln.x0 for ln in lines), 4),
        round(min(ln.y0 for ln in lines), 4),
        round(max(ln.x1 for ln in lines), 4),
        round(max(ln.y1 for ln in lines), 4),
    ]


def _percentile(values: list[float], ratio: float) -> float:
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * ratio))))
    return ordered[idx]


def _page_stats(lines: list[_Line]) -> tuple[float, float, float, float]:
    main = [ln for ln in lines if ln.y0 > 0.075 and ln.y1 < 0.905] or lines
    # On journal pages the notes can outnumber the body lines.
    upper = [ln for ln in main if ln.y0 < 0.45 and ln.kind != "footnote"]
    body_h = statistics.median(ln.height for ln in main)
    if upper and any(ln.y0 >= 0.45 and _FOOTNOTE_PREFIX_RE.match(ln.text) for ln in main):
        body_h = max(body_h, _percentile([ln.height for ln in upper], .35))
    wide = [ln for ln in main if ln.width >= 0.28 and len(ln.text) >= 8] or [
        ln for ln in main if ln.width >= 0.28
    ] or main
    body_x0 = _percentile([ln.x0 for ln in wide], 0.15)
    body_x1 = _percentile([ln.x1 for ln in wide], 0.85)
    gaps = [
        b.y0 - a.y1 for a, b in zip(main, main[1:])
        if 0 <= b.y0 - a.y1 < body_h * 1.5
    ]
    return body_h, body_x0, body_x1, statistics.median(gaps) if gaps else body_h * 0.5


def _toc_hit(text: str, titles: set[str]) -> bool:
    norm = _norm_title(text)
    return norm in titles or (len(norm) >= 4 and any(norm in t for t in titles))


def _to_lines(blocks: list[PageBlock], markers: list[tuple[float, float, str]]) -> list[_Line]:
    raw: list[_Line] = []
    for blk in blocks:
        parts = [" ".join(p.split()) for p in blk.text.splitlines() if p.strip()]
        if not parts or len(blk.bbox) < 4 or blk.kind == "header_footer":
            continue
        x0, y0, x1, y1 = blk.bbox[:4]
        # Keep the original per-line height when peeling edge sublines from a
        # combined MuPDF box. Interior citations must remain verbatim.
        step = (y1 - y0) / len(parts)
        start, stop = 0, len(parts)
        has_leader = bool(DOT_LEADER.search(blk.text))
        if not has_leader and len(parts) > 1 and all(_MARGIN_RE.fullmatch(p) for p in parts):
            for i, part in enumerate(parts):
                markers.append((y0 + i * step, y0 + (i + 1) * step, part))
            continue
        while not has_leader and start < stop - 1 and _MARGIN_RE.fullmatch(parts[start]):
            markers.append((y0 + start * step, y0 + (start + 1) * step, parts[start]))
            start += 1
        while not has_leader and stop > start + 1 and _MARGIN_RE.fullmatch(parts[stop - 1]):
            stop -= 1
            markers.append((y0 + stop * step, y0 + (stop + 1) * step, parts[stop]))
        trimmed = start > 0 or stop < len(parts)
        rows = parts[start:stop]
        if len(rows) > 1 and sum(bool(DOT_LEADER.search(p)) for p in rows) >= 2:
            for i, part in enumerate(rows, start):
                raw.append(_Line(blk.block_id, blk.kind, part, x0, y0 + i * step, x1, y0 + (i + 1) * step))
            continue
        txt, count = _join_block_lines(rows), len(rows)
        numbered = any(p.isdecimal() for p in rows) or bool(
            count == 1 and blk.kind != "heading" and re.search(r"^\d{2,4}\s+|\s+\d{1,4}$", txt)
        )
        raw.append(_Line(blk.block_id, blk.kind, txt, x0, y0 + start * step, x1, y0 + stop * step,
                         count, trimmed, numbered))
    return raw


def _clean_lines(raw: list[_Line], titles: set[str], markers: list[tuple[float, float, str]]) -> list[_Line]:
    raw.sort(key=lambda ln: (ln.y0, ln.x0))
    first = raw[0]
    without_number = re.sub(r"^\d+\s*|\s*\d+$", "", first.text)
    title = first.text if not first.text[:1].isdigit() else without_number
    if (first.y1 <= .16 and first.sublines <= 2 and len(first.text) <= 60 and first.numbered_header
            and not _SENTENCE_END_RE.search(first.text) and not DOT_LEADER.search(first.text)
            and not _toc_hit(first.text, titles)
            and not _toc_hit(without_number, titles) and not _CHAPTER_RE.match(title)):
        raw = raw[1:]
    if not raw:
        return []

    basis = [ln for ln in raw if not ln.trimmed and ln.width >= .14] or raw
    body_h, left, right, _ = _page_stats(basis)
    kept = []
    has_leaders = any(DOT_LEADER.search(row.text) for row in raw)
    for ln in raw:
        if ln.y0 >= .905 and (_PAGE_NUMBER_ONLY_RE.match(ln.text) or (len(ln.text) <= 28 and ln.height <= body_h * 1.05)):
            continue
        if ln.y1 <= .085 and _norm_title(ln.text) not in titles and (
            (ln is raw[0] and len(ln.text) <= 45 and ln.height <= body_h * 1.1)
            or (ln.y1 <= .065 and len(ln.text) <= 32 and ln.height <= body_h * 1.08)
        ):
            continue
        outside = ln.x0 >= right - .008 or ln.x1 <= left + .008
        small = (ln.x0 >= right or ln.x1 <= left) and ln.height <= body_h * .88
        if (outside and ln.width < .14 and not DOT_LEADER.search(ln.text)
                and not (has_leaders and _PAGE_NUMBER_ONLY_RE.fullmatch(ln.text))
                and (_MARGIN_RE.fullmatch(ln.text) or (
                    small and not _FOOTNOTE_PREFIX_RE.match(ln.text)
                    and not re.search(r"[()（）〔〕\[\]:：]", ln.text)
                ))):
            markers.append((ln.y0, ln.y1, ln.text))
            continue
        if ln.trimmed and ln.x0 < right and ln.x1 > left:
            ln = replace(ln, x0=max(left, ln.x0), x1=min(right, ln.x1))
        kept.append(ln)
    return kept


def _physical_lines(column: list[_Line]) -> list[_Line]:
    result: list[_Line] = []
    for band in line_bands(column, lambda ln: ln.box, 1):
        leader = any(DOT_LEADER.search(ln.text) for ln in band)
        current = band[0]
        for nxt in band[1:]:
            gap = nxt.x0 - current.x1
            if current.sublines == nxt.sublines == 1 and gap >= -.03 and (gap <= .045 or leader):
                # A raised reference can give just one fragment a spurious role.
                kind = current.kind if current.kind == nxt.kind else "paragraph"
                text = (current.text + nxt.text if current.text.endswith("-")
                        else _join_lines(current.text, nxt.text))
                current = _Line(current.block_id, kind, text, *_union_bbox([current, nxt]))
            else:
                result.append(current)
                current = nxt
        result.append(current)
    return result


def _classify(kept: list[_Line], titles: set[str], body_h: float, width: float) -> list[str]:
    roles = []
    in_notes = False
    for ln in kept:
        if DOT_LEADER.search(ln.text):
            roles.append("entry")
            in_notes = False
            continue
        note_eligible = not ln.trimmed or bool(_FOOTNOTE_PREFIX_RE.match(ln.text))
        is_circled_or_sym_note = bool(re.match(r"^(?:[\u2460-\u2473]|[*\u2020\u2021])\s*\S", ln.text))
        in_notes = (note_eligible and ln.kind == "footnote") or (
            ln.y0 >= .45 and (
                (note_eligible and ln.height <= body_h * .88 and bool(_FOOTNOTE_PREFIX_RE.match(ln.text)))
                or (ln.y0 >= .68 and is_circled_or_sym_note and ln.height <= body_h * 1.15)
                or (in_notes and note_eligible and (ln.height <= body_h * .92 or ln.kind == "footnote"))
            )
        )
        if in_notes:
            roles.append("footnote")
            continue
        large = (ln.height >= body_h * 1.18 and ln.sublines <= 2 and len(ln.text) <= 80
                 and not re.search(r"[。！？；，,;]$", ln.text)
                 and not re.search(r"[。！？；]", ln.text)
                 and not (len(ln.text) >= 24 and ln.width >= width * 0.85))
        prose = (
            bool(re.search(r"[。！？；]", ln.text))
            or bool(_SENTENCE_END_RE.search(ln.text))
            or bool(re.match(r"[，。；：、）」』”’]", ln.text))
            or (ln.height < body_h * 1.12 and (
                len(ln.text) >= 36 or (len(ln.text) >= 22 and ln.width >= width * .80)
                or (not _CHAPTER_RE.match(ln.text) and ln.width >= width * .8 and len(ln.text) >= 12)
            ))
        )
        heading = _toc_hit(ln.text, titles) or large or (ln.kind == "heading" and not prose)
        roles.append("heading" if heading else "body")
    return roles


def _group_column(kept: list[_Line], titles: set[str]) -> list[tuple[str, list[_Line]]]:
    body_h, body_x0, body_x1, line_gap = _page_stats(kept)
    roles = _classify(kept, titles, body_h, body_x1 - body_x0)
    quote_gap = max(line_gap * 1.65, body_h * .9)
    quote_starts: set[int] = set()
    quote_indent = body_x0 + .032
    i = 0
    while i < len(kept):
        if roles[i] != "body" or kept[i].x0 < quote_indent:
            i += 1
            continue
        j = i + 1
        lo = hi = kept[i].x0
        while j < len(kept) and roles[j] == "body" and kept[j].x0 >= quote_indent:
            lo, hi = min(lo, kept[j].x0), max(hi, kept[j].x0)
            gap = kept[j].y0 - kept[j - 1].y1
            if hi - lo > .035 or not -body_h * .45 <= gap <= quote_gap:
                break
            j += 1

        # A normal first line can abut a real inset quote. Peel only the
        # trailing first line, preserving the aligned quote above it.
        end = j
        last = kept[j - 1]
        if (j < len(kept) and roles[j] == "body" and kept[j].x0 <= body_x0 + .016
                and last.x0 <= body_x0 + .075 and last.sublines == 1
                and not _SENTENCE_END_RE.search(last.text)
                and -.45 * body_h <= kept[j].y0 - last.y1 <= quote_gap):
            end -= 1
        count = sum(ln.sublines for ln in kept[i:end])
        short_pair = (end - i == count == 2 and _SENTENCE_END_RE.search(kept[i].text)
                      and kept[i].x1 <= body_x1 - .14)
        introduced = (count == 1 and i > 0 and roles[i - 1] == "body"
                      and re.search(r"[:：]\s*$", kept[i - 1].text)
                      and kept[i].x1 <= body_x1 - .04)
        if (count >= 2 and not short_pair) or introduced:
            quote_starts.add(i)
            roles[i:end] = ["quote"] * (end - i)
        i = j

    # Group consecutive lines into semantic ReflowBlocks.
    groups: list[tuple[str, list[_Line]]] = []
    cur_role = roles[0]
    cur_lines: list[_Line] = [kept[0]]

    for i, (prev_ln, cur_ln, role) in enumerate(zip(kept, kept[1:], roles[1:]), 1):
        gap = cur_ln.y0 - prev_ln.y1
        same_role = role == cur_role
        split = not same_role or role == "entry" or gap < -body_h * .45
        if not split:
            if cur_role == "heading":
                split = gap > max(line_gap * 1.5, body_h * 0.85) or abs(cur_ln.height - prev_ln.height) > body_h * 0.15
            elif cur_role == "footnote":
                split = gap > max(line_gap * 1.4, body_h * 0.75) or bool(_FOOTNOTE_PREFIX_RE.match(cur_ln.text))
            elif cur_role == "quote":
                split = i in quote_starts
            else:
                has_big_gap = gap > max(line_gap * 1.45, body_h * 0.85)
                has_indent = cur_ln.x0 >= body_x0 + 0.024
                short_prev_ended = (
                    prev_ln.sublines == 1
                    and prev_ln.x1 <= body_x1 - 0.14
                    and bool(_SENTENCE_END_RE.search(prev_ln.text))
                )
                multi_block_break = (
                    prev_ln.block_id != cur_ln.block_id
                    and prev_ln.sublines >= 2
                    and cur_ln.sublines >= 2
                    and bool(_SENTENCE_END_RE.search(prev_ln.text))
                )
                split = has_big_gap or has_indent or short_prev_ended or multi_block_break

        if split:
            groups.append((cur_role, cur_lines))
            cur_role = role
            cur_lines = [cur_ln]
        else:
            cur_lines.append(cur_ln)

    groups.append((cur_role, cur_lines))

    return groups


def build_reflow_page(
    page: PageData,
    *,
    chapter_title: str | None = None,
    toc_titles_on_page: set[str] | None = None,
    prev_ended_mid_sentence: bool = False,
    source: str = "native",
    ocr_revision: str | None = None,
) -> tuple[ReflowPage, bool]:
    """Reconstruct semantic reading blocks for one PDF/OCR page without altering source data."""

    titles = {_norm_title(t) for t in (toc_titles_on_page or set()) if _norm_title(t)}
    markers: list[tuple[float, float, str]] = []
    raw = _to_lines(page.blocks, markers) if source != "scan_only" else []
    kept = _clean_lines(raw, titles, markers) if raw else []
    groups: list[tuple[str, list[_Line]]] = []
    columns = reading_columns(kept, 1, lambda ln: ln.box, lambda ln: ln.text)
    for column in columns:
        if column:
            groups.extend(_group_column(_physical_lines(column), titles))

    out_blocks: list[ReflowBlock] = []
    ends_mid_sentence = False
    for idx, (role, grp) in enumerate(groups):
        text = _join_block_lines([ln.text for ln in grp])
        if (role == "heading" and (len(text) > 90 or sum(ln.sublines for ln in grp) > 3)
                and not _toc_hit(text, titles)):
            role = "body"
        kind = "paragraph" if role in ("body", "entry") else role
        continued = (idx == 0 and role == "body" and prev_ended_mid_sentence
                     and grp[0].x0 <= _page_stats(kept)[1] + .016)
        out_blocks.append(
            ReflowBlock(
                block_id=f"p{page.page_num}-r{idx + 1}",
                kind=kind,  # type: ignore[arg-type]
                text=text,
                bbox=_union_bbox(grp),
                level=2 if kind == "heading" else 0,
                continued_from_prev=continued,
                source_block_ids=list(dict.fromkeys(ln.block_id for ln in grp if ln.block_id)),
            )
        )
        if role != "footnote":
            ends_mid_sentence = role in ("body", "quote") and not _SENTENCE_END_RE.search(text)

    # Use the closest physical line, so a marker near the start of a long
    # paragraph cannot drift to the shorter paragraph above it.
    # Use vertical-edge distance to the closest physical line; when a marker sits in
    # the whitespace between two lines, slightly favor the new paragraph below.
    seen: set[str] = set()
    if markers and groups:
        spans = sorted((ln.y0, ln.y1, i) for i, (_, group) in enumerate(groups) for ln in group)
        for y0, y1, marker in sorted(markers, key=lambda item: (item[0] + item[1]) / 2):
            if marker in seen:
                continue
            mid = (y0 + y1) / 2
            overlapping = [s for s in spans if s[0] <= y1 and s[1] >= y0]
            if overlapping:
                _, _, index = min(overlapping, key=lambda s: abs((s[0] + s[1]) / 2 - mid))
            else:
                above = max((s for s in spans if s[1] < y0), key=lambda s: s[1], default=None)
                below = min((s for s in spans if s[0] > y1), key=lambda s: s[0], default=None)
                if above and below:
                    index = below[2] if (below[0] - y1) <= (y0 - above[1]) + 0.005 else above[2]
                else:
                    index = (below or above)[2]  # type: ignore[index]
            out_blocks[index].margin_markers.append(marker)
            seen.add(marker)

    return (
        ReflowPage(
            page_num=page.page_num,
            page_label=page.page_label,
            chapter_title=chapter_title,
            source=source,  # type: ignore[arg-type]
            ocr_revision=ocr_revision,
            blocks=out_blocks,
        ),
        ends_mid_sentence,
    )


def build_epub_reflow_page(
    page: PageData,
    *,
    chapter_title: str | None = None,
) -> ReflowPage:
    """Build deterministic ReflowPage for an already-structured EPUB virtual page."""
    rblocks = [
        ReflowBlock(
            block_id=f"p{page.page_num}-r{idx}",
            kind=(
                "heading"
                if b.kind == "heading"
                else (
                    "footnote"
                    if b.kind == "footnote"
                    else ("quote" if len(b.bbox) == 4 and b.bbox[0] >= 0.14 else "paragraph")
                )
            ),
            text=b.text,
            bbox=b.bbox,
            level=1 if b.kind == "heading" else 0,
            source_block_ids=[b.block_id] if b.block_id else [],
        )
        for idx, b in enumerate(page.blocks, 1)
        if b.kind != "header_footer" and b.text.strip()
    ]
    return ReflowPage(
        page_num=page.page_num,
        page_label=page.page_label,
        chapter_title=chapter_title,
        source="native" if rblocks else "scan_only",
        blocks=rblocks,
    )


def matches_reflow_selection(page: PageData, needle: str) -> bool:
    """Fallback for a folded selection spanning a detached marker or reordered fragments."""
    reflow, _ = build_reflow_page(page)
    return bool(needle) and any(needle in fold_text(block.text) for block in reflow.blocks)
