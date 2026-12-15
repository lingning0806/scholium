"""Tests for read-only EPUB3 import/reflow and inline page-footnote/chapter-endnote resolution."""
from __future__ import annotations

from pathlib import Path
import zipfile

from fastapi.testclient import TestClient

from app.config import get_settings
from app.ingest.notes_resolver import resolve_page_notes
from app.main import create_app
from app.pipelines.page_repair import inspect_pages, repair_pages
from app.schemas.bookpack import (
    PageBlock,
    PageData,
    PagesDocument,
    ReflowBlock,
    TocDocument,
    TocNode,
)
from app.storage.pack_store import PackStore


def build_sample_epub(dest: Path) -> Path:
    """Create a valid minimal EPUB3 file with nav TOC, blockquote, inline aside footnote, and endnotes page."""
    container_xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
        "<rootfiles>"
        '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
        "</rootfiles>"
        "</container>"
    )
    content_opf = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid">'
        '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
        "<dc:title>先验观念论短论</dc:title>"
        "<dc:creator>Test Author</dc:creator>"
        "<dc:language>zh</dc:language>"
        "</metadata>"
        "<manifest>"
        '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        '<item id="ch1" href="ch1.xhtml" media-type="application/xhtml+xml"/>'
        '<item id="notes" href="notes.xhtml" media-type="application/xhtml+xml"/>'
        "</manifest>"
        "<spine>"
        '<itemref idref="ch1"/>'
        '<itemref idref="notes"/>'
        "</spine>"
        "</package>"
    )
    nav_xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        "<body>"
        '<nav epub:type="toc"><ol>'
        '<li><a href="ch1.xhtml">第一章 引论</a></li>'
        '<li><a href="notes.xhtml">第一章注释</a></li>'
        "</ol></nav>"
        "</body></html>"
    )
    ch1_xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        "<body>"
        "<h1>第一章 引论</h1>"
        '<p>康德认为认识必须受感性条件限制。<a epub:type="noteref" href="#fn1">1</a> '
        '此处另见章末详注。<a epub:type="noteref" href="notes.xhtml#en2">2</a></p>'
        "<blockquote><p>直观若无概念便是盲的，概念若无直观便是空的。</p></blockquote>"
        '<aside id="fn1" epub:type="footnote"><p>1. 此为当前章内的行内原生脚注。</p></aside>'
        "</body></html>"
    )
    notes_xhtml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
        "<body>"
        "<h1>第一章注释</h1>"
        '<ol><li id="en2"><p>2. 此为独立尾注页中的第二条注释正文。</p></li></ol>'
        "</body></html>"
    )
    with zipfile.ZipFile(dest, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container_xml)
        zf.writestr("OEBPS/content.opf", content_opf)
        zf.writestr("OEBPS/nav.xhtml", nav_xhtml)
        zf.writestr("OEBPS/ch1.xhtml", ch1_xhtml)
        zf.writestr("OEBPS/notes.xhtml", notes_xhtml)
    return dest


def test_epub_import_reflow_notes_search_and_backup(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("SCHOLIUM_LLM_PROVIDER", "mock")
    get_settings.cache_clear()

    epub_file = build_sample_epub(tmp_path / "sample.epub")
    before_bytes = epub_file.read_bytes()

    app = create_app()
    client = TestClient(app, base_url="http://127.0.0.1")

    # 1. Path import
    resp = client.post("/api/v1/books/import", json={"abs_path": str(epub_file), "profile": "auto"})
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["already_exists"] is False
    manifest = payload["manifest"]
    book_id = manifest["book_id"]
    assert manifest["primary_doc"]["source_type"] == "epub"
    assert manifest["primary_doc"]["toc_source"] == "epub_toc"
    assert manifest["primary_doc"]["page_count"] == 2
    assert epub_file.read_bytes() == before_bytes

    # 2. Library listing includes source_type="epub"
    books = client.get("/api/v1/books").json()
    assert len(books) == 1
    assert books[0]["source_type"] == "epub"

    # 3. /pdf route rejects epub with clean 400
    pdf_resp = client.get(f"/api/v1/books/{book_id}/pdf")
    assert pdf_resp.status_code == 400

    # 4. /reflow preserves quote, heading, footnote, and resolved epub_note items
    reflow = client.get(f"/api/v1/books/{book_id}/reflow?start=1&end=2").json()
    assert len(reflow) == 2
    p1_blocks = reflow[0]["blocks"]
    assert [b["kind"] for b in p1_blocks] == ["heading", "paragraph", "quote", "footnote"]
    assert "〔1〕" in p1_blocks[1]["text"]
    assert "〔2〕" in p1_blocks[1]["text"]

    p1_notes = {n["label"]: n for n in reflow[0]["notes"]}
    assert set(p1_notes.keys()) == {"1", "2"}
    assert p1_notes["1"]["source"] == "epub_note"
    assert p1_notes["1"]["target_page"] == 1
    assert "行内原生脚注" in p1_notes["1"]["text"]
    assert p1_notes["2"]["source"] == "epub_note"
    assert p1_notes["2"]["target_page"] == 2
    assert "独立尾注页" in p1_notes["2"]["text"]

    # EPUB endnotes page (p.2) also resolves endnote_backref items back to body p.1
    p2_notes = reflow[1]["notes"]
    assert len(p2_notes) == 1
    assert p2_notes[0]["source"] == "endnote_backref"
    assert p2_notes[0]["label"] == "2"
    assert p2_notes[0]["raw_marker"] == "2."
    assert p2_notes[0]["target_page"] == 1
    assert p2_notes[0]["body_marker"] == "〔2〕"
    assert "章末详注" in p2_notes[0]["text"]

    # 5. Full-text search and health inspection + repair
    hits = client.get(f"/api/v1/books/{book_id}/search", params={"q": "感性条件"}).json()
    assert len(hits) == 1 and hits[0]["page_num"] == 1

    store = PackStore(get_settings())
    health = inspect_pages(store, store.get_manifest(book_id))
    assert health.status == "ok" and health.can_repair is True
    repair_report = repair_pages(store, book_id)
    assert repair_report["pages"] == 2

    # 6. Export pack ZIP excludes .epub source binary
    zip_out = tmp_path / "backup.zip"
    store.export_packs_zip([book_id], zip_out)
    with zipfile.ZipFile(zip_out) as zf:
        names = zf.namelist()
        assert not any(n.lower().endswith(".epub") for n in names)
        assert any(n.endswith("primary/notes.json") for n in names)

    # 7. Upload import-file works for EPUB
    epub2 = build_sample_epub(tmp_path / "upload.epub")
    # Tweak slightly for unique SHA
    with zipfile.ZipFile(epub2, "a") as zf:
        zf.writestr("OEBPS/extra.txt", "extra")
    raw_bytes = epub2.read_bytes()
    up_resp = client.post(
        "/api/v1/books/import-file",
        content=raw_bytes,
        headers={
            "Content-Type": "application/epub+zip",
            "X-PDF-Name": "upload.epub",
            "Content-Length": str(len(raw_bytes)),
        },
    )
    assert up_resp.status_code == 200, up_resp.text
    assert up_resp.json()["manifest"]["primary_doc"]["source_type"] == "epub"
    get_settings.cache_clear()


def test_notes_resolver_pdf_footnotes_and_chapter_endnotes() -> None:
    pages_doc = PagesDocument(
        page_count=4,
        pages=[
            PageData(
                page_num=1,
                page_label="1",
                width_pt=420,
                height_pt=595,
                text="正文引用〔A189/B234〕与 [1994]，以及脚注①和章末注〔3〕。",
                blocks=[
                    PageBlock(
                        block_id="p1-b1",
                        kind="paragraph",
                        text="正文引用〔A189/B234〕与 [1994]，以及脚注①和章末注〔3〕。",
                        bbox=[0.1, 0.1, 0.9, 0.5],
                    ),
                    PageBlock(
                        block_id="p1-b2",
                        kind="footnote",
                        text="① 这是第1页底部的圆圈脚注。",
                        bbox=[0.1, 0.8, 0.9, 0.9],
                    ),
                ],
            ),
            PageData(
                page_num=2,
                page_label="2",
                width_pt=420,
                height_pt=595,
                text="第1章注释 1 第一条。\n3 这是第3条注释第一部分，",
                blocks=[
                    PageBlock(block_id="p2-h", kind="heading", text="第1章注释", bbox=[0.1, 0.1, 0.5, 0.15]),
                    PageBlock(block_id="p2-n1", kind="paragraph", text="1 第一条。", bbox=[0.1, 0.2, 0.9, 0.3]),
                    PageBlock(block_id="p2-n3", kind="paragraph", text="3 这是第3条注释第一部分，", bbox=[0.1, 0.4, 0.9, 0.6]),
                ],
            ),
            PageData(
                page_num=3,
                page_label="3",
                width_pt=420,
                height_pt=595,
                text="跨页续写第3条并引用1998年。\n4 第四条。",
                blocks=[
                    PageBlock(block_id="p3-n3b", kind="paragraph", text="跨页续写第3条并引用1998年。", bbox=[0.1, 0.1, 0.9, 0.2]),
                    PageBlock(block_id="p3-n4", kind="paragraph", text="4 第四条。", bbox=[0.1, 0.3, 0.9, 0.4]),
                ],
            ),
            PageData(
                page_num=4,
                page_label="4",
                width_pt=420,
                height_pt=595,
                text="第2章正文〔3〕\n第2章注释 3 第二章的第3条。",
                blocks=[
                    PageBlock(block_id="p4-b1", kind="paragraph", text="第2章正文〔3〕", bbox=[0.1, 0.1, 0.9, 0.3]),
                ],
            ),
        ],
    )
    toc = TocDocument(
        nodes=[
            TocNode(
                node_id="ch1",
                title="第1章",
                level=1,
                start_page=1,
                end_page=3,
                children=[
                    TocNode(node_id="ch1-body", title="第一节", level=2, start_page=1, end_page=1),
                    TocNode(node_id="ch1-notes", title="第1章注释", level=2, start_page=2, end_page=3),
                ],
            )
        ]
    )
    reflow_blocks = [
        ReflowBlock(
            block_id="p1-r1",
            kind="paragraph",
            text="正文引用〔A189/B234〕与 [1994]，以及脚注①和章末注〔3〕。",
            bbox=[0.1, 0.1, 0.9, 0.5],
        ),
        ReflowBlock(
            block_id="p1-r2",
            kind="footnote",
            text="① 这是第1页底部的圆圈脚注。",
            bbox=[0.1, 0.8, 0.9, 0.9],
        ),
    ]
    items = resolve_page_notes(
        book_id="test-book",
        source_sha256="abc",
        page_num=1,
        reflow_blocks=reflow_blocks,
        pages_doc=pages_doc,
        toc=toc,
    )
    assert [(item.label, item.raw_marker, item.source, item.target_page) for item in items] == [
        ("1", "①", "page_footnote", 1),
        ("3", "〔3〕", "chapter_endnote", 2),
    ]
    assert "第1页底部" in items[0].text
    assert "跨页续写第3条" in items[1].text


def test_notes_resolver_pdf_endnote_backrefs() -> None:
    pages_doc = PagesDocument(
        page_count=3,
        pages=[
            PageData(
                page_num=1,
                page_label="1",
                width_pt=420,
                height_pt=595,
                text="第一段讲康德的时间样式〔1〕。第二段涉及类比〔5〕。",
                blocks=[
                    PageBlock(
                        block_id="p1-b1",
                        kind="paragraph",
                        text="第一段讲康德的时间样式〔1〕。第二段涉及类比〔",
                        bbox=[0.1, 0.1, 0.9, 0.4],
                    ),
                    PageBlock(
                        block_id="p1-b2",
                        kind="paragraph",
                        text="5〕。",
                        bbox=[0.1, 0.4, 0.3, 0.5],
                    ),
                ],
            ),
            PageData(
                page_num=2,
                page_label="2",
                width_pt=420,
                height_pt=595,
                text="第9章注释\n1 康德在A177处提到时间样式。\n5 我们在第12章看到。",
                blocks=[
                    PageBlock(block_id="p2-h", kind="heading", text="第9章注释", bbox=[0.1, 0.1, 0.5, 0.15]),
                    PageBlock(block_id="p2-n1", kind="paragraph", text="1 康德在A177处提到时间样式。", bbox=[0.1, 0.2, 0.9, 0.35]),
                    PageBlock(block_id="p2-n5", kind="footnote", text="5 我们在第12章看到。", bbox=[0.1, 0.4, 0.9, 0.55]),
                ],
            ),
            PageData(
                page_num=3,
                page_label="3",
                width_pt=420,
                height_pt=595,
                text="6 另外 1994 年的文献也可参看。",
                blocks=[
                    PageBlock(block_id="p3-x", kind="paragraph", text="19 世纪末的讨论延续了这一点。", bbox=[0.1, 0.1, 0.9, 0.2]),
                ],
            ),
        ],
    )
    toc = TocDocument(
        nodes=[
            TocNode(
                node_id="ch9",
                title="第9章",
                level=1,
                start_page=1,
                end_page=3,
                children=[
                    TocNode(node_id="ch9-body", title="正文", level=2, start_page=1, end_page=1),
                    TocNode(node_id="ch9-notes", title="第9章注释", level=2, start_page=2, end_page=3),
                ],
            )
        ]
    )
    reflow_p2 = [
        ReflowBlock(block_id="p2-h", kind="heading", text="第9章注释", bbox=[0.1, 0.1, 0.5, 0.15]),
        ReflowBlock(block_id="p2-n1", kind="paragraph", text="1 康德在A177处提到时间样式。", bbox=[0.1, 0.2, 0.9, 0.35]),
        ReflowBlock(block_id="p2-n5", kind="footnote", text="5 我们在第12章看到。", bbox=[0.1, 0.4, 0.9, 0.55]),
        ReflowBlock(block_id="p2-ordinary", kind="paragraph", text="19 世纪末的研究并没有〔1〕对应。", bbox=[0.1, 0.6, 0.9, 0.7]),
    ]
    backrefs = resolve_page_notes(
        book_id="pdf-backref-test",
        source_sha256="sha1",
        page_num=2,
        reflow_blocks=reflow_p2,
        pages_doc=pages_doc,
        toc=toc,
    )
    assert [(b.label, b.raw_marker, b.source, b.target_page, b.block_id, b.body_marker) for b in backrefs] == [
        ("1", "1", "endnote_backref", 1, "p2-n1", "〔1〕"),
        ("5", "5", "endnote_backref", 1, "p2-n5", "〔5〕"),
    ]
    assert "时间样式" in backrefs[0].text
