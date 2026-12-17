"""Tests for cross-edition & cross-format alignment engine, /parallel API, and manual re-anchoring."""
from __future__ import annotations

import zipfile
from pathlib import Path

import pymupdf
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.pipelines.alignment_engine import (
    align_editions,
    build_page_label_map,
    extract_body_segments,
)
from app.schemas.bookpack import (
    DocSlotInfo,
    PageBlock,
    PageData,
    PagesDocument,
    TocDocument,
    TocNode,
)
from app.schemas.segments import SegmentRecord, SegmentsDocument, SourceSpan
from app.storage.pack_store import PackStore


def _client(monkeypatch, data_dir: Path) -> TestClient:
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(data_dir))
    get_settings.cache_clear()
    return TestClient(create_app(), base_url="http://127.0.0.1")


def _make_pdf(dest: Path, pages_lines: list[list[str]], *, title: str = "Book") -> Path:
    doc = pymupdf.open()
    for lines in pages_lines:
        page = doc.new_page(width=595, height=842)
        y = 72
        for idx, line in enumerate(lines):
            fontsize = 16 if idx == 0 and len(line) < 40 else 11
            page.insert_text((72, y), line, fontsize=fontsize, fontname="helv")
            y += 52
    doc.set_metadata({"title": title, "author": "Henry E. Allison"})
    doc.save(dest)
    doc.close()
    return dest


def _make_scan_pdf(dest: Path, page_count: int = 2) -> Path:
    doc = pymupdf.open()
    for _ in range(page_count):
        doc.new_page(width=595, height=842)
    doc.save(dest)
    doc.close()
    return dest


def _make_epub(dest: Path, title: str, chapters: list[tuple[str, str, list[str]]], *, lang: str = "en") -> Path:
    container_xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        "<rootfiles><rootfile full-path=\"OEBPS/content.opf\" media-type=\"application/oebps-package+xml\"/></rootfiles>"
        "</container>"
    )
    items = ['<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>']
    spine = []
    nav_lis = []
    for idx, (cid, ctitle, _) in enumerate(chapters, 1):
        items.append(f'<item id="{cid}" href="{cid}.xhtml" media-type="application/xhtml+xml"/>')
        spine.append(f'<itemref idref="{cid}"/>')
        nav_lis.append(f'<li><a href="{cid}.xhtml">{ctitle}</a></li>')
    content_opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>{title}</dc:title><dc:language>{lang}</dc:language></metadata>'
        f"<manifest>{''.join(items)}</manifest><spine>{''.join(spine)}</spine></package>"
    )
    nav_xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/ops">'
        f"<body><nav epub:type=\"toc\"><ol>{''.join(nav_lis)}</ol></nav></body></html>"
    )
    with zipfile.ZipFile(dest, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container_xml)
        zf.writestr("OEBPS/content.opf", content_opf)
        zf.writestr("OEBPS/nav.xhtml", nav_xhtml)
        for cid, ctitle, paras in chapters:
            body_html = "".join(f"<p>{p}</p>" for p in paras)
            zf.writestr(
                f"OEBPS/{cid}.xhtml",
                '<?xml version="1.0" encoding="utf-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml">'
                f"<body><h1>{ctitle}</h1>{body_html}</body></html>",
            )
    return dest


def test_page_label_map_and_endnote_stripping() -> None:
    pages = PagesDocument(
        doc_slot="en",
        page_count=6,
        pages=[
            PageData(page_num=1, page_label="1", width_pt=600, height_pt=800, text="Cover 2015",
                     blocks=[PageBlock(block_id="b1", kind="header_footer", text="2015", bbox=[0.4, 0.03, 0.6, 0.06])]),
            PageData(page_num=2, page_label="2", width_pt=600, height_pt=800, text="x",
                     blocks=[PageBlock(block_id="b1", kind="header_footer", text="15", bbox=[0.8, 0.03, 0.9, 0.06])]),
            PageData(page_num=3, page_label="3", width_pt=600, height_pt=800, text="y",
                     blocks=[PageBlock(block_id="b1", kind="header_footer", text="16", bbox=[0.1, 0.03, 0.2, 0.06])]),
            PageData(page_num=4, page_label="4", width_pt=600, height_pt=800, text="z",
                     blocks=[PageBlock(block_id="b1", kind="header_footer", text="999", bbox=[0.8, 0.03, 0.9, 0.06])]),
            PageData(page_num=5, page_label="5", width_pt=600, height_pt=800, text="w",
                     blocks=[PageBlock(block_id="b1", kind="header_footer", text="18", bbox=[0.8, 0.03, 0.9, 0.06])]),
            PageData(page_num=6, page_label="6", width_pt=600, height_pt=800, text="q",
                     blocks=[PageBlock(block_id="b1", kind="header_footer", text="19", bbox=[0.8, 0.03, 0.9, 0.06])]),
        ],
    )
    pmap = build_page_label_map(pages)
    assert pmap["15"] == 2
    assert pmap["16"] == 3
    assert "999" not in pmap
    assert "2015" not in pmap
    assert pmap["18"] == 5

    seg_doc = SegmentsDocument(
        edition_id="primary",
        segments=[
            SegmentRecord(segment_id="s1", edition_id="primary", source_revision="r1", kind="heading", text="导论", normalized_hash="h1", fragments=[SourceSpan(page_num=1)]),
            SegmentRecord(segment_id="s2", edition_id="primary", source_revision="r1", kind="paragraph", text="这是导论正文。［译者说明：此处按底本直译，不应撑大对齐长度。］", normalized_hash="h2", fragments=[SourceSpan(page_num=1)]),
            SegmentRecord(segment_id="s3", edition_id="primary", source_revision="r1", kind="footnote", text="1. 页底脚注。", normalized_hash="h3", fragments=[SourceSpan(page_num=1)]),
            SegmentRecord(segment_id="s4", edition_id="primary", source_revision="r1", kind="paragraph", text="导论注释", normalized_hash="h4", fragments=[SourceSpan(page_num=2)]),
            SegmentRecord(segment_id="s5", edition_id="primary", source_revision="r1", kind="paragraph", text="1. 这里是章末第一条注释。", normalized_hash="h5", fragments=[SourceSpan(page_num=2)]),
            SegmentRecord(segment_id="s6", edition_id="primary", source_revision="r1", kind="heading", text="第1章 范畴演绎", normalized_hash="h6", fragments=[SourceSpan(page_num=3)]),
            SegmentRecord(segment_id="s7", edition_id="primary", source_revision="r1", kind="paragraph", text="正文章节继续论述（A84/B116）。", normalized_hash="h7", fragments=[SourceSpan(page_num=3)]),
        ],
    )
    toc = TocDocument(doc_slot="primary", nodes=[TocNode(node_id="c0", title="导论", level=1, start_page=1, end_page=2)])
    body = extract_body_segments(seg_doc, toc)
    assert [b.record.segment_id for b in body] == ["s1", "s2", "s6", "s7"]
    assert "译者说明" not in body[1].clean_text


def test_cross_lang_1to2_skip_and_margin_anchor_dp() -> None:
    zh_doc = DocSlotInfo(slot="primary", source_type="pdf", abs_path="/zh.pdf", sha256="1" * 64, file_size_bytes=10, language="zh", page_count=2, extracted_at="t")
    en_doc = DocSlotInfo(slot="en", source_type="pdf", abs_path="/en.pdf", sha256="2" * 64, file_size_bytes=10, language="en", page_count=12, extracted_at="t")
    zh_toc = TocDocument(doc_slot="primary", nodes=[TocNode(node_id="z1", title="第1章 导论", level=1, start_page=1, end_page=2)])
    en_toc = TocDocument(doc_slot="en", nodes=[TocNode(node_id="e1", title="Chapter 1 Introduction", level=1, start_page=1, end_page=12)])

    zh_pages = PagesDocument(doc_slot="primary", page_count=2, pages=[
        PageData(page_num=i, page_label=str(i), width_pt=600, height_pt=800, text="x", blocks=[]) for i in range(1, 3)
    ])
    # EN PDF printed page 244 sits on physical page 11; 243 on 10; 242 on 9.
    en_pages = PagesDocument(doc_slot="en", page_count=12, pages=[
        PageData(
            page_num=i,
            page_label=str(i),
            width_pt=600,
            height_pt=800,
            text="x",
            blocks=[PageBlock(block_id="h", kind="header_footer", text=str(233 + i), bbox=[0.8, 0.03, 0.9, 0.06])] if i >= 5 else [],
        )
        for i in range(1, 13)
    ])

    zh_segs = SegmentsDocument(
        edition_id="primary",
        source_revision="r-zh",
        segments=[
            SegmentRecord(segment_id="z-h", edition_id="primary", source_revision="r-zh", kind="heading", chapter_id="z1", text="第1章 导论", normalized_hash="1", fragments=[SourceSpan(page_num=1)]),
            SegmentRecord(segment_id="z-intro", edition_id="primary", source_revision="r-zh", kind="paragraph", chapter_id="z1", text="康德在《纯粹理性批判》中严格区分了法律问题与事实问题（A84/B116）。这一点深受亨利希（Henrich）关注。", normalized_hash="2", fragments=[SourceSpan(page_num=1)]),
            SegmentRecord(segment_id="z-tnote", edition_id="primary", source_revision="r-zh", kind="paragraph", chapter_id="z1", text="中文译本导读补注一段，英文原版并没有这一段文字。", normalized_hash="3", fragments=[SourceSpan(page_num=1)]),
            SegmentRecord(segment_id="z-split", edition_id="primary", source_revision="r-zh", kind="paragraph", chapter_id="z1", text="此外，克鲁修斯（Crusius）讨论了根据问题（U 2:294）。图型法首先使范畴获得实在性（A146/B185）。", margin_markers=["原 244"], normalized_hash="4", fragments=[SourceSpan(page_num=2)]),
        ],
    )
    en_segs = SegmentsDocument(
        edition_id="en",
        source_revision="r-en",
        segments=[
            SegmentRecord(segment_id="e-h", edition_id="en", source_revision="r-en", kind="heading", chapter_id="e1", text="Chapter 1 Introduction", normalized_hash="1", fragments=[SourceSpan(page_num=5)]),
            SegmentRecord(segment_id="e-intro", edition_id="en", source_revision="r-en", kind="paragraph", chapter_id="e1", text="Kant distinguishes quid juris from quid facti in the Critique (A84/B116), as Henrich emphasized.", normalized_hash="2", fragments=[SourceSpan(page_num=6)]),
            SegmentRecord(segment_id="e-p2a", edition_id="en", source_revision="r-en", kind="paragraph", chapter_id="e1", text="Moreover, Crusius addressed the principle of ground (U 2:294).", normalized_hash="3", fragments=[SourceSpan(page_num=11)]),
            SegmentRecord(segment_id="e-p2b", edition_id="en", source_revision="r-en", kind="paragraph", chapter_id="e1", text="The schematism gives the categories reality (A146/B185).", normalized_hash="4", fragments=[SourceSpan(page_num=11)]),
        ],
    )

    alignment, strategy = align_editions(
        pivot_edition_id="primary",
        target_edition_id="en",
        pivot_doc=zh_doc,
        target_doc=en_doc,
        pivot_pages=zh_pages,
        target_pages=en_pages,
        pivot_toc=zh_toc,
        target_toc=en_toc,
        pivot_segments=zh_segs,
        target_segments=en_segs,
    )
    assert strategy == "cross_lang_anchor_dp"
    assert alignment.page_label_map["244"] == 11
    by_p = {tuple(lnk.pivot_segment_ids): lnk for lnk in alignment.segment_links}
    assert by_p[("z-h",)].edition_segment_ids == ["e-h"]
    assert by_p[("z-intro",)].edition_segment_ids == ["e-intro"]
    assert ("z-tnote",) not in by_p  # skipped cleanly (1:0)
    assert by_p[("z-split",)].edition_segment_ids == ["e-p2a", "e-p2b"]  # 1:2 merged match!
    assert by_p[("z-split",)].confidence >= 0.8


def test_end_to_end_align_bridge_parallel_and_manual_anchors(tmp_path: Path, monkeypatch) -> None:
    data_dir = tmp_path / "data"
    zh_epub = _make_epub(
        tmp_path / "allison_zh.epub",
        "先验演绎研究",
        [
            (
                "intro",
                "导论",
                [
                    "休谟与康德探讨了范畴的规范性地位（A84/B116）。亨利希（Henrich）曾以德意志法律文献加以阐明。",
                    "感性图型使范畴获得实在性并限制范畴（A146/B185）。",
                ],
            ),
            (
                "ch1",
                "第1章 1760年代的分析性形而上学",
                [
                    "康德遵循克鲁修斯（Crusius）区分形式原则与质料原则（U 2:294）。",
                    "最后这一段故意在英文里对应错位测试。",
                ],
            ),
        ],
        lang="zh",
    )
    en_pdf = _make_pdf(
        tmp_path / "allison_en.pdf",
        [
            [
                "Introduction",
                "Kant and Hume examine the normative status of categories (A84/B116), clarified by Henrich.",
                "The schematism gives categories reality and limits them (A146/B185).",
            ],
            [
                "Chapter 1 Analytic Metaphysics in the 1760s",
                "Kant follows Crusius in separating formal and material principles (U 2:294).",
                "Target paragraph intended for manual anchor pinning verification.",
            ],
        ],
        title="Kant's Transcendental Deduction",
    )
    en_epub = _make_epub(
        tmp_path / "allison_en.epub",
        "Kant's Transcendental Deduction",
        [
            (
                "intro",
                "Introduction",
                [
                    "Kant and Hume examine the normative status of categories (A84/B116), clarified by Henrich.",
                    "The schematism gives categories reality and limits them (A146/B185).",
                ],
            ),
            (
                "ch1",
                "Chapter 1 Analytic Metaphysics in the 1760s",
                [
                    "Kant follows Crusius in separating formal and material principles (U 2:294).",
                    "Target paragraph intended for manual anchor pinning verification.",
                ],
            ),
        ],
        lang="en",
    )

    with _client(monkeypatch, data_dir) as client:
        bid = client.post(
            "/api/v1/books/import",
            json={"abs_path": str(zh_epub), "profile": "article"},
        ).json()["book_id"]

        assert client.post(
            f"/api/v1/books/{bid}/editions",
            json={"path": str(en_pdf), "label": "OUP PDF", "short_label": "EN-PDF", "edition_id": "en-pdf", "language": "en"},
        ).status_code == 200
        assert client.post(
            f"/api/v1/books/{bid}/editions",
            json={"path": str(en_epub), "label": "OUP EPUB", "short_label": "EN-EPUB", "edition_id": "en-epub", "language": "en"},
        ).status_code == 200

        # Align primary <-> EN PDF
        res_pdf = client.post(f"/api/v1/books/{bid}/editions/en-pdf/align")
        assert res_pdf.status_code == 200
        assert res_pdf.json()["status"] == "ready"
        assert res_pdf.json()["stats"]["link_count"] >= 4

        # Align primary <-> EN EPUB automatically detects EN PDF as same-language bridge!
        res_epub = client.post(f"/api/v1/books/{bid}/editions/en-epub/align")
        assert res_epub.status_code == 200
        assert res_epub.json()["strategy"] == "same_lang_bridge_dp"

        # Forward /parallel (primary -> en-pdf) & Reverse /parallel (en-pdf -> primary)
        fwd = client.get(f"/api/v1/books/{bid}/parallel?edition=primary&target=en-pdf&start_page=1&end_page=2")
        assert fwd.status_code == 200
        fwd_matches = fwd.json()["matches"]
        assert any("A84/B116" in m["combined_text"] for m in fwd_matches)

        rev = client.get(f"/api/v1/books/{bid}/parallel?edition=en-pdf&target=primary&start_page=1&end_page=2")
        assert rev.status_code == 200
        rev_matches = rev.json()["matches"]
        assert any("规范性地位" in m["combined_text"] for m in rev_matches)

        # Two non-pivot editions blocked in V1 with clear 422
        assert client.get(f"/api/v1/books/{bid}/parallel?edition=en-pdf&target=en-epub&start_page=1&end_page=1").status_code == 422

        # Manual re-anchoring locks link & keeps non-overlapping anchors intact; deleting restores automatic DP.
        zh_segs = client.get(f"/api/v1/books/{bid}/editions/primary/segments").json()["segments"]
        en_segs = client.get(f"/api/v1/books/{bid}/editions/en-pdf/segments").json()["segments"]
        pin_res = client.post(
            f"/api/v1/books/{bid}/editions/en-pdf/anchors",
            json={
                "pivot_segment_ids": [zh_segs[-1]["segment_id"]],
                "edition_segment_ids": [en_segs[-1]["segment_id"]],
            },
        )
        assert pin_res.status_code == 200
        anchor_id = pin_res.json()["anchor"]["anchor_id"]
        assert pin_res.json()["stats"]["locked_count"] == 1

        detail = client.get(f"/api/v1/books/{bid}/editions/en-pdf/alignment?include_links=true").json()
        assert any(lnk["locked"] and lnk["method"] == "manual" for lnk in detail["segment_links"])

        unpin = client.delete(f"/api/v1/books/{bid}/editions/en-pdf/anchors/{anchor_id}")
        assert unpin.status_code == 200
        assert unpin.json()["stats"]["locked_count"] == 0


def test_scan_only_edition_gracefully_defers_alignment(tmp_path: Path, monkeypatch) -> None:
    data_dir = tmp_path / "data"
    zh_pdf = _make_pdf(tmp_path / "zh.pdf", [["Ch 1", "Primary readable body."]], title="ZH Readable")
    scan_pdf = _make_scan_pdf(tmp_path / "en_scan.pdf", page_count=3)

    with _client(monkeypatch, data_dir) as client:
        bid = client.post("/api/v1/books/import", json={"abs_path": str(zh_pdf), "profile": "article"}).json()["book_id"]
        att = client.post(
            f"/api/v1/books/{bid}/editions",
            json={"path": str(scan_pdf), "label": "EN Scan", "short_label": "EN-SCAN", "edition_id": "en-scan", "language": "en"},
        )
        assert att.status_code == 200
        res = client.post(f"/api/v1/books/{bid}/editions/en-scan/align")
        assert res.status_code == 200
        payload = res.json()
        assert payload["status"] == "none"
        assert payload["strategy"] == "scan_only_pending_ocr"
        assert payload["stats"]["link_count"] == 0


def test_heading_fallback_ignores_citation_fragments() -> None:
    from app.pipelines.alignment_engine import _toc_with_heading_fallback

    toc = TocDocument(doc_slot="primary", nodes=[TocNode(node_id="root", title="Book", level=1, start_page=1, end_page=80)])
    segs = SegmentsDocument(
        edition_id="primary",
        segments=[
            SegmentRecord(segment_id="s1", edition_id="primary", source_revision="r1", kind="heading", text="导论", normalized_hash="1", fragments=[SourceSpan(page_num=22)]),
            SegmentRecord(segment_id="s2", edition_id="primary", source_revision="r1", kind="heading", text="第1章 康德在1760年代的形而上学", normalized_hash="2", fragments=[SourceSpan(page_num=34)]),
            SegmentRecord(segment_id="s3", edition_id="primary", source_revision="r1", kind="heading", text="2: 2867–21; 259）", normalized_hash="3", fragments=[SourceSpan(page_num=35)]),
            SegmentRecord(segment_id="s4", edition_id="primary", source_revision="r1", kind="heading", text="第2章 康德的就职论文", normalized_hash="4", fragments=[SourceSpan(page_num=71)]),
        ],
    )
    eff_toc, spans = _toc_with_heading_fallback(toc, segs)
    titles = [n.title for n in eff_toc.nodes]
    assert titles == ["导论", "第1章 康德在1760年代的形而上学", "第2章 康德的就职论文"]
    assert spans is not None and len(spans) == 3
