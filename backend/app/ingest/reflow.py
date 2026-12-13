"""Read-only geometric semantic reflow builder for text-layer and OCR PDF pages."""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass

from app.schemas.bookpack import PageBlock, PageData, ReflowBlock, ReflowPage

_CJK_OR_PUNCT_RE = re.compile(
    r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af，。！？；：、（）「」『』〔〕【】《》“”‘’—…·]"
)
_SENTENCE_END_RE = re.compile(r"[。！？.!?…]+(?:[」』”’）)\]]+)?\s*$")
_ASCII_HYPHEN_END_RE = re.compile(r"[A-Za-z]-$")
_ASCII_WORD_START_RE = re.compile(r"^[A-Za-z]")
_FOOTNOTE_PREFIX_RE = re.compile(
    r"^(?:[\*\u2020\u2021]|〔\d+〕|\[\d+\]|\(\d+\)|\d{1,3}[.、\s])"
)
_PAGE_NUMBER_ONLY_RE = re.compile(r"^(?:-?\s*\d{1,4}\s*-?|[ivxlcdm]+)$", re.IGNORECASE)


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


def _join_block_lines(raw_text: str) -> tuple[str, int]:
    parts = [" ".join(part.split()) for part in raw_text.splitlines()]
    non_empty = [p for p in parts if p]
    if not non_empty:
        return "", 0
    merged = non_empty[0]
    for nxt in non_empty[1:]:
        merged = _join_lines(merged, nxt)
    return merged, len(non_empty)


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
    body_h = statistics.median(ln.height for ln in main)
    wide = [ln for ln in main if ln.width >= 0.28 and len(ln.text) >= 8] or main
    body_x0 = _percentile([ln.x0 for ln in wide], 0.15)
    body_x1 = _percentile([ln.x1 for ln in wide], 0.85)
    gaps = [
        main[i + 1].y0 - main[i].y1
        for i in range(len(main) - 1)
        if 0 <= (main[i + 1].y0 - main[i].y1) < body_h * 1.5
    ]
    line_gap = statistics.median(gaps) if gaps else body_h * 0.5
    return body_h, body_x0, body_x1, line_gap


def _to_lines(blocks: list[PageBlock]) -> list[_Line]:
    raw: list[_Line] = []
    for blk in blocks:
        txt, count = _join_block_lines(blk.text)
        if not txt or len(blk.bbox) < 4:
            continue
        x0, y0, x1, y1 = (float(v) for v in blk.bbox[:4])
        raw.append(_Line(blk.block_id, blk.kind, txt, x0, y0, x1, y1, sublines=max(1, count)))
    return raw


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
    if source == "scan_only" or not page.blocks:
        return (
            ReflowPage(
                page_num=page.page_num,
                page_label=page.page_label,
                chapter_title=chapter_title,
                source=source if source in ("native", "ocr_reviewed", "ocr_machine", "scan_only") else "native",
                ocr_revision=ocr_revision,
                blocks=[],
            ),
            False,
        )

    lines = _to_lines(page.blocks)
    if not lines:
        return (
            ReflowPage(
                page_num=page.page_num,
                page_label=page.page_label,
                chapter_title=chapter_title,
                source=source,  # type: ignore[arg-type]
                ocr_revision=ocr_revision,
                blocks=[],
            ),
            False,
        )

    body_h, body_x0, body_x1, line_gap = _page_stats(lines)
    toc_norm = {_norm_title(t) for t in (toc_titles_on_page or set()) if _norm_title(t)}

    # 1) Filter running headers and footers / page numbers.
    kept: list[_Line] = []
    for idx, ln in enumerate(lines):
        if ln.kind == "header_footer":
            continue
        if ln.y1 <= 0.085 and idx == 0 and len(ln.text) <= 45 and ln.height <= body_h * 1.1:
            continue
        if ln.y1 <= 0.065 and len(ln.text) <= 32 and ln.height <= body_h * 1.08:
            continue
        if ln.y0 >= 0.905 and (_PAGE_NUMBER_ONLY_RE.match(ln.text) or (len(ln.text) <= 28 and ln.height <= body_h * 1.05)):
            continue
        kept.append(ln)

    if not kept:
        return (
            ReflowPage(
                page_num=page.page_num,
                page_label=page.page_label,
                chapter_title=chapter_title,
                source=source,  # type: ignore[arg-type]
                ocr_revision=ocr_revision,
                blocks=[],
            ),
            False,
        )

    # 2) Tag candidate semantic roles line-by-line.
    roles: list[str] = []
    in_footnote_zone = False
    for ln in kept:
        norm = _norm_title(ln.text)
        if ln.kind == "footnote" or (
            ln.y0 >= 0.72
            and (
                (ln.height <= body_h * 0.88 and (_FOOTNOTE_PREFIX_RE.match(ln.text) or in_footnote_zone))
                or (in_footnote_zone and ln.height <= body_h * 0.9)
            )
        ):
            in_footnote_zone = True
            roles.append("footnote")
            continue
        in_footnote_zone = False

        is_toc_hit = bool(norm and any(norm == t or (len(norm) >= 4 and norm in t) for t in toc_norm))
        is_large_heading = (
            ln.height >= body_h * 1.18
            and ln.sublines <= 2
            and len(ln.text) <= 80
            and not re.search(r"[。！？；，,;]$", ln.text)
        )
        if ln.kind == "heading" or is_toc_hit or is_large_heading:
            roles.append("heading")
        else:
            roles.append("body")

    # Detect block quotes: >= 2 indented physical lines (either multi-line indented block or consecutive indented blocks),
    # or a colon-introduced both-side inset line.
    quote_indent = body_x0 + 0.032
    i = 0
    while i < len(kept):
        if roles[i] != "body" or kept[i].x0 < quote_indent:
            i += 1
            continue
        j = i
        while j < len(kept) and roles[j] == "body" and kept[j].x0 >= quote_indent:
            if j > i:
                gap = kept[j].y0 - kept[j - 1].y1
                if gap > max(line_gap * 1.65, body_h * 0.9):
                    break
            j += 1
        run_len = j - i
        total_sublines = sum(kept[k].sublines for k in range(i, j))
        if total_sublines >= 2:
            # Guard against 2 consecutive single-line first-line-indented short paragraphs.
            looks_like_two_short_paras = (
                run_len == 2
                and total_sublines == 2
                and _SENTENCE_END_RE.search(kept[i].text)
                and kept[i].x1 <= body_x1 - 0.14
            )
            if not looks_like_two_short_paras:
                for k in range(i, j):
                    roles[k] = "quote"
        elif (
            run_len == 1
            and i > 0
            and roles[i - 1] == "body"
            and re.search(r"[:：]\s*$", kept[i - 1].text)
            and kept[i].x1 <= body_x1 - 0.04
        ):
            roles[i] = "quote"
        i = max(i + 1, j)

    # 3) Group consecutive lines into semantic ReflowBlocks.
    groups: list[tuple[str, list[_Line]]] = []
    cur_role = roles[0]
    cur_lines: list[_Line] = [kept[0]]

    for prev_ln, cur_ln, role in zip(kept, kept[1:], roles[1:]):
        gap = cur_ln.y0 - prev_ln.y1
        same_role = role == cur_role
        split = not same_role
        if not split:
            if cur_role == "heading":
                split = gap > max(line_gap * 1.5, body_h * 0.85) or abs(cur_ln.height - prev_ln.height) > body_h * 0.15
            elif cur_role == "footnote":
                split = gap > max(line_gap * 1.4, body_h * 0.75) or bool(_FOOTNOTE_PREFIX_RE.match(cur_ln.text))
            elif cur_role == "quote":
                split = gap > max(line_gap * 1.65, body_h * 0.9)
            else:
                has_big_gap = gap > max(line_gap * 1.45, body_h * 0.85)
                has_indent = cur_ln.x0 >= body_x0 + 0.024
                short_prev_ended = (
                    prev_ln.sublines == 1
                    and prev_ln.x1 <= body_x1 - 0.14
                    and bool(_SENTENCE_END_RE.search(prev_ln.text))
                )
                split = has_big_gap or has_indent or short_prev_ended

        if split:
            groups.append((cur_role, cur_lines))
            cur_role = role
            cur_lines = [cur_ln]
        else:
            cur_lines.append(cur_ln)

    groups.append((cur_role, cur_lines))

    has_any_indented_para = any(
        role == "body" and grp[0].x0 >= body_x0 + 0.024 for role, grp in groups
    )

    out_blocks: list[ReflowBlock] = []
    for idx, (role, grp) in enumerate(groups):
        text = grp[0].text
        for nxt in grp[1:]:
            text = _join_lines(text, nxt.text)
        kind = "paragraph" if role == "body" else role
        continued = False
        if idx == 0 and kind == "paragraph":
            first_flush = grp[0].x0 <= body_x0 + 0.016
            if first_flush and (prev_ended_mid_sentence or has_any_indented_para):
                continued = True
        level = 2 if kind == "heading" else 0
        out_blocks.append(
            ReflowBlock(
                block_id=f"p{page.page_num}-r{idx + 1}",
                kind=kind,  # type: ignore[arg-type]
                text=text,
                bbox=_union_bbox(grp),
                level=level,
                continued_from_prev=continued,
            )
        )

    last_para = next((b for b in reversed(out_blocks) if b.kind in ("paragraph", "quote")), None)
    ends_mid_sentence = bool(last_para and not _SENTENCE_END_RE.search(last_para.text))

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
