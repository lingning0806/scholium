"""Matching view only. Never rewrite the bookpack's extracted source text."""
import re

from app.schemas.bookpack import PageData

_LIGATURES = str.maketrans(dict(zip("ﬀﬁﬂﬃﬄﬅﬆ", ("ff", "fi", "fl", "ffi", "ffl", "st", "st"))))
_WRAP = re.compile(r"(?<=[^\W\d_])[-‐\u00ad][ \t]*\n\s*(?=[^\W\d_])")


_HAN = r"[\u3400-\u9fff\uf900-\ufaff\U00020000-\U000323af]"
_HAN_SPACE = re.compile(rf"(?<={_HAN})\s+|\s+(?={_HAN})")


def fold_text(text: str) -> str:
    expanded = text.translate(_LIGATURES)
    joined = _WRAP.sub("", expanded).replace("\u00ad", "")
    return " ".join(_HAN_SPACE.sub("", joined).split())


def _literal(needle: str) -> str:
    left = "" if re.match(_HAN, needle[0]) else r"(?<![A-Za-z0-9_])"
    right = "" if re.match(_HAN, needle[-1]) else r"(?![A-Za-z0-9_])"
    return left + re.escape(needle) + right


def locate_quote(page: PageData, quote: str) -> list[float] | None:
    """Return the first source block of a match, even across block boundaries."""
    needle = fold_text(quote)
    if not needle:
        return None
    blocks = [b for b in page.blocks if b.kind != "header_footer" and b.text.strip()]
    pieces = []
    for i, block in enumerate(blocks):
        text = fold_text(block.text)
        if i + 1 == len(blocks):
            pieces.append(text)
            break
        following = blocks[i + 1]
        boundary = block.text.rstrip()[-2:] + "\n" + following.text.lstrip()[:1]
        # A line ending in a wrapped word can also be the end of a PDF block.
        if block.bbox[2] < following.bbox[0] or following.bbox[2] < block.bbox[0]:
            pieces.append(text + "\0")  # disjoint columns
        elif _WRAP.search(boundary):
            pieces.append(text.removesuffix("-").removesuffix("‐"))
        else:
            pieces.append(text if _HAN_SPACE.search(boundary) else text + " ")
    match = re.search(_literal(needle), "".join(pieces))
    if match:
        end = 0
        for block, piece in zip(blocks, pieces):
            end += len(piece)
            if match.start() < end:
                return block.bbox
    return None


def page_edge(page: PageData, *, tail: bool) -> str:
    """Keep page furniture out of a continuous body quotation."""
    blocks = [b.text.strip() for b in page.blocks
              if b.kind not in ("header_footer", "footnote") and b.text.strip()]
    return "\n".join(blocks[-4:] if tail else blocks[:4])


def split_quote(left: str, right: str, quote: str) -> tuple[str, str] | None:
    """Only join an actual suffix and prefix; never search arbitrary page pairs."""
    a, b, needle = fold_text(left), fold_text(right), fold_text(quote)
    if not a or not b or not needle or len(needle) > 512:
        return None
    wrapped = bool(_WRAP.search(a[-2:] + "\n" + b[:1]))
    joiner = "" if wrapped or _HAN_SPACE.search(a[-1] + "\n" + b[0]) else " "
    tail = a[:-1] if wrapped else a
    boundary = len(tail)
    joined = tail + joiner + b
    match = re.compile(_literal(needle)).search(joined, max(0, boundary - len(needle) + 1))
    if not match or match.start() >= boundary or match.end() <= boundary + len(joiner):
        return None
    return a[match.start():], joined[boundary + len(joiner):match.end()]


def adjacent_quote(page: PageData, following: PageData | None, quote: str) -> tuple[str, str] | None:
    if following is None or following.page_num != page.page_num + 1:
        return None
    return split_quote(page_edge(page, tail=True), page_edge(following, tail=False), quote)
