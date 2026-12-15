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
    if len(left) < 2 or len(right) < 2 or len(spans) > 2:
        return [items]

    # Repeated superscript splits, page numbers and marginalia are not columns.
    l_body = [box(it) for it in left if box(it)[2] - box(it)[0] >= .14 * width]
    r_body = [box(it) for it in right if box(it)[2] - box(it)[0] >= .14 * width]
    if not l_body or not r_body or min(b[0] for b in r_body) - max(b[2] for b in l_body) < .01 * width:
        return [items]
    top = min(b[1] for b in l_body + r_body)
    before = [it for it in spans if box(it)[1] < top]
    after = [it for it in spans if box(it)[1] >= top]
    return [col for col in (before, left, right, after) if col]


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
