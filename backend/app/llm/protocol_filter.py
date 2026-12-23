"""Streaming and post-hoc sanitizer for leaked LLM tool-call protocol tags.

Protects reader UI and stored chat logs from DeepSeek / OpenAI-compatible
internal markers (e.g. `<｜DSML｜function_calls>`, `<｜tool▁calls▁begin｜>`,
`<function_calls>`, `<tool_call>`, `<invoke>`) across arbitrary SSE chunk
boundaries and truncated final turns, without touching normal prose such as
`x < y` or `<Sein und Zeit>`.
"""
from __future__ import annotations

import re

# Normalize full-width pipe and DeepSeek sentencepiece space for prefix checks.
_NORM_TABLE = str.maketrans({"\uff5c": "|", "\u2581": "_"})

# Paired block openers -> paired closer regex (case-insensitive).
_BLOCK_PATTERNS: list[tuple[re.Pattern[str], re.Pattern[str]]] = [
    (
        re.compile(r"<[｜|]DSML[｜|]function_calls\b[^>]*>", re.IGNORECASE),
        re.compile(r"</[｜|]DSML[｜|]function_calls\s*>", re.IGNORECASE),
    ),
    (
        re.compile(r"<[｜|]DSML[｜|]invoke\b[^>]*>", re.IGNORECASE),
        re.compile(r"</[｜|]DSML[｜|]invoke\s*>", re.IGNORECASE),
    ),
    (
        re.compile(r"<[｜|]tool[\u2581_]calls[\u2581_]begin[｜|]>", re.IGNORECASE),
        re.compile(r"<[｜|]tool[\u2581_]calls[\u2581_]end[｜|]>", re.IGNORECASE),
    ),
    (
        re.compile(r"<[｜|]tool[\u2581_]call[\u2581_]begin[｜|]>", re.IGNORECASE),
        re.compile(r"<[｜|]tool[\u2581_]call[\u2581_]end[｜|]>", re.IGNORECASE),
    ),
    (
        re.compile(r"<function_calls\b[^>]*>", re.IGNORECASE),
        re.compile(r"</function_calls\s*>", re.IGNORECASE),
    ),
    (
        re.compile(r"<tool_calls\b[^>]*>", re.IGNORECASE),
        re.compile(r"</tool_calls\s*>", re.IGNORECASE),
    ),
    (
        re.compile(r"<tool_call\b[^>]*>", re.IGNORECASE),
        re.compile(r"</tool_call\s*>", re.IGNORECASE),
    ),
    (
        re.compile(r"<invoke\b[^>]*>", re.IGNORECASE),
        re.compile(r"</invoke\s*>", re.IGNORECASE),
    ),
]

# Standalone leaked tags that should be removed even without a paired closer.
_STANDALONE_TAG_RE = re.compile(
    r"(?:"
    r"</?[｜|]DSML[｜|][^>]*>"
    r"|<[｜|]tool[\u2581_][a-z_\u2581]+[｜|]>"
    r"|</(?:function_calls|tool_calls|tool_call|invoke)\s*>"
    r")",
    re.IGNORECASE,
)

# Full-string prefixes used solely to decide whether a trailing `<...` buffer
# might still turn into one of the protocol tags once more SSE chunks arrive.
_CANDIDATE_PREFIXES: tuple[str, ...] = (
    "<|dsml|",
    "</|dsml|",
    "<|tool_",
    "<function_calls",
    "</function_calls",
    "<tool_calls",
    "</tool_calls",
    "<tool_call",
    "</tool_call",
    "<invoke",
    "</invoke",
)

# Incomplete tags that are unambiguously leaked protocol markers on EOF.
_TRUNCATED_LEAK_RE = re.compile(
    r"<(?:/?[｜|]DSML[｜|]|[｜|]tool[\u2581_]|/?(?:function_calls|tool_calls|tool_call|invoke)(?:\b|>|$))",
    re.IGNORECASE,
)

# After a prefix matches one of the XML tags below, only accept a tag boundary.
_XML_TAG_NAMES = (
    "<function_calls",
    "</function_calls",
    "<tool_calls",
    "</tool_calls",
    "<tool_call",
    "</tool_call",
    "<invoke",
    "</invoke",
)

_EXCESS_NEWLINES_RE = re.compile(r"\n{3,}")


def _could_be_protocol_tag(buf: str) -> bool:
    """Return True if `buf` (starting with `<`) might complete a protocol tag."""
    if not buf or buf[0] != "<":
        return False
    norm = buf.translate(_NORM_TABLE).lower()
    if len(norm) > 256:
        # Unclosed tags longer than 256 chars are still buffered if they clearly
        # started with a protocol opener (e.g. a very long attribute list).
        return any(norm.startswith(p) for p in ("<|dsml|", "</|dsml|", "<|tool_")) or any(
            norm.startswith(p) and (len(norm) == len(p) or norm[len(p)] in " \t\r\n/>")
            for p in _XML_TAG_NAMES
        )

    for pref in _CANDIDATE_PREFIXES:
        if len(norm) <= len(pref):
            if pref.startswith(norm):
                return True
        elif norm.startswith(pref):
            if pref in _XML_TAG_NAMES:
                next_ch = norm[len(pref)]
                if next_ch in " \t\r\n/>":
                    return True
            else:
                return True
    return False


def _match_opener(buf: str) -> tuple[int, re.Pattern[str] | None] | None:
    """Match a complete block opener or standalone tag at the start of `buf`.

    Returns `(end_index, closer_regex)` for a block opener, `(end_index, None)`
    for a standalone leaked tag, or `None` if no complete tag matches at index 0.
    """
    for open_re, close_re in _BLOCK_PATTERNS:
        m = open_re.match(buf)
        if m:
            return m.end(), close_re
    m = _STANDALONE_TAG_RE.match(buf)
    if m:
        return m.end(), None
    return None


class ProtocolTagStreamFilter:
    """Stateful streaming filter that strips leaked tool-call protocol markup."""

    def __init__(self) -> None:
        self._buf = ""
        self._inside_closer: re.Pattern[str] | None = None
        self._had_leak = False
        self._trailing_newlines = 0
        self._just_stripped = False

    @property
    def had_leak(self) -> bool:
        return self._had_leak

    def _emit(self, text: str) -> str:
        if not text:
            return ""
        out_parts: list[str] = []
        if self._just_stripped and self._trailing_newlines >= 2:
            # Collapse excess newlines across the gap created by stripping a block.
            stripped_leading = text.lstrip("\n")
            if not stripped_leading:
                return ""
            if len(stripped_leading) != len(text):
                text = stripped_leading
        elif self._just_stripped and self._trailing_newlines > 0:
            max_keep = max(0, 2 - self._trailing_newlines)
            lead_nl = len(text) - len(text.lstrip("\n"))
            if lead_nl > max_keep:
                text = "\n" * max_keep + text[lead_nl:]
        self._just_stripped = False

        if "\n\n\n" in text:
            text = _EXCESS_NEWLINES_RE.sub("\n\n", text)

        out_parts.append(text)
        joined = "".join(out_parts)
        if joined:
            if joined.endswith("\n"):
                nl_count = len(joined) - len(joined.rstrip("\n"))
                if nl_count == len(joined):
                    self._trailing_newlines += nl_count
                else:
                    self._trailing_newlines = nl_count
            else:
                self._trailing_newlines = 0
        return joined

    def feed(self, delta: str) -> str:
        if not delta:
            return ""
        self._buf += delta
        out: list[str] = []

        while self._buf:
            if self._inside_closer is not None:
                m = self._inside_closer.search(self._buf)
                if m:
                    self._buf = self._buf[m.end() :]
                    self._inside_closer = None
                    self._just_stripped = True
                    continue
                # Keep only a small tail in case the closer tag spans chunks.
                if len(self._buf) > 96:
                    self._buf = self._buf[-96:]
                break

            lt = self._buf.find("<")
            if lt < 0:
                emitted = self._emit(self._buf)
                if emitted:
                    out.append(emitted)
                self._buf = ""
                break

            if lt > 0:
                emitted = self._emit(self._buf[:lt])
                if emitted:
                    out.append(emitted)
                self._buf = self._buf[lt:]

            matched = _match_opener(self._buf)
            if matched is not None:
                end_idx, closer = matched
                self._had_leak = True
                self._buf = self._buf[end_idx:]
                self._just_stripped = True
                if closer is not None:
                    self._inside_closer = closer
                continue

            # If a `>` already exists and nothing matched above, this `<...>`
            # is ordinary text (e.g. `<Sein und Zeit>` or `a < b > c`).
            gt = self._buf.find(">")
            if gt >= 0:
                # Emit up to and including `<` only if the span is not a protocol
                # opener; otherwise emit through the next `<` search step.
                if not _could_be_protocol_tag(self._buf[: gt + 1]):
                    emitted = self._emit(self._buf[:1])
                    if emitted:
                        out.append(emitted)
                    self._buf = self._buf[1:]
                    continue
                # Complete angle-bracket token matched no protocol opener.
                emitted = self._emit(self._buf[: gt + 1])
                if emitted:
                    out.append(emitted)
                self._buf = self._buf[gt + 1 :]
                continue

            # No `>` yet: buffer only while the tail can still become a protocol tag.
            if _could_be_protocol_tag(self._buf):
                break

            emitted = self._emit(self._buf[:1])
            if emitted:
                out.append(emitted)
            self._buf = self._buf[1:]

        return "".join(out)

    def flush(self) -> str:
        if self._inside_closer is not None:
            self._buf = ""
            self._inside_closer = None
            self._had_leak = True
            self._just_stripped = True
            return ""
        if not self._buf:
            return ""
        matched = _match_opener(self._buf)
        if matched is not None or _TRUNCATED_LEAK_RE.match(self._buf):
            self._buf = ""
            self._had_leak = True
            self._just_stripped = True
            return ""
        tail = self._emit(self._buf)
        self._buf = ""
        return tail


def strip_protocol_tags(text: str) -> str:
    """Remove any leaked tool-call protocol markup from a complete text string."""
    if not text:
        return ""
    flt = ProtocolTagStreamFilter()
    cleaned = flt.feed(text) + flt.flush()
    if flt.had_leak:
        cleaned = _EXCESS_NEWLINES_RE.sub("\n\n", cleaned).strip()
    return cleaned
