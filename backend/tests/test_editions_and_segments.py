"""Phase 1 tests for multi-edition attachments, persistent segment IDs, and unified edition routing."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pymupdf
from fastapi.testclient import TestClient

from app.config import get_settings
from app.ingest.segments import build_segments_document
from app.main import create_app
from app.schemas.alignment import AlignmentFile, SegmentGroupLink
from app.schemas.bookpack import BookManifest, DocSlotInfo, PageBlock, PageData, PagesDocument, TocDocument, TocNode
from app.schemas.segments import SegmentsDocument
from app.storage.pack_store import PackStore, payload_digest


def _make_pdf(dest: Path, pages_lines: list[list[str]], *, title: str = "Test Book") -> Path:
    doc = pymupdf.open()
    for lines in pages_lines:
        page = doc.new_page(width=595, height=842)
        y = 72
        for idx, line in enumerate(lines):
            fontsize = 16 if idx == 0 and len(line) < 40 else 11
            page.insert_text((72, y), line, fontsize=fontsize, fontname="helv")
            y += 22
    doc.set_metadata({"title": title, "author": "Henry E. Allison"})
    doc.save(dest)
    doc.close()
    return dest


def _make_en_epub(dest: Path) -> Path:
    container_xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        "<rootfiles><rootfile full-path=\"OEBPS/content.opf\" media-type=\"application/oebps-package+xml\"/></rootfiles>"
        "</container>"
    )
    content_opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        "<dc:title>Kant's Transcendental Deduction</dc:title>"
        "<dc:creator>Henry E. Allison</dc:creator>"
        "<dc:language>en</dc:language>"
        "</metadata>"
        "<manifest>"
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
        "</manifest>"
        '<spine><itemref idref="ch1"/></spine>'
        "</package>"
    )
    nav_xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/ops">'
        "<body><nav epub:type=\"toc\"><ol>"
        '<li><a href="ch1.xhtml">Chapter 1 Introduction</a></li>'
        "</ol></nav></body></html>"
    )
    ch1_xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/ops">'
        "<body>"
        "<h1>Chapter 1 Introduction</h1>"
        "<p>An epistemic condition is necessary for the representation of an object in Kantian philosophy.</p>"
        "</body></html>"
    )
    with zipfile.ZipFile(dest, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container_xml)
        zf.writestr("OEBPS/content.opf", content_opf)
        zf.writestr("OEBPS/nav.xhtml", nav_xhtml)
        zf.writestr("OEBPS/ch1.xhtml", ch1_xhtml)
    return dest


def _client(monkeypatch, data_dir: Path) -> TestClient:
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(data_dir))
    get_settings.cache_clear()
    return TestClient(create_app(), base_url="http://127.0.0.1")


def test_legacy_bookpack_readonly_and_slot_compat(tmp_path: Path, monkeypatch) -> None:
    data_dir = tmp_path / "data"
    primary_pdf = _make_pdf(
        tmp_path / "primary.pdf",
        [["Chapter One", "First sentence continues across page without final period"]],
        title="Legacy Monograph",
    )
    with _client(monkeypatch, data_dir) as client:
        imp = client.post(
            "/api/v1/books/import",
            json={"abs_path": str(primary_pdf), "profile": "article"},
        )
        assert imp.status_code == 200
        bid = imp.json()["book_id"]

        # Simulate a legacy pack created before segments.json & editions[] existed.
        store = PackStore(get_settings())
        seg_path = store.edition_dir(bid, "primary") / "segments.json"
        assert seg_path.is_file()
        seg_path.unlink()
        raw_manifest = json.loads((store.pack_dir(bid) / "manifest.json").read_text(encoding="utf-8"))
        raw_manifest.pop("editions", None)
        raw_manifest.pop("alignment_pivot_id", None)
        raw_manifest["schema_version"] = "1.0.0"
        (store.pack_dir(bid) / "manifest.json").write_text(
            json.dumps(raw_manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        books = client.get("/api/v1/books").json()
        assert books[0]["edition_count"] == 0

        editions = client.get(f"/api/v1/books/{bid}/editions").json()
        assert len(editions) == 1
        assert editions[0]["edition_id"] == "primary"
        assert editions[0]["segment_count"] == 0

        # Read-only segments fallback does not write to disk on legacy bookpack.
        segs = client.get(f"/api/v1/books/{bid}/editions/primary/segments")
        assert segs.status_code == 200
        assert segs.json()["segment_count"] >= 1
        assert not seg_path.exists()

        # Legacy slot behavior preserved (including invalid slot -> 422).
        assert client.get(f"/api/v1/books/{bid}/reflow?slot=primary&start=1&end=1").status_code == 200
        assert client.get(f"/api/v1/books/{bid}/reflow?slot=invalid&start=1&end=1").status_code == 422
        assert client.get(f"/api/v1/books/{bid}/reflow?edition=../bad&start=1&end=1").status_code == 422
        assert client.get(f"/api/v1/books/{bid}/reflow?edition=primary&start=1&end=1").status_code == 200


def test_three_edition_attach_routing_and_delete(tmp_path: Path, monkeypatch) -> None:
    data_dir = tmp_path / "data"
    zh_pdf = _make_pdf(
        tmp_path / "zh_primary.pdf",
        [["Chapter 1", "Primary edition body text discussing epistemic conditions."]],
        title="Kant Transcendental Idealism",
    )
    en_pdf = _make_pdf(
        tmp_path / "en_original.pdf",
        [["Chapter 1", "An epistemic condition is distinct from an ontological condition."]],
        title="Allison Original",
    )
    en_epub = _make_en_epub(tmp_path / "en_epub.epub")

    with _client(monkeypatch, data_dir) as client:
        bid = client.post(
            "/api/v1/books/import",
            json={"abs_path": str(zh_pdf), "profile": "article"},
        ).json()["book_id"]

        # Duplicate SHA256 against primary blocked with 409.
        dup_sha = client.post(
            f"/api/v1/books/{bid}/editions",
            json={"path": str(zh_pdf), "label": "Duplicate", "short_label": "DUP"},
        )
        assert dup_sha.status_code == 409

        # Invalid edition_id blocked with 422.
        bad_id = client.post(
            f"/api/v1/books/{bid}/editions",
            json={"path": str(en_pdf), "label": "Bad", "short_label": "EN-BAD", "edition_id": "primary"},
        )
        assert bad_id.status_code == 422

        # Attach 2nd edition (English PDF).
        r1 = client.post(
            f"/api/v1/books/{bid}/editions",
            json={
                "path": str(en_pdf),
                "label": "English Original (PDF)",
                "short_label": "EN-PDF",
                "edition_id": "en-pdf",
                "language": "en",
                "year": 2004,
            },
        )
        assert r1.status_code == 200
        assert r1.json()["edition"]["edition_id"] == "en-pdf"

        # Duplicate short_label blocked with 409.
        dup_short = client.post(
            f"/api/v1/books/{bid}/editions",
            json={"path": str(en_epub), "label": "English EPUB", "short_label": "en-pdf"},
        )
        assert dup_short.status_code == 409

        # Attach 3rd edition (English EPUB).
        r2 = client.post(
            f"/api/v1/books/{bid}/editions",
            json={
                "path": str(en_epub),
                "label": "English Original (EPUB)",
                "short_label": "EN-EPUB",
                "edition_id": "en-epub",
                "language": "en",
            },
        )
        assert r2.status_code == 200
        assert r2.json()["edition"]["source_type"] == "epub"

        editions = client.get(f"/api/v1/books/{bid}/editions").json()
        assert [e["edition_id"] for e in editions] == ["primary", "en-pdf", "en-epub"]

        books = client.get("/api/v1/books").json()
        assert books[0]["edition_count"] == 2

        # Unified edition routing across pdf, toc, page, reflow, search.
        assert client.get(f"/api/v1/books/{bid}/pdf?edition=en-pdf").status_code == 200
        assert client.get(f"/api/v1/books/{bid}/pdf?edition=en-epub").status_code == 400
        assert client.get(f"/api/v1/books/{bid}/toc?edition=en-epub").json()["doc_slot"] == "en-epub"
        assert client.get(f"/api/v1/books/{bid}/pages/1?edition=en-pdf").status_code == 200

        reflow_en = client.get(f"/api/v1/books/{bid}/reflow?edition=en-pdf&start=1&end=5").json()
        assert reflow_en[0]["blocks"][0]["segment_id"].startswith("seg_")

        search_en = client.get(f"/api/v1/books/{bid}/search?edition=en-pdf&q=ontological").json()
        assert len(search_en) == 1
        assert "ontological" in search_en[0]["snippet"]

        # Delete edition removes pack subdir without touching original source files.
        assert client.delete(f"/api/v1/books/{bid}/editions/primary").status_code == 422
        assert client.delete(f"/api/v1/books/{bid}/editions/en-pdf").status_code == 200
        assert en_pdf.is_file()
        assert [e["edition_id"] for e in client.get(f"/api/v1/books/{bid}/editions").json()] == ["primary", "en-epub"]


def test_cross_page_continuation_merges_into_single_segment(tmp_path: Path, monkeypatch) -> None:
    data_dir = tmp_path / "data"
    pdf_path = _make_pdf(
        tmp_path / "cross_page.pdf",
        [
            ["Chapter 1", "This opening clause crosses the boundary without ending"],
            ["and finishes cleanly on the second page."],
        ],
        title="Cross Page Test",
    )
    with _client(monkeypatch, data_dir) as client:
        bid = client.post(
            "/api/v1/books/import",
            json={"abs_path": str(pdf_path), "profile": "article"},
        ).json()["book_id"]

        segs = client.get(f"/api/v1/books/{bid}/editions/primary/segments").json()["segments"]
        body_segs = [s for s in segs if s["kind"] == "paragraph"]
        assert len(body_segs) == 1
        seg = body_segs[0]
        assert len(seg["fragments"]) == 2
        f0, f1 = seg["fragments"]
        assert (f0["page_num"], f1["page_num"]) == (1, 2)
        assert f0["char_start"] == 0 and f1["char_start"] > f0["char_end"]
        assert f1["char_end"] == len(seg["text"])
        assert seg["text"][f1["char_start"] : f1["char_end"]] == f1["text"]
        assert f0["block_ids"] and f1["block_ids"]

        reflow = client.get(f"/api/v1/books/{bid}/reflow?start=1&end=2").json()
        b_p1 = [b for b in reflow[0]["blocks"] if b["kind"] == "paragraph"][0]
        b_p2 = [b for b in reflow[1]["blocks"] if b["kind"] == "paragraph"][0]
        assert b_p2["continued_from_prev"] is True
        assert b_p1["segment_id"] == seg["segment_id"] == b_p2["segment_id"]
        assert b_p1["fragment_index"] == 0 and b_p2["fragment_index"] == 1
        assert b_p1["fragment_count"] == b_p2["fragment_count"] == 2


def test_segment_reconcile_preserves_uuids_and_flags_split_stale(tmp_path: Path, monkeypatch) -> None:
    data_dir = tmp_path / "data"
    doc = DocSlotInfo(
        slot="primary",
        source_type="epub",
        abs_path=str(tmp_path / "sample.epub"),
        sha256="a" * 64,
        file_size_bytes=123,
        language="en",
        page_count=1,
        has_text_layer=True,
        extracted_at="2026-12-18T00:00:00+00:00",
    )
    toc = TocDocument(doc_slot="primary", nodes=[TocNode(node_id="n1", title="Ch 1", level=1, start_page=1, end_page=1)])

    p_init = PagesDocument(
        doc_slot="primary",
        page_count=1,
        pages=[
            PageData(
                page_num=1,
                page_label="1",
                width_pt=600,
                height_pt=800,
                chapter_node_id="n1",
                text="Alpha paragraph. Beta paragraph needs careful reading across versions.",
                blocks=[
                    PageBlock(block_id="p1-b1", kind="paragraph", text="Alpha paragraph.", bbox=[0.1, 0.1, 0.9, 0.2]),
                    PageBlock(
                        block_id="p1-b2",
                        kind="paragraph",
                        text="Beta paragraph needs careful reading across versions.",
                        bbox=[0.1, 0.3, 0.9, 0.4],
                    ),
                ],
            )
        ],
    )
    seg_v1 = build_segments_document("primary", doc, p_init, toc)
    id_alpha, id_beta = seg_v1.segments[0].segment_id, seg_v1.segments[1].segment_id

    # Shift p1-r2 -> p1-r3 by inserting a paragraph before Beta: Beta keeps its UUID!
    p_shifted = PagesDocument(
        doc_slot="primary",
        page_count=1,
        pages=[
            PageData(
                page_num=1,
                page_label="1",
                width_pt=600,
                height_pt=800,
                chapter_node_id="n1",
                text="Alpha paragraph. Inserted note paragraph. Beta paragraph needs careful reading across versions.",
                blocks=[
                    PageBlock(block_id="p1-b1", kind="paragraph", text="Alpha paragraph.", bbox=[0.1, 0.1, 0.9, 0.2]),
                    PageBlock(
                        block_id="p1-b2",
                        kind="paragraph",
                        text="Inserted note paragraph.",
                        bbox=[0.1, 0.22, 0.9, 0.28],
                    ),
                    PageBlock(
                        block_id="p1-b3",
                        kind="paragraph",
                        text="Beta paragraph needs careful reading across versions.",
                        bbox=[0.1, 0.3, 0.9, 0.4],
                    ),
                ],
            )
        ],
    )
    seg_v2 = build_segments_document("primary", doc, p_shifted, toc, prev_doc=seg_v1)
    assert seg_v2.segments[0].segment_id == id_alpha
    assert seg_v2.segments[2].segment_id == id_beta
    assert seg_v2.segments[2].fragments[0].reflow_block_id == "p1-r3"
    assert not any(s.stale for s in seg_v2.segments)

    # Split Beta into two paragraphs: new segments get new UUIDs, stale=True, and migration reason=="split".
    p_split = PagesDocument(
        doc_slot="primary",
        page_count=1,
        pages=[
            PageData(
                page_num=1,
                page_label="1",
                width_pt=600,
                height_pt=800,
                chapter_node_id="n1",
                text="Alpha paragraph. Inserted note paragraph. Beta paragraph needs careful reading. across versions.",
                blocks=[
                    PageBlock(block_id="p1-b1", kind="paragraph", text="Alpha paragraph.", bbox=[0.1, 0.1, 0.9, 0.2]),
                    PageBlock(
                        block_id="p1-b2",
                        kind="paragraph",
                        text="Inserted note paragraph.",
                        bbox=[0.1, 0.22, 0.9, 0.28],
                    ),
                    PageBlock(
                        block_id="p1-b3",
                        kind="paragraph",
                        text="Beta paragraph needs careful reading",
                        bbox=[0.1, 0.3, 0.9, 0.34],
                    ),
                    PageBlock(
                        block_id="p1-b4",
                        kind="paragraph",
                        text="across versions.",
                        bbox=[0.1, 0.36, 0.9, 0.4],
                    ),
                ],
            )
        ],
    )
    seg_v3 = build_segments_document("primary", doc, p_split, toc, prev_doc=seg_v2)
    split_mig = [m for m in seg_v3.migrations if m.old_segment_id == id_beta][0]
    assert split_mig.reason == "split"
    assert len(split_mig.new_segment_ids) == 2
    assert id_beta not in split_mig.new_segment_ids
    assert all(s.stale for s in seg_v3.segments[-2:])

    # End-to-end rebuild endpoint marks affected alignment links & manifest alignment stale.
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(data_dir))
    get_settings.cache_clear()
    primary_pdf = _make_pdf(
        tmp_path / "rebuild_primary.pdf",
        [["Chapter 1", "Primary paragraph one.", "Primary paragraph two splits cleanly later."]],
        title="Rebuild Check",
    )
    ed_pdf = _make_pdf(
        tmp_path / "rebuild_en.pdf",
        [["Chapter 1", "English counterpart paragraph one."]],
        title="Rebuild EN",
    )
    with _client(monkeypatch, data_dir) as client:
        bid = client.post("/api/v1/books/import", json={"abs_path": str(primary_pdf), "profile": "article"}).json()["book_id"]
        att = client.post(
            f"/api/v1/books/{bid}/editions",
            json={"path": str(ed_pdf), "label": "English", "short_label": "EN-ALT", "edition_id": "en"},
        )
        assert att.status_code == 200
        store = PackStore(get_settings())
        p_seg = store.get_segments(bid, "primary")
        e_seg = store.get_segments(bid, "en")
        assert p_seg is not None and e_seg is not None
        target_sid = p_seg.segments[-1].segment_id
        store.save_edition_alignment(
            bid,
            "en",
            AlignmentFile(
                pivot_edition_id="primary",
                target_edition_id="en",
                segment_links=[
                    SegmentGroupLink(
                        link_id="lnk-1",
                        pivot_segment_ids=[target_sid],
                        edition_segment_ids=[e_seg.segments[-1].segment_id],
                        confidence=0.95,
                    )
                ],
            ),
        )
        # Split the last page block with a clear paragraph gap so reflow emits two blocks.
        pages_doc = store.get_pages(bid, "primary")
        last_blk = pages_doc.pages[0].blocks[-1]
        y0, y1 = last_blk.bbox[1], last_blk.bbox[3]
        pages_doc.pages[0].blocks[-1] = PageBlock(
            block_id=last_blk.block_id,
            kind="paragraph",
            text="Primary paragraph two",
            bbox=[last_blk.bbox[0], y0, last_blk.bbox[2], y1],
        )
        pages_doc.pages[0].blocks.append(
            PageBlock(
                block_id="p1-split",
                kind="paragraph",
                text="splits cleanly later.",
                bbox=[last_blk.bbox[0], y1 + 0.05, last_blk.bbox[2], y1 + 0.07],
            )
        )
        pages_doc.payload_sha256 = payload_digest(pages_doc)
        store.save_pages(bid, pages_doc, "primary")

        rebuilt = client.post(f"/api/v1/books/{bid}/editions/primary/segments/rebuild")
        assert rebuilt.status_code == 200
        assert store.get_edition_alignment(bid, "en").segment_links[0].stale is True
        manifest = store.get_manifest(bid)
        assert manifest.editions[0].alignment.status == "stale"


def test_pack_zip_roundtrip_and_tamper_check_with_three_editions(tmp_path: Path, monkeypatch) -> None:
    data_a = tmp_path / "data_a"
    data_b = tmp_path / "data_b"
    p_pdf = _make_pdf(tmp_path / "p.pdf", [["Ch 1", "Primary body"]], title="Roundtrip")
    e_pdf = _make_pdf(tmp_path / "e.pdf", [["Ch 1", "English body"]], title="Roundtrip EN")
    e_epub = _make_en_epub(tmp_path / "e.epub")

    with _client(monkeypatch, data_a) as client_a:
        bid = client_a.post("/api/v1/books/import", json={"abs_path": str(p_pdf), "profile": "article"}).json()["book_id"]
        r1 = client_a.post(
            f"/api/v1/books/{bid}/editions",
            json={"path": str(e_pdf), "label": "EN PDF", "short_label": "EN-PDF", "edition_id": "en-pdf"},
        )
        assert r1.status_code == 200
        r2 = client_a.post(
            f"/api/v1/books/{bid}/editions",
            json={"path": str(e_epub), "label": "EN EPUB", "short_label": "EPUB", "edition_id": "en-epub"},
        )
        assert r2.status_code == 200
        exported = client_a.get(f"/api/v1/books/{bid}/export-pack")
        assert exported.status_code == 200
        zip_path = tmp_path / "backup.zip"
        zip_path.write_bytes(exported.content)

    # Restore cleanly into a fresh library.
    with _client(monkeypatch, data_b) as client_b:
        restored = client_b.post(
            "/api/v1/books/import-pack",
            content=zip_path.read_bytes(),
            headers={"content-type": "application/zip"},
        )
        assert restored.status_code == 200
        editions = client_b.get(f"/api/v1/books/{bid}/editions").json()
        assert [e["edition_id"] for e in editions] == ["primary", "en-pdf", "en-epub"]

    # Tampered edition pages.json inside ZIP must be rejected on import.
    bad_zip = tmp_path / "tampered.zip"
    with zipfile.ZipFile(zip_path) as zin, zipfile.ZipFile(bad_zip, "w") as zout:
        for info in zin.infolist():
            raw = zin.read(info.filename)
            if info.filename.endswith("/editions/en-pdf/pages.json"):
                parsed = json.loads(raw.decode("utf-8"))
                parsed["pages"][0]["text"] = "TAMPERED TEXT"
                raw = json.dumps(parsed).encode("utf-8")
            zout.writestr(info, raw)

    data_c = tmp_path / "data_c"
    with _client(monkeypatch, data_c) as client_c:
        rejected = client_c.post(
            "/api/v1/books/import-pack",
            content=bad_zip.read_bytes(),
            headers={"content-type": "application/zip"},
        )
        assert rejected.status_code == 422


def test_junk_toc_block_chapter_switch_footnote_and_quote_continuation():
    junk_toc = TocDocument(
        doc_slot="primary",
        nodes=[
            TocNode(node_id=f"j-{i}", title=f"Image {i:04d}", level=1, start_page=i, end_page=i)
            for i in range(1, 16)
        ],
    )
    # Also attach a real chapter TOC separately for block-level switching check
    real_toc = TocDocument(
        doc_slot="primary",
        nodes=[
            TocNode(node_id="ch-01", title="Introduction", level=1, start_page=1, end_page=2),
            TocNode(node_id="ch-02", title="Chapter 1", level=1, start_page=2, end_page=3),
            TocNode(node_id="ch-02-01", title="Section 1.1", level=2, start_page=2, end_page=3),
        ],
    )
    pages_doc = PagesDocument(
        doc_slot="primary",
        source_pdf_sha256="f" * 64,
        page_count=3,
        pages=[
            PageData(
                page_num=1,
                page_label="1",
                chapter_node_id="j-1",
                width_pt=460,
                height_pt=640,
                text="",
                blocks=[
                    PageBlock(block_id="b1", text="Introduction", bbox=[0.12, 0.10, 0.45, 0.135]),
                    PageBlock(block_id="b1p", text="This introductory sentence finishes cleanly on page one before the next paragraph.", bbox=[0.12, 0.17, 0.88, 0.19]),
                    PageBlock(block_id="b2", text="Kant begins his systematic philosophical defense of ob-", bbox=[0.16, 0.23, 0.88, 0.25]),
                    PageBlock(block_id="fn1", text="1 Bottom page footnote should not block body merge.", bbox=[0.12, 0.85, 0.82, 0.864]),
                ],
            ),
            PageData(
                page_num=2,
                page_label="2",
                chapter_node_id="j-2",
                width_pt=460,
                height_pt=640,
                text="",
                blocks=[
                    PageBlock(block_id="b3", text="scurities in the Critique.", bbox=[0.12, 0.10, 0.55, 0.12]),
                    PageBlock(block_id="b4", text="Section 1.1", bbox=[0.12, 0.18, 0.42, 0.21]),
                    PageBlock(block_id="b5", text="A sub-section paragraph ends cleanly on this line.", bbox=[0.12, 0.24, 0.85, 0.26]),
                    PageBlock(block_id="b6a", text="“Space is not an empirical concept which", bbox=[0.18, 0.30, 0.80, 0.318]),
                    PageBlock(block_id="b6b", text="has been drawn from any outer intuition,", bbox=[0.18, 0.326, 0.78, 0.344]),
                ],
            ),
            PageData(
                page_num=3,
                page_label="3",
                chapter_node_id="j-3",
                width_pt=460,
                height_pt=640,
                text="",
                blocks=[
                    PageBlock(block_id="b7a", text="derived from any outer intuition, but is an a priori", bbox=[0.18, 0.10, 0.78, 0.118]),
                    PageBlock(block_id="b7b", text="representation derived from outer experience.”", bbox=[0.18, 0.126, 0.72, 0.144]),
                    PageBlock(block_id="b8", text="Following this claim, Kant turns to synthetic geometry.", bbox=[0.12, 0.18, 0.85, 0.20]),
                ],
            ),
        ],
    )
    doc_info = DocSlotInfo(
        slot="primary",
        abs_path="/tmp/dummy.pdf",
        sha256="f" * 64,
        page_count=3,
        file_size_bytes=1234,
        extracted_at="2026-12-01T00:00:00Z",
        has_text_layer=True,
        language="en",
        source_type="pdf",
    )
    # Junk TOC is filtered -> chapter_node_id fallback j-1/j-2 must not leak into segments
    segs_junk = build_segments_document("primary", doc_info, pages_doc, junk_toc)
    assert all(not (s.chapter_id or "").startswith("j-") for s in segs_junk.segments)

    # Real TOC: p.1->p.2 hyphen continuation stays in ch-01 and de-hyphenates without char overlap,
    # Section 1.1 switches mid-page to ch-02-01, and quote continues across p.2->p.3!
    segs_real = build_segments_document("primary", doc_info, pages_doc, real_toc)
    merged = [s for s in segs_real.segments if "obscurities" in s.text][0]
    assert merged.chapter_id == "ch-01"
    assert len(merged.fragments) == 2
    assert merged.fragments[0].char_end <= merged.fragments[1].char_start

    sub_para = [s for s in segs_real.segments if "sub-section paragraph" in s.text][0]
    assert sub_para.chapter_id == "ch-02-01"

    quote_seg = [s for s in segs_real.segments if "Space is not an empirical" in s.text][0]
    assert quote_seg.kind == "quote"
    assert "outer experience." in quote_seg.text and len(quote_seg.fragments) == 2

