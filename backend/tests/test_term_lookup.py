"""Tests for deterministic (zero-AI) term context lookup and cross-page book examples."""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.pipelines.content_refresh import expected_segments_revision
from app.pipelines.term_audit import ExtraTermInput
from app.pipelines.term_lookup import TermContextLookupRequest, lookup_term_in_context
from app.schemas.alignment import AlignmentFile, SegmentGroupLink
from app.schemas.bookpack import BookManifest, DocSlotInfo, EditionEntry, PageData, PagesDocument, TocDocument
from app.schemas.segments import SegmentRecord, SegmentsDocument, SourceSpan
from app.storage.pack_store import PackStore, utc_now_iso


def _setup_bilingual_pack(
    tmp_path: Path,
    monkeypatch,
    *,
    with_alignment: bool = True,
    with_tsv: bool = False,
) -> tuple[PackStore, str, str]:
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "packs"))
    term_dir = tmp_path / "terms"
    if with_tsv:
        term_dir.mkdir(parents=True, exist_ok=True)
        (term_dir / "术语单源.tsv").write_text(
            "lang\tterms\tprimary_zh\tdefinition\n"
            "de\tAll\t大全\t德语宇宙大全\n"
            "de\tSystem\t体系\t哲学体系\n"
            "en\tidealism\t观念论\t德国观念论\n"
            "en\tidealist\t观念论者\t德国观念论者\n"
            "en\tbeing\t存在\t本体论存在\n",
            encoding="utf-8",
        )
    monkeypatch.setenv("SCHOLIUM_TERM_BANK_DIR", str(term_dir))
    get_settings.cache_clear()
    settings = get_settings()
    store = PackStore(settings)

    zh_src = tmp_path / "src_zh.pdf"
    en_src = tmp_path / "src_en.pdf"
    zh_src.write_bytes(b"%PDF-1.4 zh")
    en_src.write_bytes(b"%PDF-1.4 en")

    book_id = "lookup-test-book"
    now = utc_now_iso()
    editions = []
    if with_alignment:
        editions.append(
            EditionEntry(
                edition_id="en-ed",
                label="English Edition",
                short_label="EN",
                language="en",
                created_at=now,
                updated_at=now,
                doc=DocSlotInfo(
                    slot="en-ed",
                    source_type="pdf",
                    abs_path=str(en_src),
                    filename="src_en.pdf",
                    file_size_bytes=128,
                    sha256="ensha",
                    page_count=2,
                    language="en",
                    has_text_layer=True,
                    extracted_at=now,
                ),
            )
        )

    manifest = BookManifest(
        book_id=book_id,
        title="全有或全无测试",
        created_at=now,
        updated_at=now,
        primary_doc=DocSlotInfo(
            slot="primary",
            source_type="pdf",
            abs_path=str(zh_src),
            filename="src_zh.pdf",
            file_size_bytes=128,
            sha256="zhsha",
            page_count=2,
            language="zh",
            has_text_layer=True,
            extracted_at=now,
        ),
        editions=editions,
    )
    store.save_manifest(manifest)

    p_toc = TocDocument(doc_slot="primary", nodes=[])
    store.save_toc(book_id, p_toc, slot="primary")
    store.save_pages(
        book_id,
        PagesDocument(
            doc_slot="primary",
            page_count=2,
            pages=[
                PageData(page_num=1, page_label="1", width_pt=600, height_pt=800, text="p1", blocks=[]),
                PageData(page_num=2, page_label="2", width_pt=600, height_pt=800, text="p2", blocks=[]),
            ],
        ),
        slot="primary",
    )
    p_rev = expected_segments_revision(store, book_id, "primary", manifest.primary_doc, p_toc)
    p_segs = SegmentsDocument(
        edition_id="primary",
        source_sha256="zhsha",
        source_revision=p_rev,
        segment_count=2,
        segments=[
            SegmentRecord(
                segment_id="z-1",
                edition_id="primary",
                source_revision=p_rev,
                kind="paragraph",
                text="为什么德国观念论者如此痴迷于建构一个哲学体系？他们几乎不可能把存在归于虚无之中。",
                normalized_hash="h-z1",
                fragments=[SourceSpan(page_num=1, page_label="1", block_ids=["b1"], char_start=0, char_end=40)],
            ),
            SegmentRecord(
                segment_id="z-2",
                edition_id="primary",
                source_revision=p_rev,
                kind="paragraph",
                text="观念论者后来进一步讨论了体系性存在与多元存在者的区分。",
                normalized_hash="h-z2",
                fragments=[SourceSpan(page_num=2, page_label="2", block_ids=["b2"], char_start=0, char_end=26)],
            ),
        ],
    )
    store.save_segments(book_id, p_segs, "primary")

    if with_alignment:
        t_toc = TocDocument(doc_slot="en-ed", nodes=[])
        store.save_toc(book_id, t_toc, slot="en-ed")
        store.save_pages(
            book_id,
            PagesDocument(
                doc_slot="en-ed",
                page_count=2,
                pages=[
                    PageData(page_num=1, page_label="1", width_pt=600, height_pt=800, text="e1", blocks=[]),
                    PageData(page_num=2, page_label="2", width_pt=600, height_pt=800, text="e2", blocks=[]),
                ],
            ),
            slot="en-ed",
        )
        t_rev = expected_segments_revision(store, book_id, "en-ed", manifest.editions[0].doc, t_toc)
        t_segs = SegmentsDocument(
            edition_id="en-ed",
            source_sha256="ensha",
            source_revision=t_rev,
            segment_count=2,
            segments=[
                SegmentRecord(
                    segment_id="e-1",
                    edition_id="en-ed",
                    source_revision=t_rev,
                    kind="paragraph",
                    text="Why are all the German idealists so obsessed with building a philosophical system? They are imputing being to nothingness.",
                    normalized_hash="h-e1",
                    fragments=[SourceSpan(page_num=1, page_label="1", block_ids=["eb1"], char_start=0, char_end=122)],
                ),
                SegmentRecord(
                    segment_id="e-2",
                    edition_id="en-ed",
                    source_revision=t_rev,
                    kind="paragraph",
                    text="Later the idealist distinguished systematic beings from mere appearances in all cases.",
                    normalized_hash="h-e2",
                    fragments=[SourceSpan(page_num=2, page_label="2", block_ids=["eb2"], char_start=0, char_end=85)],
                ),
            ],
        )
        store.save_segments(book_id, t_segs, "en-ed")
        store.save_edition_alignment(
            book_id,
            "en-ed",
            AlignmentFile(
                pivot_edition_id="primary",
                target_edition_id="en-ed",
                pivot_revision=p_rev,
                target_revision=t_rev,
                segment_links=[
                    SegmentGroupLink(
                        link_id="l-1",
                        pivot_segment_ids=["z-1"],
                        edition_segment_ids=["e-1"],
                        confidence=0.95,
                        method="anchor_dp",
                        locked=True,
                    ),
                    SegmentGroupLink(
                        link_id="l-2",
                        pivot_segment_ids=["z-2"],
                        edition_segment_ids=["e-2"],
                        confidence=0.91,
                        method="anchor_dp",
                        locked=True,
                    ),
                ],
            ),
        )
    return store, book_id, "en-ed"


def test_lookup_inflection_spans_and_cross_page_examples(tmp_path: Path, monkeypatch) -> None:
    store, book_id, en_id = _setup_bilingual_pack(tmp_path, monkeypatch, with_alignment=True, with_tsv=True)
    settings = get_settings()

    # Query "存在" -> matches "being" in p.1 and inflected "beings" in cross-page p.2
    res = lookup_term_in_context(
        store,
        settings,
        book_id,
        TermContextLookupRequest(
            query="存在",
            source_edition_id="primary",
            source_segment_id="z-1",
            target_edition_id=en_id,
            extra_terms=[ExtraTermInput(original="impute / being", preferred="归于 / 存在")],
        ),
    )

    assert res.query_is_cjk is True
    assert res.target_edition_id == en_id
    assert res.target_pages == [1]
    assert res.aligned_spans
    for sp in res.aligned_spans:
        assert res.aligned_text[sp.start : sp.end] == sp.matched_text
    assert any(sp.matched_text.lower() == "being" for sp in res.aligned_spans)

    assert res.sentence_spans
    for sp in res.sentence_spans:
        assert res.matched_sentence[sp.start : sp.end] == sp.matched_text

    assert res.examples_total >= 1
    ex = res.examples[0]
    assert ex.page_num == 2
    assert ex.matched_text.lower() == "beings"
    assert ex.snippet[ex.match_start : ex.match_end] == ex.matched_text
    assert "观念论者" in ex.paired_snippet
    assert ex.paired_page_num == 2


def test_lookup_language_isolation_blocks_german_all_in_english(tmp_path: Path, monkeypatch) -> None:
    store, book_id, en_id = _setup_bilingual_pack(tmp_path, monkeypatch, with_alignment=True, with_tsv=True)
    settings = get_settings()

    res = lookup_term_in_context(
        store,
        settings,
        book_id,
        TermContextLookupRequest(
            query="大全",
            source_edition_id="primary",
            source_segment_id="z-1",
            target_edition_id=en_id,
        ),
    )

    assert res.aligned_spans == []
    assert "all" not in [t.lower() for t in res.matched_terms]
    assert res.aligned_text
    # Ensure TSV bank was actually loaded (anti-vacuous check)
    sanity = lookup_term_in_context(
        store,
        settings,
        book_id,
        TermContextLookupRequest(
            query="观念论者",
            source_edition_id="primary",
            source_segment_id="z-1",
            target_edition_id=en_id,
        ),
    )
    assert any(sp.matched_text.lower() == "idealists" for sp in sanity.aligned_spans)


def test_lookup_without_segment_id_resolves_from_page_num(tmp_path: Path, monkeypatch) -> None:
    store, book_id, _ = _setup_bilingual_pack(tmp_path, monkeypatch, with_alignment=True, with_tsv=True)
    settings = get_settings()

    res = lookup_term_in_context(
        store,
        settings,
        book_id,
        TermContextLookupRequest(
            query="观念论者",
            source_edition_id="primary",
            source_page_num=1,
        ),
    )

    assert res.source_segment_id == "z-1"
    assert any(sp.matched_text.lower() == "idealists" for sp in res.aligned_spans)
    assert res.examples and res.examples[0].page_num == 2
    assert res.examples[0].matched_text.lower() == "idealist"


def test_lookup_monolingual_graceful_degradation(tmp_path: Path, monkeypatch) -> None:
    store, book_id, _ = _setup_bilingual_pack(tmp_path, monkeypatch, with_alignment=False, with_tsv=False)
    settings = get_settings()

    res = lookup_term_in_context(
        store,
        settings,
        book_id,
        TermContextLookupRequest(
            query="观念论者",
            source_edition_id="primary",
            source_segment_id="z-1",
        ),
    )

    assert res.target_edition_id is None
    assert res.aligned_text == ""
    assert res.examples_edition_id == "primary"
    assert res.examples_edition_label == "中"
    assert res.examples_total == 1
    assert res.examples[0].page_num == 2
    assert res.examples[0].snippet[res.examples[0].match_start : res.examples[0].match_end] == "观念论者"
    assert res.notice


def test_lookup_ism_ist_derivation_and_cognate_fallback(tmp_path: Path, monkeypatch) -> None:
    store, book_id, en_id = _setup_bilingual_pack(tmp_path, monkeypatch, with_alignment=True, with_tsv=True)
    settings = get_settings()

    # Query "观念论" (en: idealism) should match "idealists" in p.1 and "idealist" in p.2
    res_ideal = lookup_term_in_context(
        store,
        settings,
        book_id,
        TermContextLookupRequest(query="观念论", source_edition_id="primary", source_segment_id="z-1", target_edition_id=en_id),
    )
    assert any(sp.matched_text.lower() == "idealists" for sp in res_ideal.aligned_spans)
    assert res_ideal.examples and res_ideal.examples[0].matched_text.lower() == "idealist"
    assert res_ideal.examples_edition_label == "EN"

    # Query "体系" (de: System) should match lowercase "system" in English segment;
    # p.2 English only has "systematic", so fallback searches Chinese p.2 with label "中".
    res_sys = lookup_term_in_context(
        store,
        settings,
        book_id,
        TermContextLookupRequest(query="体系", source_edition_id="primary", source_segment_id="z-1", target_edition_id=en_id),
    )
    assert any(sp.matched_text.lower() == "system" for sp in res_sys.aligned_spans)
    assert res_sys.examples_edition_label == "中"

    # Short German noun "All" (大全) must still be blocked in English segment
    res_all = lookup_term_in_context(
        store,
        settings,
        book_id,
        TermContextLookupRequest(query="大全", source_edition_id="primary", source_segment_id="z-1", target_edition_id=en_id),
    )
    assert res_all.aligned_spans == []
    assert res_all.examples_edition_label == "中"


def test_lookup_api_endpoint_roundtrip(tmp_path: Path, monkeypatch) -> None:
    _, book_id, en_id = _setup_bilingual_pack(tmp_path, monkeypatch, with_alignment=True, with_tsv=True)
    client = TestClient(create_app())

    resp = client.post(
        f"/api/v1/books/{book_id}/term-lookup",
        json={
            "query": "观念论者",
            "source_edition_id": "primary",
            "source_segment_id": "z-1",
            "target_edition_id": en_id,
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["query"] == "观念论者"
    assert "idealists" in [t.lower() for t in data["matched_terms"]]
    assert data["examples"][0]["page_num"] == 2
    assert data["examples"][0]["matched_text"].lower() == "idealist"


def test_lookup_collapses_cjk_interchar_spaces_from_pdf_textlayer(tmp_path: Path, monkeypatch) -> None:
    store, book_id, en_id = _setup_bilingual_pack(tmp_path, monkeypatch, with_alignment=True, with_tsv=True)
    settings = get_settings()

    # Simulates PDF.js justified Chinese text layer yielding spaces between CJK glyphs
    res = lookup_term_in_context(
        store,
        settings,
        book_id,
        TermContextLookupRequest(
            query="观 念 论 者",
            source_edition_id="primary",
            source_segment_id="z-1",
            target_edition_id=en_id,
        ),
    )
    assert res.query == "观念论者"
    assert any(sp.matched_text.lower() == "idealists" for sp in res.aligned_spans)
    assert res.examples and res.examples[0].matched_text.lower() == "idealist"

    # Mixed CJK + Latin must preserve spaces inside the Latin phrase
    res_mixed = lookup_term_in_context(
        store,
        settings,
        book_id,
        TermContextLookupRequest(
            query="德国 观念论 (German idealists)",
            source_edition_id="primary",
            source_segment_id="z-1",
            target_edition_id=en_id,
        ),
    )
    assert res_mixed.query == "德国观念论 (German idealists)"


def test_lookup_example_reports_exact_fragment_page_for_cross_page_segment(tmp_path: Path, monkeypatch) -> None:
    from app.schemas.segments import SegmentRecord, SegmentsDocument, SourceSpan

    store, book_id, en_id = _setup_bilingual_pack(tmp_path, monkeypatch, with_alignment=True, with_tsv=True)
    settings = get_settings()

    cross_seg = SegmentRecord(
        segment_id="e-cross",
        edition_id=en_id,
        source_revision="rev",
        kind="paragraph",
        text="Earlier page text. Later page mentions idealists here.",
        normalized_hash="h-cross",
        fragments=[
            SourceSpan(page_num=4, page_label="4", text="Earlier page text.", char_start=0, char_end=18),
            SourceSpan(page_num=5, page_label="5", text="Later page mentions idealists here.", char_start=19, char_end=54),
        ],
    )
    cur_doc = store.get_segments(book_id, en_id)
    assert cur_doc is not None
    updated = cur_doc.model_copy(
        update={
            "segments": [*cur_doc.segments, cross_seg],
            "segment_count": len(cur_doc.segments) + 1,
        }
    )
    store.save_segments(book_id, updated, en_id)

    res = lookup_term_in_context(
        store,
        settings,
        book_id,
        TermContextLookupRequest(
            query="观念论者",
            source_edition_id="primary",
            source_page_num=1,
            target_edition_id=en_id,
            max_examples=8,
        ),
    )
    hit = next((e for e in res.examples if e.segment_id == "e-cross"), None)
    assert hit is not None
    assert hit.page_num == 5
    assert hit.page_label == "5"
