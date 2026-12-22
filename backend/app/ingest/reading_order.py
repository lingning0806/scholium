"""Shared reading order for raw PDF coordinates and normalized bookpack blocks."""
from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import TypeVar

T = TypeVar("T")
Box = Sequence[float]
DOT_LEADER = re.compile(r"(?:\.\s*){4,}|…{3,}")


def reading_columns(
    items: list[T], width: float, box: Callable[[T], Box], text: Callable[[T], str],
) -> list[list[T]]:
    """Keep column boundaries explicit so later line joins cannot cross a gutter."""
    if width <= 0 or len(items) < 4 or any(DOT_LEADER.search(text(it)) for it in items):
        return [items]
    left, right, spans = [], [], []
    for item in items:
        x0, _, x1, _ = box(item)
        # The midpoint tolerances overlap. Assign narrow central fragments only once.
        if x1 <= width * .54 and x0 + x1 < width:
            left.append(item)
        elif x0 >= width * .46:
            right.append(item)
        else:
            spans.append(item)
    if len(left) < 2 or len(right) < 2:
        return [items]

    def _valid_pair(l_items: list[T], r_items: list[T], *, min_body: int) -> bool:
        if len(l_items) < 2 or len(r_items) < 2:
            return False
        # Repeated superscript splits, page numbers and marginalia are not columns.
        lb = [box(it) for it in l_items if box(it)[2] - box(it)[0] >= .14 * width]
        rb = [box(it) for it in r_items if box(it)[2] - box(it)[0] >= .14 * width]
        if len(lb) < min_body or len(rb) < min_body:
            return False
        if min(b[0] for b in rb) - max(b[2] for b in lb) < .01 * width:
            return False
        if min_body >= 2:
            overlap_y = min(max(b[3] for b in lb), max(b[3] for b in rb)) - max(
                min(b[1] for b in lb), min(b[1] for b in rb)
            )
            if overlap_y <= 0:
                return False
        return True

    if not spans:
        return [left, right] if _valid_pair(left, right, min_body=1) else [items]

    # Merge overlapping spanning y-intervals so multi-line abstracts form ordered single-column bands.
    span_bands: list[tuple[float, float, list[T]]] = []
    for it in sorted(spans, key=lambda s: (box(s)[1], box(s)[3])):
        _, y0, _, y1 = box(it)
        if span_bands and y0 <= span_bands[-1][1]:
            by0, by1, members = span_bands[-1]
            members.append(it)
            span_bands[-1] = (by0, max(by1, y1), members)
        else:
            span_bands.append((y0, y1, [it]))

    n_bands = len(span_bands)
    open_l: list[list[T]] = [[] for _ in range(n_bands + 1)]
    open_r: list[list[T]] = [[] for _ in range(n_bands + 1)]
    band_extras: list[list[T]] = [[] for _ in range(n_bands)]

    for bucket, target in ((left, open_l), (right, open_r)):
        for it in bucket:
            _, y0, _, y1 = box(it)
            ym = (y0 + y1) / 2
            placed = False
            for bi, (by0, by1, _) in enumerate(span_bands):
                if ym < by0:
                    target[bi].append(it)
                    placed = True
                    break
                if by0 <= ym <= by1:
                    band_extras[bi].append(it)
                    placed = True
                    break
            if not placed:
                target[n_bands].append(it)

    min_body = 1 if len(spans) <= 2 else 2
    out_cols: list[list[T]] = []
    pending_single: list[T] = []
    found_two_col = False

    for bi in range(n_bands + 1):
        if _valid_pair(open_l[bi], open_r[bi], min_body=min_body):
            found_two_col = True
            if pending_single:
                out_cols.append(sorted(pending_single, key=lambda it: (box(it)[1], box(it)[0])))
                pending_single = []
            out_cols.append(open_l[bi])
            out_cols.append(open_r[bi])
        else:
            pending_single.extend(open_l[bi])
            pending_single.extend(open_r[bi])
        if bi < n_bands:
            pending_single.extend(span_bands[bi][2])
            pending_single.extend(band_extras[bi])

    if not found_two_col:
        return [items]
    if pending_single:
        out_cols.append(sorted(pending_single, key=lambda it: (box(it)[1], box(it)[0])))
    return [col for col in out_cols if col]


def line_bands(items: list[T], box: Callable[[T], Box], width: float) -> list[list[T]]:
    """Anchor each band to its first block to avoid chaining into the next line."""
    bands: list[list[T]] = []
    anchor = None
    for item in sorted(items, key=lambda it: (box(it)[1], box(it)[0])):
        rect = box(item)
        if anchor is not None:
            h = min(anchor[3] - anchor[1], rect[3] - rect[1])
            overlap_y = min(anchor[3], rect[3]) - max(anchor[1], rect[1])
            overlap_x = min(anchor[2], rect[2]) - max(anchor[0], rect[0])
            if h > 0 and overlap_y >= .55 * h and overlap_x <= .03 * width:
                bands[-1].append(item)
                continue
        bands.append([item])
        anchor = rect
    for band in bands:
        band.sort(key=lambda it: box(it)[0])
    return bands
