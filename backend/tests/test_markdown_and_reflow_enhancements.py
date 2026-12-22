"""Tests for native Markdown import, scholarly drafts, inline styles, and PDF reflow overlays."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from fastapi.testclient import TestClient
import pymupdf
import pytest

from app.config import get_settings
from app.ingest.markdown_extractor import (
    build_pdf_overlay_from_markdown,
    extract_markdown_book,
    parse_markdown_inline,
)
from app.ingest.pdf_extractor import extract_pdf_book
from app.ingest.reflow import build_reflow_page
from app.main import create_app
from app.schemas.bookpack import PAGE_EXTRACTION_VERSION, PageBlock, PageData, PagesDocument
from app.storage.pack_store import PackStore
from app.storage.page_integrity import validate_pages


SCHOLARLY_SAMPLE = """<a id="book"></a>

<!-- structure-node id=book kind=book -->

# 康德的先验演绎：测试稿

![Cover_Page](<结构准备/EPUB原文/OEBPS/Images/cover.jpeg>)

<!-- structure-node id=c01 kind=chapter -->

## 第1章 认识与制作

<!-- pdf-page 1 -->

康德在《纯粹理性批判》（*Critique of Pure Reason*）中指出，**演绎**关乎“形而上学的形而上学”（Br 10: 269<sub>32–3</sub>; 181）。<a id="ref-c01-n001"></a>[〔1〕](#note-c01-n001) 这段论述涵盖全部<!-- pdf-page 2 -->主题，并援引如下命题：

> 显象可能……与知性统一条件并不一致。（A90/B122）

核心要点如下：

- 第一点：*先验统觉*的统一
- 第二点：与 GFM 脚注[^g1]衔接

| 栏目 | 含义 |
| --- | --- |
| A版 | 1781年初版 |
| B版 | 1787年二版 |

<!-- structure-node id=notes-c01 kind=notes -->

### 注释

<a id="note-c01-n001"></a>[1.](#ref-c01-n001) 见 *Prolegomena*，以及 `AA 10: 131`。

[^g1]: 这是一条标准 GFM 脚注说明。
"""


def _make_styled_pdf(path: Path) -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=420, height=595)
    # Normal + italic + bold + superscript footnote mark on the same line
    page.insert_text((50, 100), "Why are German ", fontname="helv", fontsize=11)
    page.insert_text((135, 100), "idealists", fontname="hebo", fontsize=11)
    page.insert_text((185, 100), " reading ", fontname="helv", fontsize=11)
    page.insert_text((230, 100), "Critique", fontname="heit", fontsize=11)
    page.insert_text((272, 95), "1", fontname="helv", fontsize=7)
    page.insert_text((50, 120), "This line ends with a trans-", fontname="helv", fontsize=11)
    page.insert_text((50, 136), "cendental argument.", fontname="helv", fontsize=11)

    p2 = doc.new_page(width=420, height=595)
    p2.insert_text((50, 100), "Second page plain content for testing.", fontname="helv", fontsize=11)
    doc.save(path)
    doc.close()
    return path


def test_parse_markdown_inline_styles_and_bounds() -> None:
    plain, spans = parse_markdown_inline(
        "《批判》（*Critique of Pure Reason*）与**演绎**，Br 10: 269<sub>32–3</sub> 及 `AA 10`。"
    )
    assert "*" not in plain
    assert "<sub>" not in plain
    assert "`" not in plain
    texts_by_style = {(s.style, plain[s.start : s.end]) for s in spans}
    assert ("em", "Critique of Pure Reason") in texts_by_style
    assert ("strong", "演绎") in texts_by_style
    assert ("sub", "32–3") in texts_by_style
    assert ("code", "AA 10") in texts_by_style
    for s in spans:
        assert 0 <= s.start < s.end <= len(plain)


def test_extract_scholarly_markdown_draft(tmp_path: Path) -> None:
    md_file = tmp_path / "draft.md"
    md_file.write_text(SCHOLARLY_SAMPLE, encoding="utf-8")

    extracted, notes_by_page = extract_markdown_book(md_file)
    assert extracted.manifest.primary_doc.source_type == "markdown"
    assert extracted.manifest.primary_doc.toc_source == "markdown_headings"
    assert extracted.manifest.title == "康德的先验演绎：测试稿"
    assert extracted.toc.nodes

    # Placeholder cover image and HTML anchors must be stripped cleanly
    all_text = "\n".join(p.text for p in extracted.pages.pages)
    assert "Cover_Page" not in all_text
    assert "<a id=" not in all_text
    assert "<!-- pdf-page" not in all_text
    assert "structure-node" not in all_text
    assert "全部主题" in all_text

    # Inline styles, list_item, quote, table, footnote preserved
    all_blocks = [b for p in extracted.pages.pages for b in p.blocks]
    kinds = {b.kind for b in all_blocks}
    assert {"heading", "paragraph", "quote", "list_item", "table", "footnote"}.issubset(kinds)
    table_blk = next(b for b in all_blocks if b.kind == "table")
    assert table_blk.table_rows == [["栏目", "含义"], ["A版", "1781年初版"], ["B版", "1787年二版"]]

    # Bidirectional notes + GFM footnote captured as markdown_note
    flat_notes = [n for items in notes_by_page.values() for n in items]
    labels = {n.label for n in flat_notes}
    assert "1" in labels
    assert "g1" in labels
    assert all(n.source == "markdown_note" for n in flat_notes)


def test_legacy_pages_digest_backwards_compatibility() -> None:
    """Old pages.json without new optional PageBlock fields must still pass validate_pages."""
    legacy_payload = {
        "extractor_version": PAGE_EXTRACTION_VERSION,
        "source_sha256": "abc123",
        "doc_slot": "primary",
        "page_count": 1,
        "pages": [
            {
                "page_num": 1,
                "page_label": "1",
                "width_pt": 420.0,
                "height_pt": 595.0,
                "chapter_node_id": None,
                "text": "Hello world.",
                "blocks": [
                    {
                        "block_id": "p1-b01",
                        "kind": "paragraph",
                        "text": "Hello world.",
                        "bbox": [0.1, 0.1, 0.9, 0.2],
                    }
                ],
            }
        ],
    }
    legacy_json = json.dumps(legacy_payload, separators=(",", ":"), ensure_ascii=False)
    # Match Pydantic's default compact serialization without new fields
    doc = PagesDocument.model_validate(legacy_payload)
    old_dump = doc.model_dump_json(
        exclude={"payload_sha256": True, "pages": {"__all__": {"blocks": {"__all__": {"level", "inline_styles", "table_rows"}}}}}
    )
    doc.payload_sha256 = hashlib.sha256(old_dump.encode()).hexdigest()
    # Must validate successfully!
    validate_pages(doc, "abc123", 1, has_text=True, expected_slot="primary")
    assert legacy_json

    # Anti-vacuous: mutating 1 character in text must fail validation
    tampered = doc.model_copy(deep=True)
    tampered.pages[0].text = "Hello worlD."
    tampered.pages[0].blocks[0].text = "Hello worlD."
    with pytest.raises(ValueError):
        validate_pages(tampered, "abc123", 1, has_text=True, expected_slot="primary")


def test_pdf_inline_style_extraction_and_reflow_mapping(tmp_path: Path) -> None:
    pdf_path = _make_styled_pdf(tmp_path / "styled.pdf")
    extracted = extract_pdf_book(pdf_path)
    p1 = extracted.pages.pages[0]
    all_styles = [
        (sp.style, blk.text[sp.start : sp.end])
        for blk in p1.blocks
        for sp in (blk.inline_styles or [])
    ]
    assert any(st == "em" and "Critique" in txt for st, txt in all_styles)
    assert any(st == "strong" and "idealists" in txt for st, txt in all_styles)
    assert any(st == "sup" and txt.strip() == "1" for st, txt in all_styles)

    reflowed, _ = build_reflow_page(p1)
    rf_styles = [
        (sp.style, blk.text[sp.start : sp.end])
        for blk in reflowed.blocks
        for sp in blk.inline_styles
    ]
    assert any(st == "em" and "Critique" in txt for st, txt in rf_styles)
    assert any(st == "sup" and txt.strip() == "1" for st, txt in rf_styles)
    for blk in reflowed.blocks:
        for sp in blk.inline_styles:
            assert 0 <= sp.start < sp.end <= len(blk.text)


def test_markdown_import_upload_refresh_and_pdf_overlay_api(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "packs"))
    get_settings.cache_clear()
    app = create_app()
    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        # 1. Binary fake .md must be rejected with 422
        bad = client.post(
            "/api/v1/books/import-file?profile=auto",
            content=b"\x00\x01\x02fake-binary",
            headers={"Content-Type": "text/markdown; charset=utf-8", "X-PDF-Name": "fake.md"},
        )
        assert bad.status_code == 422

        # 2. Import real .md via path and verify reflow + notes + refresh-source
        md_path = tmp_path / "kant_draft.md"
        md_path.write_text(SCHOLARLY_SAMPLE, encoding="utf-8")
        imp = client.post("/api/v1/books/import", json={"abs_path": str(md_path)})
        assert imp.status_code == 200, imp.text
        md_book_id = imp.json()["book_id"]

        rf = client.get(f"/api/v1/books/{md_book_id}/reflow?start=1&end=5")
        assert rf.status_code == 200, rf.text
        rf_pages = rf.json()
        assert any(b["kind"] == "table" for p in rf_pages for b in p["blocks"])
        assert any(p.get("notes") for p in rf_pages)

        # Update .md in place -> refresh-source picks up change
        md_path.write_text(SCHOLARLY_SAMPLE + "\n\n新增校订段落。\n", encoding="utf-8")
        th = client.get(f"/api/v1/books/{md_book_id}/text-health")
        assert th.status_code == 200 and th.json()["can_refresh_source"] is True
        refreshed = client.post(f"/api/v1/books/{md_book_id}/refresh-source")
        assert refreshed.status_code == 200 and refreshed.json()["changed"] is True

        # 3. Import PDF and bind/refresh/detach Markdown reflow overlay
        pdf_path = _make_styled_pdf(tmp_path / "orig.pdf")
        p_imp = client.post("/api/v1/books/import", json={"abs_path": str(pdf_path)})
        assert p_imp.status_code == 200, p_imp.text
        pdf_book_id = p_imp.json()["book_id"]

        ov = client.post(
            f"/api/v1/books/{pdf_book_id}/reflow-overlay",
            json={"abs_path": str(md_path)},
        )
        assert ov.status_code == 200, ov.text
        assert ov.json()["page_mapped"] is True

        # Reflow now serves mapped Markdown overlay (page 1 has table/quote/styles, page 2 has 新增校订段落)
        ov_rf = client.get(f"/api/v1/books/{pdf_book_id}/reflow?start=1&end=2")
        assert ov_rf.status_code == 200
        assert "新增校订段落" in "\n".join(b["text"] for b in ov_rf.json()[1]["blocks"])

        # Attach markdown as parallel edition works too
        ed_md = tmp_path / "en_note.md"
        ed_md.write_text("# English Note\n\nThis is a clean *English* edition.\n", encoding="utf-8")
        att = client.post(
            f"/api/v1/books/{pdf_book_id}/editions",
            json={"path": str(ed_md), "label": "English MD", "short_label": "MD", "language": "en"},
        )
        assert att.status_code == 200, att.text
        assert att.json()["edition"]["source_type"] == "markdown"

        # Detach overlay restores native PDF reflow without corrupting pages.json
        det = client.delete(f"/api/v1/books/{pdf_book_id}/reflow-overlay")
        assert det.status_code == 200 and det.json()["detached"] is True
        after_rf = client.get(f"/api/v1/books/{pdf_book_id}/reflow?start=1&end=2")
        assert after_rf.status_code == 200
        assert "新增校订段落" not in "\n".join(b["text"] for b in after_rf.json()[1]["blocks"])
        assert "Second page plain content" in "\n".join(b["text"] for b in after_rf.json()[1]["blocks"])

    # Ensure build_pdf_overlay_from_markdown unmapped mode works cleanly
    unmapped_md = tmp_path / "plain_unmapped.md"
    unmapped_md.write_text("# Title\n\nParagraph without page comments.\n", encoding="utf-8")
    ov_doc, _, _, mapped = build_pdf_overlay_from_markdown(
        unmapped_md, pdf_page_count=5, doc_slot="primary", source_sha256="sha"
    )
    assert mapped is False and ov_doc.page_count == 1


def test_p0_and_p1_qa_regressions_markdown_styles_and_overlay(tmp_path: Path, monkeypatch) -> None:
    import zipfile
    import pymupdf
    from app.ingest.markdown_extractor import extract_markdown_book
    from app.ingest.notes_resolver import resolve_page_notes
    from app.ingest.pdf_extractor import extract_pdf_book
    from app.ingest.reflow import build_reflow_page
    from app.schemas.bookpack import PageBlock, PageData, TocDocument
    from app.storage.pack_store import BackupConflict, PackStore

    # P0-01: page comment + blockquote on the same line must terminate and parse quote cleanly
    quote_md = tmp_path / "quote_comment.md"
    quote_md.write_text("# 标题\n\n<!-- pdf-page 2 --> > 引用正文\n\n后文。\n", encoding="utf-8")
    extracted_q, _ = extract_markdown_book(quote_md)
    q_blocks = [b for p in extracted_q.pages.pages for b in p.blocks if b.kind == "quote"]
    assert q_blocks and q_blocks[0].text == "引用正文"

    # P1-09: reject late NUL bytes and invalid UTF-8 strictly
    late_nul_md = tmp_path / "late_nul.md"
    late_nul_md.write_bytes(b"a" * 8192 + b"\x00\xff")
    with pytest.raises(ValueError):
        extract_markdown_book(late_nul_md)
    bad_utf8_md = tmp_path / "bad_utf8.md"
    bad_utf8_md.write_bytes(b"\xff\xfe\xff\x80")
    with pytest.raises(ValueError):
        extract_markdown_book(bad_utf8_md)

    # P1-10: split-line note anchor, duplicate displayed label, duplicate key text/page consistency, 译注 backref
    notes_md = tmp_path / "notes_edge.md"
    notes_md.write_text(
        "<!-- pdf-page 1 -->\n"
        '正文含<a id="ref-a"></a>[〔1〕](#note-a)与<a id="ref-b"></a>[〔1〕](#note-b)以及<a id="ref-t1"></a>[〔译注1〕](#note-t1)。\n\n'
        "<!-- structure-node id=notes kind=notes -->\n"
        "<!-- pdf-page 2 -->\n"
        '<a id="note-a"></a>\n'
        "[1.](#ref-a) 第一条同号注。\n\n"
        '<a id="note-b"></a>[1.](#ref-b) 第二条同号注。\n\n'
        '<a id="note-t1"></a>[〔译注1〕](#ref-t1) 译注内容。\n\n'
        "<!-- pdf-page 3 -->\n"
        '<a id="note-a"></a>[1.](#ref-a) 重复覆盖注。\n',
        encoding="utf-8",
    )
    ext_n, notes_by_pg = extract_markdown_book(notes_md)
    p1_notes = notes_by_pg.get(1, [])
    assert len(p1_notes) == 3
    texts = {n.text for n in p1_notes}
    assert "第一条同号注。" in texts
    assert "第二条同号注。" in texts
    assert "译注内容。" in texts
    # 译注 backref on notes page (use build_epub_reflow_page matching /reflow for markdown)
    from app.ingest.reflow import build_epub_reflow_page
    p2_reflow = build_epub_reflow_page(ext_n.pages.pages[1])
    p2_resolved = resolve_page_notes(
        book_id="b",
        source_sha256="s",
        page_num=2,
        reflow_blocks=p2_reflow.blocks,
        pages_doc=ext_n.pages,
        toc=TocDocument(nodes=[]),
        stored_epub_notes=notes_by_pg.get(2),
        all_epub_notes=notes_by_pg,
    )
    assert any(n.source == "endnote_backref" and n.label == "译注1" for n in p2_resolved)

    # P1-11: majority-bold paragraph keeps strong spans; _physical_lines preserves inline styles
    bold_pdf = tmp_path / "mostly_bold.pdf"
    doc = pymupdf.open()
    pg = doc.new_page()
    x = 60.0
    for txt, font in [("This is ", "helv"), ("mostly bold language inside the sentence", "hebo"), (" today.", "helv")]:
        pg.insert_text((x, 150), txt, fontname=font, fontsize=12)
        x += pymupdf.get_text_length(txt, fontname=font, fontsize=12)
    pg.insert_text((60, 220), "Ordinary text for calibration in this paragraph.", fontsize=12)
    doc.save(bold_pdf)
    doc.close()
    bold_extracted = extract_pdf_book(bold_pdf)
    p0_blocks = bold_extracted.pages.pages[0].blocks
    mostly_bold_blk = next(b for b in p0_blocks if "mostly bold" in b.text)
    assert mostly_bold_blk.kind == "paragraph"
    assert mostly_bold_blk.inline_styles and any(sp.style == "strong" for sp in mostly_bold_blk.inline_styles)

    a = PageBlock(block_id="a", bbox=[0.15, 0.3, 0.45, 0.32], text="The italic passage", inline_styles=[{"start": 4, "end": 10, "style": "em"}])
    b = PageBlock(block_id="b", bbox=[0.46, 0.3, 0.70, 0.32], text="has strong words.", inline_styles=[{"start": 4, "end": 10, "style": "strong"}])
    merged_rp = build_reflow_page(PageData(page_num=1, page_label="1", width_pt=500, height_pt=700, text=a.text + " " + b.text, blocks=[a, b]))[0]
    assert {sp.style for sp in merged_rp.blocks[0].inline_styles} == {"em", "strong"}

    # API-level P0-02, P1-01(unmapped OOB), P1-02(gap search), P1-03(translate overlay), P1-04(rollback), P1-05(zip tamper), P1-06(pdf refresh), P1-08(symlink)
    data_dir = tmp_path / "data"
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(data_dir))
    monkeypatch.setenv("SCHOLIUM_LLM_PROVIDER", "mock")
    from app.config import get_settings
    from app.main import create_app
    from fastapi.testclient import TestClient

    get_settings.cache_clear()
    app = create_app()
    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        pdf_path = _make_styled_pdf(tmp_path / "book3.pdf")
        # Add 3rd page for gap test
        d = pymupdf.open(pdf_path)
        p3 = d.new_page()
        p3.insert_text((60, 100), "Third page native gamma text.", fontsize=12)
        d.save(tmp_path / "book3_full.pdf")
        d.close()
        full_pdf = tmp_path / "book3_full.pdf"

        imp = client.post("/api/v1/books/import", json={"abs_path": str(full_pdf)})
        assert imp.status_code == 200
        bid = imp.json()["book_id"]
        store = PackStore(get_settings())

        # P0-02: reject binding markdown placed inside bookpack dir
        pack_md = store.pack_dir(bid) / "original.md"
        pack_md.write_text("# Inside\n\nShould not be deleted.\n", encoding="utf-8")
        bad_bind = client.post(f"/api/v1/books/{bid}/reflow-overlay", json={"abs_path": str(pack_md)})
        assert bad_bind.status_code == 409
        with pytest.raises(BackupConflict):
            store.delete_pack(bid)
        assert pack_md.exists()
        pack_md.unlink()

        # P1-08: reject symlink directory and symlink refresh
        real_dir = tmp_path / "real_md"
        real_dir.mkdir()
        ov_md = real_dir / "overlay.md"
        ov_md.write_text(
            "<!-- pdf-page 1 -->\n\nAlpha overlay text on page one.\n\n"
            "<!-- pdf-page 3 -->\n\nGamma overlay text on page three.\n",
            encoding="utf-8",
        )
        sym_dir = tmp_path / "sym_md_dir"
        sym_dir.symlink_to(real_dir)
        sym_bind = client.post(f"/api/v1/books/{bid}/reflow-overlay", json={"abs_path": str(sym_dir / "overlay.md")})
        assert sym_bind.status_code == 409

        # Bind mapped overlay with empty page 2
        ok_bind = client.post(f"/api/v1/books/{bid}/reflow-overlay", json={"abs_path": str(ov_md)})
        assert ok_bind.status_code == 200 and ok_bind.json()["page_mapped"] is True

        # P1-02: page 2 falls back to PDF in BOTH /reflow and /search
        p2_rf = client.get(f"/api/v1/books/{bid}/reflow?start=2&end=2").json()[0]
        assert "Second page plain content" in "\n".join(b["text"] for b in p2_rf["blocks"])
        p2_search = client.get(f"/api/v1/books/{bid}/search?q=Second")
        assert p2_search.status_code == 200 and any(h["page_num"] == 2 for h in p2_search.json())

        # P1-03: /translate accepts overlay text
        tr_ok = client.post(
            f"/api/v1/books/{bid}/translate",
            json={
                "page_num": 1,
                "text": "Alpha overlay text on page one.",
                "provider": "mock",
                "model": "mock-model",
                "target": "简体中文",
            },
        )
        assert tr_ok.status_code == 200, tr_ok.text
        assert tr_ok.json()["source"] == "精排文本"

        # P1-05: tampered overlay inside ZIP must be rejected on import
        zpath = tmp_path / "export.zip"
        tampered = tmp_path / "tampered.zip"
        store.export_pack_zip(bid, zpath)
        with zipfile.ZipFile(zpath, "r") as zin, zipfile.ZipFile(tampered, "w") as zout:
            for item in zin.infolist():
                raw = zin.read(item.filename)
                if item.filename.endswith("reflow_overlay_pages.json"):
                    raw = raw.replace(b"Alpha overlay", b"Xlpha overlay")
                zout.writestr(item, raw)
        other_store = PackStore(get_settings().model_copy(update={"data_dir": tmp_path / "other_data"}))
        with pytest.raises(ValueError):
            other_store.import_pack_zip(tampered)

        # P1-04: failure during save_segments must roll back overlay and manifest
        orig_save_seg = PackStore.save_segments
        def _boom(self, *args, **kwargs):
            raise OSError("disk full")
        monkeypatch.setattr(PackStore, "save_segments", _boom)
        ov_md.write_text(
            "<!-- pdf-page 1 -->\n\nRolled back text.\n\n<!-- pdf-page 3 -->\n\nStill page three.\n",
            encoding="utf-8",
        )
        fail_ref = client.post(f"/api/v1/books/{bid}/reflow-overlay/refresh")
        assert fail_ref.status_code == 409
        monkeypatch.setattr(PackStore, "save_segments", orig_save_seg)
        after_rf = client.get(f"/api/v1/books/{bid}/reflow?start=1&end=1").json()[0]
        assert "Alpha overlay" in "\n".join(b["text"] for b in after_rf["blocks"])

        # P1-08: symlink replacement before refresh must be blocked
        moved_md = real_dir / "moved.md"
        ov_md.rename(moved_md)
        ov_md.symlink_to(moved_md)
        sym_ref = client.post(f"/api/v1/books/{bid}/reflow-overlay/refresh")
        assert sym_ref.status_code == 409
        ov_md.unlink()
        moved_md.rename(ov_md)

        # P1-06: shrinking PDF invalidates mapped overlay on refresh-source
        d1 = pymupdf.open()
        np1 = d1.new_page()
        np1.insert_text((60, 100), "Brand new single page PDF.", fontsize=12)
        d1.save(full_pdf)
        d1.close()
        rf_src = client.post(f"/api/v1/books/{bid}/refresh-source")
        assert rf_src.status_code == 200
        assert store.get_manifest(bid).primary_doc.reflow_overlay is None
        assert store.get_overlay_pages(bid) is None
        after_shrink = client.get(f"/api/v1/books/{bid}/reflow?start=1&end=1").json()[0]
        assert "Brand new single page PDF" in "\n".join(b["text"] for b in after_shrink["blocks"])

        # P1-01 backend: unmapped overlay out-of-bounds start returns []
        unmapped_ov = real_dir / "unmapped.md"
        unmapped_ov.write_text("# One\n\nSingle virtual page.\n", encoding="utf-8")
        assert client.post(f"/api/v1/books/{bid}/reflow-overlay", json={"abs_path": str(unmapped_ov)}).status_code == 200
        assert client.get(f"/api/v1/books/{bid}/reflow?start=3&end=5").json() == []

        # P1-07: unmapped overlay must ignore underlying PDF OCR revisions in revision checks
        from app.pipelines.content_refresh import ocr_revisions_for_doc
        m_unmapped = store.get_manifest(bid)
        assert m_unmapped.primary_doc.reflow_overlay is not None
        assert m_unmapped.primary_doc.reflow_overlay.page_mapped is False
        monkeypatch.setattr(
            "app.pipelines.content_refresh.cached_page_numbers",
            lambda *args, **kwargs: [1],
        )
        assert ocr_revisions_for_doc(store, bid, "primary", m_unmapped.primary_doc) == {}


def test_overlay_toc_from_overlay_search_source_kind_and_ignore_markers(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "packs"))
    get_settings.cache_clear()
    app = create_app()
    with TestClient(app, base_url="http://127.0.0.1:8420") as client:
        # Build a 4-page PDF where p.4 has unique fallback text
        pdf_path = tmp_path / "four_pages.pdf"
        doc = pymupdf.open()
        for idx in range(1, 5):
            pg = doc.new_page(width=420, height=595)
            body = (
                f"Page {idx} unique_fallback_tail_token."
                if idx == 4
                else f"Page {idx} native baseline text."
            )
            pg.insert_text((50, 100), body, fontname="helv", fontsize=11)
        doc.save(pdf_path)
        doc.close()

        imp = client.post("/api/v1/books/import", json={"abs_path": str(pdf_path)})
        assert imp.status_code == 200, imp.text
        bid = imp.json()["book_id"]

        # Mapped .md covers only pages 1..2 -> pages 3..4 fall back to PDF
        mapped_md = tmp_path / "mapped_partial.md"
        mapped_md.write_text(
            "# Mapped Title\n\n"
            "<!-- pdf-page 1 -->\n\n"
            "## Section Alpha\n\n"
            "MappedAlphaToken on page one.\n\n"
            "<!-- pdf-page 2 -->\n\n"
            "## Section Beta\n\n"
            "MappedBetaToken on page two.\n",
            encoding="utf-8",
        )
        ov_resp = client.post(
            f"/api/v1/books/{bid}/reflow-overlay",
            json={"abs_path": str(mapped_md), "ignore_page_markers": False},
        )
        assert ov_resp.status_code == 200, ov_resp.text
        assert ov_resp.json()["page_mapped"] is True
        assert ov_resp.json()["ignore_page_markers"] is False

        # Fix 4: from_overlay is True on pages 1-2, False on fallback pages 3-4
        rf = client.get(f"/api/v1/books/{bid}/reflow?start=1&end=4").json()
        assert [p["from_overlay"] for p in rf] == [True, True, False, False]

        # Fix 2: search source_kind differentiates overlay_mapped vs pdf fallback
        hits_ov = client.get(f"/api/v1/books/{bid}/search?q=MappedAlphaToken").json()
        assert hits_ov and hits_ov[0]["source_kind"] == "overlay_mapped"
        hits_pdf = client.get(f"/api/v1/books/{bid}/search?q=unique_fallback_tail_token").json()
        assert hits_pdf and hits_pdf[0]["source_kind"] == "pdf" and hits_pdf[0]["page_num"] == 4

        # Fix 5: ignore_page_markers=True forces virtual pagination even when pdf-page comments exist
        ov_ign = client.post(
            f"/api/v1/books/{bid}/reflow-overlay",
            json={"abs_path": str(mapped_md), "ignore_page_markers": True},
        )
        assert ov_ign.status_code == 200, ov_ign.text
        ov_ign_info = ov_ign.json()
        assert ov_ign_info["page_mapped"] is False
        assert ov_ign_info["ignore_page_markers"] is True
        ov_page_count = ov_ign_info["page_count"]
        assert ov_page_count >= 1

        # Refresh keeps ignore_page_markers=True
        rf_ign = client.post(f"/api/v1/books/{bid}/reflow-overlay/refresh")
        assert rf_ign.status_code == 200, rf_ign.text
        assert rf_ign.json()["page_mapped"] is False
        assert rf_ign.json()["ignore_page_markers"] is True

        # Fix 1: GET /toc?overlay=true returns virtual-page MD headings <= ov_page_count
        toc_ov = client.get(f"/api/v1/books/{bid}/toc?overlay=true").json()
        toc_plain = client.get(f"/api/v1/books/{bid}/toc").json()
        assert toc_plain["nodes"]
        def _flatten(nodes):
            out = []
            for n in nodes:
                out.append(n)
                out.extend(_flatten(n.get("children", [])))
            return out
        ov_nodes = _flatten(toc_ov["nodes"])
        assert any("Section Alpha" in n["title"] for n in ov_nodes)
        assert all(1 <= n["start_page"] <= n["end_page"] <= ov_page_count for n in ov_nodes)

        # Fix 2: unmapped overlay search hits report overlay_unmapped & reflow sets from_overlay=True
        hits_un = client.get(f"/api/v1/books/{bid}/search?q=MappedBetaToken").json()
        assert hits_un and hits_un[0]["source_kind"] == "overlay_unmapped"
        rf_un = client.get(f"/api/v1/books/{bid}/reflow?start=1&end={ov_page_count}").json()
        assert all(p["from_overlay"] is True for p in rf_un)

        # Standalone markdown search hit reports source_kind='markdown'
        md_imp = client.post("/api/v1/books/import", json={"abs_path": str(mapped_md)})
        assert md_imp.status_code == 200, md_imp.text
        md_bid = md_imp.json()["book_id"]
        hits_md = client.get(f"/api/v1/books/{md_bid}/search?q=MappedAlphaToken").json()
        assert hits_md and hits_md[0]["source_kind"] == "markdown"


