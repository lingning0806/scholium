"""Disposable, versioned PDF locators. Never save upgraded views as source documents."""
from __future__ import annotations

from functools import cached_property
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from app.pipelines.ocr_book import mark_prelude, mark_refs, materialize_ocr_pages, reading_copy
from app.pipelines.ocr_reading import ocr_citations, transcript
from app.pipelines.page_ocr import read_cached
from app.pipelines.verifier import EditionVerificationContext, reverify_entry, verify_qa_citations
from app.schemas.bookpack import EvidenceTier, PagesDocument
from app.schemas.prelude import PreludeBundle
from app.schemas.qa import CitationRef, QaMessage, QaThread
from app.storage.pack_store import PackStore, atomic_write_json, default_short_label, is_placeholder

VERSION = 2


class _Locations(BaseModel):
    mentioned_pages: list[int]
    page_bboxes: dict[int, list[float]]
    page_segments: dict[int, tuple[str, str]]
    evidence_tier: EvidenceTier


class _Cache(BaseModel):
    version: int
    source: tuple[int, int, int]
    prelude: dict[str, _Locations] = Field(default_factory=dict)
    answers: dict[str, list[CitationRef]] = Field(default_factory=dict)


def _scope(message: QaMessage) -> set[int]:
    if message.citation_pages is not None:
        return set(message.citation_pages)
    # Older L0 contexts included the focus page and its two neighbours.
    # Without a manifest, trust only the recorded positive page checks.
    allowed = {c.page_num for c in message.citations if c.verified}
    allowed.update(c.page_num + 1 for c in message.citations if c.verified and c.segments)
    ctx = message.context_manifest
    if ctx:
        allowed.update(ctx.recalled_pages)
        allowed.update((ctx.focus_page - 1, ctx.focus_page, ctx.focus_page + 1))
    return allowed


def _answer_refs(
    message: QaMessage,
    pages: PagesDocument,
    store: PackStore | None = None,
    book_id: str | None = None,
) -> list[CitationRef]:
    ctx = message.context_manifest
    active_ed = (ctx.active_edition_id if ctx and ctx.active_edition_id else None) or "primary"
    has_edition_meta = bool(
        message.citation_edition_pages
        or active_ed != "primary"
        or (ctx and ctx.parallel_edition_id)
        or any(c.edition_id for c in message.citations)
    )
    edition_contexts: dict[str, EditionVerificationContext] | None = None
    active_pages = pages
    allowed: set[int] | set[tuple[str, int]] = _scope(message)

    if has_edition_meta and store is not None and book_id is not None:
        try:
            manifest = store.get_manifest(book_id)
            edition_contexts = {}
            p_pages_eff, p_ocr_sources = materialize_ocr_pages(
                store.ocr_root(book_id, "primary"),
                manifest.primary_doc,
                pages,
                include_low=True,
            )
            edition_contexts["primary"] = EditionVerificationContext(
                edition_id="primary",
                short_label=default_short_label(manifest.primary_doc.language),
                pages_doc=p_pages_eff,
                ocr_sources=p_ocr_sources,
            )
            for ed in manifest.editions:
                try:
                    ed_pages = store.get_pages(book_id, slot=ed.edition_id)
                    ed_pages_eff, ed_ocr_sources = materialize_ocr_pages(
                        store.ocr_root(book_id, ed.edition_id),
                        ed.doc,
                        ed_pages,
                        include_low=True,
                    )
                    ed_align = store.get_edition_alignment(book_id, ed.edition_id)
                    edition_contexts[ed.edition_id] = EditionVerificationContext(
                        edition_id=ed.edition_id,
                        short_label=ed.short_label,
                        pages_doc=ed_pages_eff,
                        page_label_map=ed_align.page_label_map,
                        ocr_sources=ed_ocr_sources,
                    )
                except (OSError, ValueError):
                    continue
            if active_ed != "primary" and active_ed in edition_contexts:
                active_pages = edition_contexts[active_ed].pages_doc
            if message.citation_edition_pages is not None:
                allowed = {
                    (ed_id, pg)
                    for ed_id, pg_list in message.citation_edition_pages.items()
                    for pg in pg_list
                }
            else:
                legacy_scope = {(active_ed, pg) for pg in _scope(message)}
                for c in message.citations:
                    if c.verified:
                        ed_id = c.edition_id or active_ed
                        legacy_scope.add((ed_id, c.page_num))
                        if c.segments:
                            legacy_scope.add((ed_id, c.page_num + 1))
                allowed = legacy_scope
        except (OSError, ValueError):
            edition_contexts = None

    _, refs = verify_qa_citations(
        message.content,
        active_pages,
        allowed,
        edition_contexts=edition_contexts,
        primary_edition_id=active_ed,
    )
    # A previous client may have saved a footer citation without an inline
    # anchor. A snippet alone is not evidence of a direct quotation.
    anchored = {(c.edition_id or active_ed, c.page_num, c.requested_quote) for c in refs}
    inline_pages = {(c.edition_id or active_ed, c.page_num) for c in refs}
    for old in message.citations:
        old_ed = old.edition_id or active_ed
        quote = old.requested_quote or old.phrase
        if (old_ed, old.page_num, quote) in anchored or (not quote and (old_ed, old.page_num) in inline_pages):
            continue
        anchored.add((old_ed, old.page_num, quote))
        if old.edition_short_label:
            lbl = old.printed_page_label or str(old.page_num)
            anchor = f"[[ed:{old.edition_short_label}:{lbl}]]"
        else:
            anchor = f"[[p:{old.page_num}]]"
        _, extra = verify_qa_citations(
            f"「{quote}」{anchor}" if quote else anchor,
            active_pages,
            allowed,
            edition_contexts=edition_contexts,
            primary_edition_id=active_ed,
        )
        refs.extend(extra)
    return refs


def _infer_active_edition(msg: QaMessage) -> str:
    ctx = msg.context_manifest
    if ctx and ctx.active_edition_id:
        return ctx.active_edition_id
    if msg.citation_edition_pages:
        non_primary = [k for k in msg.citation_edition_pages if k and k != "primary"]
        if len(non_primary) == 1 and "primary" not in msg.citation_edition_pages:
            return non_primary[0]
    cited_eds = {c.edition_id for c in msg.citations if c.edition_id}
    if len(cited_eds) == 1:
        only = next(iter(cited_eds))
        if only:
            return only
    return "primary"


def _uses_edition_cache_bypass(msg: QaMessage, active_ed: str) -> bool:
    ctx = msg.context_manifest
    if active_ed != "primary":
        return True
    if ctx and ctx.parallel_edition_id:
        return True
    if msg.citation_edition_pages and any(k != "primary" for k in msg.citation_edition_pages):
        return True
    if "[[ed:" in msg.content:
        return True
    return any(
        r.tier in (EvidenceTier.OCR, EvidenceTier.REVIEWED)
        or (r.edition_id is not None and r.edition_id != "primary")
        for r in msg.citations
    )


class CitationIndex:
    def __init__(self, store: PackStore, book_id: str, *, force: bool = False):
        self.store = store
        self.book_id = book_id
        self.force = force
        self.root = store.pack_dir(book_id)
        # PackStore replaces pages.json atomically, even on same-size reparses.
        stat = (self.root / "primary/pages.json").stat()
        self.source = (stat.st_ino, stat.st_size, stat.st_mtime_ns)

    @cached_property
    def pages(self) -> PagesDocument:
        return self.store.get_pages(self.book_id)

    def _cache(self, kind: Literal["prelude", "qa"]) -> _Cache:
        path = self.root / "workspace" / f"{kind}_locations.json"
        if not self.force:
            try:
                if not path.is_file() or is_placeholder(path.stat()):
                    return _Cache(version=VERSION, source=self.source)
                cache = _Cache.model_validate_json(path.read_bytes())
                if cache.version == VERSION and cache.source == self.source:
                    return cache
            except (OSError, ValidationError):
                pass
        return _Cache(version=VERSION, source=self.source)

    @staticmethod
    def forget_history(store: PackStore, book_id: str) -> None:
        # The disposable index may include snippets from a deleted conversation.
        path = store.pack_dir(book_id) / "workspace/qa_locations.json"
        path.unlink(missing_ok=True)

    def _save(self, kind: Literal["prelude", "qa"], cache: _Cache):
        try:
            atomic_write_json(self.root / "workspace" / f"{kind}_locations.json", cache)
        except OSError:
            # Read-only packs can still display freshly verified positions.
            if self.force:
                raise

    def prelude(self, bundle: PreludeBundle) -> PreludeBundle:
        cache = self._cache("prelude")
        sources = bundle.ocr_sources
        if sources:
            doc = self.store.get_manifest(self.book_id).primary_doc
            pages, current_sources = reading_copy(self.root, doc, self.pages, sources)
            bundle.stale_ocr = sorted(sources.keys() - current_sources.keys())
            # Never reuse native-only positions for a different OCR revision.
            page_map = {p.page_num: p for p in pages.pages}
            bundle.citations = [reverify_entry(entry, page_map) for entry in bundle.citations]
            mark_prelude(bundle.chapter_briefs, bundle.glossary, bundle.citations, sources)
            chapters = [part for brief in bundle.chapter_briefs
                        for part in (brief.core_thesis, *brief.argument_steps)]
            essays = "\n\n".join((bundle.reading_map_md, bundle.context_memo_md, *chapters))
            _, refs = verify_qa_citations(essays, pages)
            mark_refs(refs, sources)
            bundle.inline_citations = [r for r in refs if r.requested_quote]
            if self.force:
                self._save("prelude", _Cache(version=VERSION, source=self.source))
            return bundle
        result = []
        current = {}
        page_map = None
        for entry in bundle.citations:
            key = sha256(entry.model_dump_json().encode()).hexdigest()
            location = cache.prelude.get(key)
            if location is None:
                if page_map is None:
                    page_map = {p.page_num: p for p in self.pages.pages}
                checked = reverify_entry(entry, page_map)
                location = _Locations.model_validate(checked, from_attributes=True)
            current[key] = location
            result.append(entry.model_copy(update=location.model_dump()))
        # Quoted passages in the two essays are independent of the edition index.
        chapters = [part for brief in bundle.chapter_briefs
                    for part in (brief.core_thesis, *brief.argument_steps)]
        essays = "\n\n".join((bundle.reading_map_md, bundle.context_memo_md, *chapters))
        inline = {}
        if essays.strip():
            key = sha256(essays.encode()).hexdigest()
            refs = cache.answers.get(key)
            if refs is None:
                _, checked_refs = verify_qa_citations(essays, self.pages)
                refs = [ref for ref in checked_refs if ref.requested_quote]
            inline[key] = refs
            bundle.inline_citations = refs
        if current != cache.prelude or inline != cache.answers or self.force:
            cache.prelude = current
            cache.answers = inline
            self._save("prelude", cache)
        bundle.citations = result
        return bundle

    def history(self, threads: list[QaThread]) -> list[QaThread]:
        # Only call on freshly loaded response objects, never a writer's thread list.
        cache = self._cache("qa")
        current = {}
        # OCR sidecars change independently of pages.json. Read once per page
        # per request, outside the disposable native-text location cache.
        scans: dict[tuple[str, int], tuple[str, PagesDocument, str] | None] = {}
        manifest_obj = None
        for thread in threads:
            for msg in thread.messages:
                if msg.role != "assistant":
                    continue
                ctx = msg.context_manifest
                active_ed = _infer_active_edition(msg)
                if ctx and ctx.book_ocr:
                    try:
                        _, resolved = self.store.resolve_edition(self.book_id, active_ed)
                        ed_pages = (
                            self.pages
                            if active_ed == "primary"
                            else self.store.get_pages(self.book_id, slot=resolved.edition_id)
                        )
                        ed_ocr_root = self.store.ocr_root(self.book_id, resolved.edition_id)
                        pages, _ = reading_copy(ed_ocr_root, resolved.doc, ed_pages, ctx.ocr_sources)
                        _, msg.citations = verify_qa_citations(
                            msg.content,
                            pages,
                            _scope(msg),
                            primary_edition_id=resolved.edition_id,
                        )
                        mark_refs(msg.citations, ctx.ocr_sources, active_edition_id=resolved.edition_id)
                        if resolved.edition_id != "primary":
                            for ref in msg.citations:
                                if not ref.edition_id:
                                    ref.edition_id = resolved.edition_id
                                if ref.edition_id == resolved.edition_id and not ref.edition_short_label:
                                    ref.edition_short_label = resolved.short_label
                    except (OSError, ValueError):
                        msg.citations = [
                            ref.model_copy(update={
                                "verified": False,
                                "phrase": None,
                                "bbox": None,
                                "segments": None,
                                "snippet": "",
                                "tier": EvidenceTier.MODEL_INFERENCE,
                            })
                            for ref in msg.citations
                        ]
                    continue
                if ctx and ctx.ocr_revision:
                    page = ctx.focus_page
                    scan_key = (active_ed, page)
                    if scan_key not in scans:
                        try:
                            _, resolved = self.store.resolve_edition(self.book_id, active_ed)
                            ocr_root = self.store.ocr_root(self.book_id, resolved.edition_id)
                            record = read_cached(ocr_root, resolved.doc.sha256, page)
                            scans[scan_key] = (
                                (record.revision, transcript(record, resolved.doc.page_count), resolved.short_label)
                                if record
                                else None
                            )
                        except (OSError, ValueError):
                            scans[scan_key] = None
                    scan = scans[scan_key]
                    if scan and scan[0] == ctx.ocr_revision:
                        _, msg.citations = ocr_citations(msg.content, scan[1], page)
                        mark_refs(msg.citations, ctx.ocr_sources, active_edition_id=active_ed)
                        if active_ed != "primary":
                            for ref in msg.citations:
                                if not ref.edition_id:
                                    ref.edition_id = active_ed
                                if ref.edition_id == active_ed and not ref.edition_short_label:
                                    ref.edition_short_label = scan[2]
                    else:
                        msg.citations = [ref.model_copy(update={
                            "verified": False, "phrase": None, "bbox": None, "snippet": "",
                        }) for ref in msg.citations]
                    continue
                bypass_cache = _uses_edition_cache_bypass(msg, active_ed)
                key = sha256(msg.model_dump_json().encode()).hexdigest()
                refs = None if bypass_cache else cache.answers.get(key)
                if refs is None:
                    refs = _answer_refs(msg, self.pages, store=self.store, book_id=self.book_id)
                if not bypass_cache:
                    current[key] = refs
                msg.citations = refs
        if current != cache.answers or self.force:
            cache.answers = current
            self._save("qa", cache)
        return threads

    def reverify(self, source: PreludeBundle, history: list[QaThread]) -> dict[str, int]:
        bundle = self.prelude(source)
        threads = self.history(history)
        entries = bundle.citations
        indexed = {(c.raw_ref, n) for c in entries for n in c.mentioned_pages}
        extra = [r for r in bundle.inline_citations if (r.requested_quote, r.page_num) not in indexed]
        refs = [r for thread in threads for msg in thread.messages
                if msg.role == "assistant" for r in msg.citations]
        return {
            "prelude": len(entries) + len(extra),
            "qa": len(refs),
            "unverified": sum(not (c.page_bboxes or c.page_segments) for c in entries)
                          + sum(not r.verified for r in refs + extra),
        }
