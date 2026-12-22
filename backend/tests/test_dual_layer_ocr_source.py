"""Tests for unified dual-layer OCR source selection, revision consistency, and batch override."""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import get_settings
from app.ingest.segments import build_segments_document
from app.main import create_app
from app.pipelines import page_ocr
from app.pipelines.content_refresh import expected_segments_revision
from app.pipelines.ocr_archive import version_id
from app.pipelines.ocr_book import active_ocr_revisions, is_ocr_active_for_page, reading_copy
from app.pipelines.ocr_jobs import OcrJobs
from app.pipelines.page_ocr import OcrLine, PageOcr
from app.schemas.bookpack import (
    PAGE_EXTRACTION_VERSION,
    BookManifest,
    DocSlotInfo,
    PageBlock,
    PageData,
    PagesDocument,
    TocDocument,
    TocNode,
)
from app.storage.pack_store import PackStore, atomic_write_json, utc_now_iso
from app.storage.page_integrity import payload_digest


def _setup_dual_layer_book(tmp_path: Path, monkeypatch) -> tuple[PackStore, str, str, Path]:
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "packs"))
    get_settings.cache_clear()
    store = PackStore(get_settings())

    pdf = tmp_path / "dual_layer.pdf"
    raw = b"%PDF-1.4 dual-layer-test"
    pdf.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    book_id = "dual-layer-book"
    now = utc_now_iso()

    manifest = BookManifest(
        book_id=book_id,
        title="双层扫描 PDF 测试",
        created_at=now,
        updated_at=now,
        primary_doc=DocSlotInfo(
            slot="primary",
            source_type="pdf",
            abs_path=str(pdf),
            sha256=sha,
            file_size_bytes=len(raw),
            page_count=4,
            language="de",
            has_text_layer=True,
            textless_pages=[],
            extracted_at=now,
        ),
    )
    store.save_manifest(manifest)
    toc = TocDocument(
        doc_slot="primary",
        nodes=[TocNode(node_id="ch-01", title="Erstes Kapitel", level=1, start_page=1, end_page=4)],
    )
    store.save_toc(book_id, toc, slot="primary")
    pages_doc = PagesDocument(
        doc_slot="primary",
        extractor_version=PAGE_EXTRACTION_VERSION,
        source_sha256=sha,
        page_count=4,
        pages=[
            PageData(
                page_num=i,
                page_label=str(i),
                width_pt=440.0,
                height_pt=600.0,
                text=f"NativeDirtyText{i} vorgelcgte Seite",
                chapter_node_id="ch-01",
                blocks=[
                    PageBlock(
                        block_id=f"p{i}-b01",
                        kind="paragraph",
                        text=f"NativeDirtyText{i} vorgelcgte Seite",
                        bbox=[0.12, 0.12, 0.85, 0.25],
                    )
                ],
            )
            for i in range(1, 5)
        ],
    )
    pages_doc.payload_sha256 = payload_digest(pages_doc)
    store.save_pages(book_id, pages_doc, slot="primary")
    return store, book_id, sha, pdf


def _write_ocr(store: PackStore, book_id: str, sha: str, page_num: int, text: str, *, override_native: bool = False, corrected: bool = False) -> PageOcr:
    rec = PageOcr(
        version=1,
        source_sha256=sha,
        page_num=page_num,
        engine="vision",
        language="auto",
        created_at=utc_now_iso(),
        corrected=corrected,
        override_native=override_native,
        lines=[OcrLine(text=text, bbox=(0.12, 0.12, 0.85, 0.22), confidence=0.96)],
    )
    atomic_write_json(store.ocr_root(book_id, "primary") / "ocr" / "pages" / f"{page_num}.json", rec)
    return rec


def test_version_id_backward_compatible_with_pre_override_archive(tmp_path: Path) -> None:
    import hashlib as _hl
    from app.pipelines import ocr_archive

    rec = PageOcr(
        version=1,
        source_sha256="a" * 64,
        page_num=1,
        engine="vision",
        language="auto",
        created_at="2026-01-01T00:00:00+00:00",
        lines=[OcrLine(text="Hello", bbox=(0.1, 0.1, 0.5, 0.2), confidence=0.95)],
    )
    pre_override_bytes = rec.model_dump_json(exclude={"refinement", "override_native"}).encode()
    legacy_hash = _hl.sha256(pre_override_bytes).hexdigest()
    ver_dir = tmp_path / "ocr" / "versions" / "1"
    ver_dir.mkdir(parents=True)
    (ver_dir / f"{legacy_hash}.json").write_bytes(pre_override_bytes)
    assert legacy_hash in ocr_archive.versions(tmp_path, "a" * 64, 1)


def test_dual_layer_plain_cache_stays_native_and_override_switches_all_surfaces(tmp_path: Path, monkeypatch) -> None:
    store, book_id, sha, _ = _setup_dual_layer_book(tmp_path, monkeypatch)
    manifest = store.get_manifest(book_id)
    doc = manifest.primary_doc
    toc = store.get_toc(book_id, slot="primary")
    pages_doc = store.get_pages(book_id, slot="primary")
    ocr_root = store.ocr_root(book_id, "primary")

    # 1. Plain OCR cache (e.g. TOC probe) without override_native/corrected must NOT hijack dual-layer native page
    _write_ocr(store, book_id, sha, 2, "CleanOcrProbeText vorgelegte Seite", override_native=False, corrected=False)
    assert is_ocr_active_for_page(doc, 2, page_ocr.read_cached(ocr_root, sha, 2), has_native_blocks=True) is False
    assert active_ocr_revisions(ocr_root, doc, pages_doc) == {}

    seg_doc = build_segments_document("primary", doc, pages_doc, toc, pack_dir=store.pack_dir(book_id), ocr_root=ocr_root)
    assert expected_segments_revision(store, book_id, "primary", doc, toc) == seg_doc.source_revision
    assert any("NativeDirtyText2" in s.text for s in seg_doc.segments)
    assert not any("CleanOcrProbeText" in s.text for s in seg_doc.segments)

    rc_pages, rc_sources = reading_copy(ocr_root, doc, pages_doc)
    assert 2 not in rc_sources
    assert "NativeDirtyText2" in rc_pages.pages[1].text

    client = TestClient(create_app())
    reflow_res = client.get(f"/api/v1/books/{book_id}/reflow?start=2&end=2")
    assert reflow_res.status_code == 200
    assert "NativeDirtyText2" in reflow_res.json()[0]["blocks"][0]["text"]
    search_res = client.get(f"/api/v1/books/{book_id}/search?q=NativeDirtyText2")
    assert search_res.status_code == 200 and len(search_res.json()) == 1
    assert client.get(f"/api/v1/books/{book_id}/search?q=CleanOcrProbeText").json() == []

    # 2. Explicit override_native=True switches reflow, segments, search, QA, and revision together
    ov_rec = _write_ocr(store, book_id, sha, 2, "CleanOcrOverrideText vorgelegte Seite", override_native=True)
    # Also mark page 3 as manually corrected -> must become active too
    cor_rec = _write_ocr(store, book_id, sha, 3, "ReviewedText vorgelegte Seite", override_native=False, corrected=True)

    revs = active_ocr_revisions(ocr_root, doc, pages_doc)
    assert revs == {2: ov_rec.revision, 3: cor_rec.revision}

    seg_doc2 = build_segments_document("primary", doc, pages_doc, toc, pack_dir=store.pack_dir(book_id), ocr_root=ocr_root)
    assert expected_segments_revision(store, book_id, "primary", doc, toc) == seg_doc2.source_revision
    assert any("CleanOcrOverrideText" in s.text for s in seg_doc2.segments)
    assert any("ReviewedText" in s.text for s in seg_doc2.segments)

    rc_pages2, rc_sources2 = reading_copy(ocr_root, doc, pages_doc)
    assert set(rc_sources2) == {2, 3}
    assert "CleanOcrOverrideText" in rc_pages2.pages[1].text
    assert "ReviewedText" in rc_pages2.pages[2].text

    reflow_res2 = client.get(f"/api/v1/books/{book_id}/reflow?start=2&end=3")
    assert reflow_res2.status_code == 200
    assert "CleanOcrOverrideText" in reflow_res2.json()[0]["blocks"][0]["text"]
    assert "ReviewedText" in reflow_res2.json()[1]["blocks"][0]["text"]

    search_ov = client.get(f"/api/v1/books/{book_id}/search?q=CleanOcrOverrideText")
    assert search_ov.status_code == 200 and len(search_ov.json()) == 1
    assert search_ov.json()[0]["ocr"] is not None


def test_batch_ocr_override_text_layer_runs_on_dual_layer_pdf(tmp_path: Path, monkeypatch) -> None:
    store, book_id, sha, _ = _setup_dual_layer_book(tmp_path, monkeypatch)
    # Seed a non-override cached record on page 2 to ensure override_text_layer does not skip it
    _write_ocr(store, book_id, sha, 2, "OldProbeOnly", override_native=False)

    monkeypatch.setattr(page_ocr, "engines", lambda _bin="": {"vision": ["auto"], "tesseract": []})
    monkeypatch.setattr(
        page_ocr,
        "recognize",
        lambda _pdf, pg, _eng, _lang, _bin="": [
            OcrLine(text=f"FreshOverridePage{pg}", bbox=(0.12, 0.12, 0.85, 0.22), confidence=0.97)
        ],
    )

    jobs = OcrJobs(store)
    jobs.start()
    try:
        status = jobs.change(
            book_id,
            "start",
            None,
            "vision",
            "auto",
            start_page=2,
            end_page=3,
            override_text_layer=True,
        )
        assert status["total"] == 2
        assert status["override_text_layer"] is True

        deadline = time.time() + 10.0
        while time.time() < deadline:
            cur = jobs.status(book_id)
            if cur and cur["state"] == "finished":
                break
            time.sleep(0.05)
        cur = jobs.status(book_id)
        assert cur is not None and cur["state"] == "finished", f"Unexpected job state: {cur}"
        assert cur["failed"] == {}
        assert cur["skipped"] == 0
    finally:
        jobs.close()

    ocr_root = store.ocr_root(book_id, "primary")
    for pn in (2, 3):
        rec = page_ocr.read_cached(ocr_root, sha, pn)
        assert rec is not None
        assert rec.override_native is True
        assert rec.lines[0].text == f"FreshOverridePage{pn}"
