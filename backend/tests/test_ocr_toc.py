"""Tests for scan-only PDF TOC reconstruction from OCR pages, headings, and aligned editions."""
from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.pipelines.content_refresh import expected_segments_revision, refresh_after_ocr_change
from app.pipelines.ocr_toc import (
    extract_toc_from_ocr_headings,
    extract_toc_from_ocr_pages,
    project_toc_from_aligned_edition,
    rebuild_ocr_toc,
)
from app.pipelines.page_ocr import OcrLine, PageOcr
from app.schemas.alignment import AlignmentFile, SegmentGroupLink
from app.schemas.bookpack import (
    PAGE_EXTRACTION_VERSION,
    BookManifest,
    DocSlotInfo,
    EditionEntry,
    PageBlock,
    PageData,
    PagesDocument,
    TocDocument,
    TocNode,
)
from app.schemas.segments import SegmentRecord, SegmentsDocument, SourceSpan
from app.storage.pack_store import PackStore, atomic_write_json, utc_now_iso
from app.storage.page_integrity import payload_digest


def _save_ocr_page(ocr_root: Path, sha: str, page_num: int, lines: list[tuple[str, tuple[float, float, float, float]]]) -> None:
    rec = PageOcr(
        version=1,
        source_sha256=sha,
        page_num=page_num,
        engine="vision",
        language="auto",
        created_at=utc_now_iso(),
        lines=[OcrLine(text=txt, bbox=bbox, confidence=0.95) for txt, bbox in lines],
    )
    target = ocr_root / "ocr" / "pages" / f"{page_num}.json"
    atomic_write_json(target, rec)


def _setup_scan_book(tmp_path: Path, monkeypatch, *, with_primary_toc: bool = False) -> tuple[PackStore, str, str]:
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "packs"))
    get_settings.cache_clear()
    store = PackStore(get_settings())

    pri_pdf = tmp_path / "primary.pdf"
    ed_pdf = tmp_path / "scan_ed.pdf"
    pri_bytes = b"%PDF-1.4 pri"
    ed_bytes = b"%PDF-1.4 ed"
    pri_pdf.write_bytes(pri_bytes)
    ed_pdf.write_bytes(ed_bytes)
    pri_sha = hashlib.sha256(pri_bytes).hexdigest()
    ed_sha = hashlib.sha256(ed_bytes).hexdigest()

    book_id = "ocr-toc-book"
    now = utc_now_iso()
    manifest = BookManifest(
        book_id=book_id,
        title="OCR 目录重建测试书",
        created_at=now,
        updated_at=now,
        primary_doc=DocSlotInfo(
            slot="primary",
            source_type="pdf",
            abs_path=str(pri_pdf),
            sha256=pri_sha,
            file_size_bytes=len(pri_bytes),
            page_count=12,
            language="zh",
            has_text_layer=True,
            extracted_at=now,
        ),
        editions=[
            EditionEntry(
                edition_id="zh-scan",
                label="扫描对照版",
                short_label="扫",
                language="zh",
                created_at=now,
                updated_at=now,
                doc=DocSlotInfo(
                    slot="zh-scan",
                    source_type="pdf",
                    abs_path=str(ed_pdf),
                    sha256=ed_sha,
                    file_size_bytes=len(ed_bytes),
                    page_count=12,
                    language="zh",
                    has_text_layer=False,
                    extracted_at=now,
                ),
            )
        ],
    )
    store.save_manifest(manifest)

    p_toc = TocDocument(
        doc_slot="primary",
        nodes=[
            TocNode(node_id="ch-01", title="第一章 导论", level=1, start_page=1, end_page=6),
            TocNode(node_id="ch-02", title="第二章 演绎", level=1, start_page=7, end_page=12),
        ]
        if with_primary_toc
        else [],
    )
    t_toc = TocDocument(doc_slot="zh-scan", nodes=[])
    store.save_toc(book_id, p_toc, slot="primary")
    store.save_toc(book_id, t_toc, slot="zh-scan")

    pri_pages = PagesDocument(
        doc_slot="primary",
        extractor_version=PAGE_EXTRACTION_VERSION,
        source_sha256=pri_sha,
        page_count=12,
        pages=[
            PageData(
                page_num=i,
                page_label=str(i),
                width_pt=600,
                height_pt=800,
                text=f"p{i}",
                blocks=[PageBlock(block_id=f"b-{i}", kind="paragraph", text=f"p{i}", bbox=[0.1, 0.1, 0.9, 0.2])],
            )
            for i in range(1, 13)
        ],
    )
    pri_pages.payload_sha256 = payload_digest(pri_pages)
    store.save_pages(book_id, pri_pages, slot="primary")

    scan_pages = PagesDocument(
        doc_slot="zh-scan",
        extractor_version=PAGE_EXTRACTION_VERSION,
        source_sha256=ed_sha,
        page_count=12,
        pages=[PageData(page_num=i, page_label=str(i), width_pt=600, height_pt=800, text="", blocks=[]) for i in range(1, 13)],
    )
    scan_pages.payload_sha256 = payload_digest(scan_pages)
    store.save_pages(book_id, scan_pages, slot="zh-scan")
    return store, book_id, "zh-scan"


def test_extract_toc_from_printed_ocr_pages_and_offset(tmp_path: Path, monkeypatch) -> None:
    store, book_id, eid = _setup_scan_book(tmp_path, monkeypatch)
    ed_sha = store.get_manifest(book_id).editions[0].doc.sha256
    ocr_root = store.ocr_root(book_id, eid)

    # p.2 is a printed TOC where OCR split title & page number onto separate lines on the same band
    _save_ocr_page(
        ocr_root,
        ed_sha,
        2,
        [
            ("目录", (0.42, 0.08, 0.58, 0.12)),
            ("第一章 先验感性论 ……", (0.12, 0.20, 0.65, 0.23)),
            ("1", (0.85, 0.20, 0.88, 0.23)),
            ("第一节 空间 ……", (0.17, 0.25, 0.55, 0.28)),
            ("2", (0.85, 0.25, 0.88, 0.28)),
            ("第二章 先验分析论 …… 5", (0.12, 0.30, 0.88, 0.33)),
        ],
    )
    # p.3 has body printed page footer "1" -> offset = 3 - 1 = 2
    _save_ocr_page(
        ocr_root,
        ed_sha,
        3,
        [
            ("第一章 先验感性论", (0.15, 0.12, 0.55, 0.17)),
            ("感性作为接受表象的能力。", (0.12, 0.24, 0.85, 0.28)),
            ("1", (0.48, 0.90, 0.52, 0.93)),
        ],
    )

    toc, offset = extract_toc_from_ocr_pages(ocr_root, ed_sha, 12, doc_slot=eid)
    assert offset == 2
    assert len(toc.nodes) == 2
    assert toc.nodes[0].title == "第一章 先验感性论"
    assert toc.nodes[0].start_page == 3
    assert len(toc.nodes[0].children) == 1
    assert toc.nodes[0].children[0].title == "第一节 空间"
    assert toc.nodes[0].children[0].start_page == 4
    assert toc.nodes[1].title == "第二章 先验分析论"
    assert toc.nodes[1].start_page == 7


def test_extract_toc_from_ocr_headings_filters_running_headers(tmp_path: Path, monkeypatch) -> None:
    store, book_id, eid = _setup_scan_book(tmp_path, monkeypatch)
    ed_sha = store.get_manifest(book_id).editions[0].doc.sha256
    ocr_root = store.ocr_root(book_id, eid)

    for pnum, heading in [(2, "第一章 概念分析"), (5, "第二章 原则分析"), (8, "第三章 理念推理")]:
        _save_ocr_page(
            ocr_root,
            ed_sha,
            pnum,
            [
                ("纯粹理性批判", (0.35, 0.05, 0.65, 0.075)),
                (heading, (0.15, 0.16, 0.60, 0.195)),
                ("正文讨论哲学的先验条件与范畴推演。", (0.12, 0.28, 0.88, 0.302)),
            ],
        )

    toc = extract_toc_from_ocr_headings(ocr_root, ed_sha, 12, doc_slot=eid)
    titles = [n.title for n in toc.nodes]
    assert titles == ["第一章 概念分析", "第二章 原则分析", "第三章 理念推理"]
    assert all("纯粹理性批判" not in t for t in titles)


def test_project_toc_and_reparse_endpoint_and_auto_refresh(tmp_path: Path, monkeypatch) -> None:
    store, book_id, eid = _setup_scan_book(tmp_path, monkeypatch, with_primary_toc=True)
    manifest = store.get_manifest(book_id)
    pri_sha = manifest.primary_doc.sha256
    ed_sha = manifest.editions[0].doc.sha256
    p_toc = store.get_toc(book_id, "primary")
    t_toc = store.get_toc(book_id, eid)

    p_rev = expected_segments_revision(store, book_id, "primary", manifest.primary_doc, p_toc)
    t_rev = expected_segments_revision(store, book_id, eid, manifest.editions[0].doc, t_toc)
    store.save_segments(
        book_id,
        SegmentsDocument(
            edition_id="primary",
            source_sha256=pri_sha,
            source_revision=p_rev,
            segment_count=2,
            segments=[
                SegmentRecord(
                    segment_id="p-1",
                    edition_id="primary",
                    source_revision=p_rev,
                    kind="paragraph",
                    text="第一段正文",
                    normalized_hash="h1",
                    fragments=[SourceSpan(page_num=2, page_label="2", char_start=0, char_end=4)],
                ),
                SegmentRecord(
                    segment_id="p-2",
                    edition_id="primary",
                    source_revision=p_rev,
                    kind="paragraph",
                    text="第二段正文",
                    normalized_hash="h2",
                    fragments=[SourceSpan(page_num=8, page_label="8", char_start=0, char_end=4)],
                ),
            ],
        ),
        "primary",
    )
    store.save_segments(
        book_id,
        SegmentsDocument(
            edition_id=eid,
            source_sha256=ed_sha,
            source_revision=t_rev,
            segment_count=2,
            segments=[
                SegmentRecord(
                    segment_id="e-1",
                    edition_id=eid,
                    source_revision=t_rev,
                    kind="paragraph",
                    text="对应第一段",
                    normalized_hash="eh1",
                    fragments=[SourceSpan(page_num=3, page_label="3", char_start=0, char_end=5)],
                ),
                SegmentRecord(
                    segment_id="e-2",
                    edition_id=eid,
                    source_revision=t_rev,
                    kind="paragraph",
                    text="对应第二段",
                    normalized_hash="eh2",
                    fragments=[SourceSpan(page_num=9, page_label="9", char_start=0, char_end=5)],
                ),
            ],
        ),
        eid,
    )
    store.save_edition_alignment(
        book_id,
        eid,
        AlignmentFile(
            pivot_edition_id="primary",
            target_edition_id=eid,
            pivot_revision=p_rev,
            target_revision=t_rev,
            segment_links=[
                SegmentGroupLink(
                    link_id="l1",
                    pivot_segment_ids=["p-1"],
                    edition_segment_ids=["e-1"],
                    confidence=0.9,
                ),
                SegmentGroupLink(
                    link_id="l2",
                    pivot_segment_ids=["p-2"],
                    edition_segment_ids=["e-2"],
                    confidence=0.9,
                ),
            ],
        ),
    )

    projected = project_toc_from_aligned_edition(store, book_id, manifest, eid)
    assert projected is not None
    assert [n.start_page for n in projected.nodes] == [3, 9]

    # Test POST /reparse-toc?edition=zh-scan uses Strategy C when no OCR pages exist
    client = TestClient(create_app(), base_url="http://127.0.0.1:8420")
    resp = client.post(f"/api/v1/books/{book_id}/reparse-toc?edition={eid}")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert len(data["nodes"]) == 2
    assert data["nodes"][0]["start_page"] == 3
    assert data["nodes"][1]["start_page"] == 9

    # Test auto-refresh after OCR triggers rebuild_ocr_toc when TOC is empty
    store.save_toc(book_id, TocDocument(doc_slot=eid, nodes=[]), slot=eid)
    ocr_root = store.ocr_root(book_id, eid)
    _save_ocr_page(
        ocr_root,
        ed_sha,
        1,
        [
            ("Contents", (0.4, 0.08, 0.6, 0.12)),
            ("I. First Part .... 2", (0.12, 0.22, 0.88, 0.25)),
            ("II. Second Part .... 6", (0.12, 0.28, 0.88, 0.31)),
        ],
    )
    refresh_after_ocr_change(store, book_id, eid, auto_local_realign=False)
    refreshed_toc = store.get_toc(book_id, eid)
    assert [n.title for n in refreshed_toc.nodes] == ["I. First Part", "II. Second Part"]


def test_roman_numeral_regex_and_dual_offset_toc_pages(tmp_path: Path, monkeypatch) -> None:
    from app.pipelines.ocr_toc import _ROMAN_NUM_RE, _parse_roman_numeral, extract_toc_from_ocr_pages

    # Regression: uppercase ASCII M must match (previous regex had fullwidth Ｍ)
    assert _ROMAN_NUM_RE.fullmatch("MMXXVI") is not None
    assert _parse_roman_numeral("vii") == 7
    assert _parse_roman_numeral("xi") == 11
    assert _parse_roman_numeral("iiii") is None

    store, book_id, eid = _setup_scan_book(tmp_path, monkeypatch, with_primary_toc=False)
    manifest = store.get_manifest(book_id)
    ed_sha = manifest.editions[0].doc.sha256
    ocr_root = store.ocr_root(book_id, eid)

    # PDF page 3: TOC listing roman front matter and arabic body
    _save_ocr_page(
        ocr_root,
        ed_sha,
        3,
        [
            ("Contents", (0.4, 0.08, 0.6, 0.12)),
            ("Preface .... v", (0.12, 0.22, 0.88, 0.25)),
            ("Introduction .... ix", (0.12, 0.28, 0.88, 0.31)),
            ("Chapter 1 Foundations .... 1", (0.12, 0.36, 0.88, 0.39)),
            ("Chapter 2 Method .... 5", (0.12, 0.42, 0.88, 0.45)),
        ],
    )
    # Front-matter PDF page 6 has roman footer "v" => roman_offset = 1
    _save_ocr_page(ocr_root, ed_sha, 6, [("v", (0.48, 0.92, 0.52, 0.95)), ("Preface text", (0.12, 0.2, 0.7, 0.24))])
    # Body PDF page 12 has arabic footer "1" => arabic_offset = 11
    _save_ocr_page(ocr_root, ed_sha, 12, [("1", (0.48, 0.92, 0.52, 0.95)), ("Chapter 1 Foundations", (0.12, 0.18, 0.7, 0.22))])

    toc, offset = extract_toc_from_ocr_pages(ocr_root, ed_sha, 30, doc_slot=eid)
    assert offset == 11
    by_title = {n.title: n.start_page for n in toc.nodes}
    assert by_title["Preface"] == 6
    assert by_title["Introduction"] == 10
    assert by_title["Chapter 1 Foundations"] == 12
    assert by_title["Chapter 2 Method"] == 16


def test_toc_strips_commas_merges_wrapped_lines_and_handles_part_hierarchy(tmp_path: Path, monkeypatch) -> None:
    from app.pipelines.ocr_toc import extract_toc_from_ocr_pages

    store, book_id, eid = _setup_scan_book(tmp_path, monkeypatch, with_primary_toc=False)
    manifest = store.get_manifest(book_id)
    ed_sha = manifest.editions[0].doc.sha256
    ocr_root = store.ocr_root(book_id, eid)

    _save_ocr_page(
        ocr_root,
        ed_sha,
        5,
        [
            ("Contents", (0.16, 0.08, 0.32, 0.11)),
            ("Preface to the Revised Edition, xiii", (0.16, 0.16, 0.53, 0.18)),
            ("Part | The Nature of Idealism, 1", (0.16, 0.22, 0.65, 0.24)),
            ("1 An Introduction to the Problem, 3", (0.13, 0.25, 0.54, 0.27)),
            ("8 The Schematism of the Understanding and the Power", (0.16, 0.29, 0.78, 0.31)),
            ("of Judgment, 202", (0.19, 0.315, 0.39, 0.335)),
            ("Notes, 449", (0.19, 0.37, 0.32, 0.39)),
            ("Bibliography, SIS", (0.19, 0.40, 0.38, 0.42)),
            ("Index, 529", (0.19, 0.43, 0.31, 0.45)),
        ],
    )
    toc, _ = extract_toc_from_ocr_pages(ocr_root, ed_sha, 600, doc_slot=eid)
    # Top-level order: Preface, Part | (children: 1, 8), Notes, Index
    assert [n.title for n in toc.nodes] == [
        "Preface to the Revised Edition",
        "Part | The Nature of Idealism",
        "Notes",
        "Index",
    ]
    assert all(not n.title.endswith(",") for n in toc.nodes)
    part_node = toc.nodes[1]
    assert part_node.level == 1
    assert [c.title for c in part_node.children] == [
        "1 An Introduction to the Problem",
        "8 The Schematism of the Understanding and the Power of Judgment",
    ]
    assert all(c.level == 2 for c in part_node.children)
    # Bibliography, SIS must not be merged into Index
    assert toc.nodes[-1].title == "Index"
