from __future__ import annotations

import hashlib
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.schemas.bookpack import ReadingState
from app.schemas.qa import QaMessage, QaThread
from app.storage.pack_store import PackStore


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_pdf(
    path: Path,
    *,
    page_count: int,
    marker: str,
    toc_titles: list[tuple[str, int]],
) -> Path:
    doc = pymupdf.open()
    for idx in range(1, page_count + 1):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 92), f"{marker} - Section Page {idx}", fontsize=14)
        page.insert_textbox(
            pymupdf.Rect(72, 130, 520, 620),
            f"Page {idx}. {marker} translation text about Begriff and cognition. " * 6,
            fontsize=11,
        )
    doc.set_toc([[1, title, pg] for title, pg in toc_titles])
    doc.save(str(path))
    doc.close()
    return path


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "bookpacks"))
    monkeypatch.setenv("SCHOLIUM_CLI_SANDBOX_DIR", str(tmp_path / "cli_sandbox"))
    monkeypatch.setenv("SCHOLIUM_LLM_PROVIDER", "mock")
    get_settings.cache_clear()
    app = create_app()
    with TestClient(app, base_url="http://127.0.0.1") as tc:
        yield tc
    get_settings.cache_clear()


def test_primary_source_refresh_preserves_assets_and_clamps_page(client: TestClient, tmp_path: Path):
    pdf_path = _make_pdf(
        tmp_path / "translation.pdf",
        page_count=10,
        marker="EDITION_V1",
        toc_titles=[("Part One V1", 1), ("Part Two V1", 6)],
    )
    imported = client.post("/api/v1/books/import", json={"abs_path": str(pdf_path)})
    assert imported.status_code == 200
    book_id = imported.json()["book_id"]
    base = f"/api/v1/books/{book_id}"

    # Seed user assets: highlight, QA thread, prelude + summary, reading state past page 6
    hl = client.post(
        f"{base}/highlights",
        json={
            "doc_slot": "primary",
            "page_num": 2,
            "text": "EDITION_V1 translation text",
            "note": "keep this annotation",
            "color": "gold",
            "rects": [[0.1, 0.2, 0.5, 0.25]],
        },
    )
    assert hl.status_code == 200

    store = PackStore(get_settings())
    manifest = store.get_manifest(book_id)
    manifest.prelude_state.status = "ready"
    store.save_manifest(manifest)
    smap = store.get_structure_map(book_id)
    smap.book_summary = "保留下来的总纲摘要"
    store.save_structure_map(book_id, smap)
    store.save_prelude_markdown(book_id, "# 导读\n\n这里是一段保留下来的导读正文。", "")
    store.save_threads(
        book_id,
        [
            QaThread(
                thread_id="t-keep",
                title="保留的问答",
                created_at="2026-12-21T00:00:00+08:00",
                updated_at="2026-12-21T00:00:00+08:00",
                messages=[
                    QaMessage(
                        message_id="m-1",
                        role="user",
                        content="请解释 Begriff",
                        created_at="2026-12-21T00:00:00+08:00",
                    )
                ],
            )
        ],
    )
    store.save_reading_state(book_id, ReadingState(last_page=9, view_mode="reader"))

    # Overwrite the same PDF path with revised text and fewer pages (10 -> 6)
    _make_pdf(
        pdf_path,
        page_count=6,
        marker="EDITION_V2_REVISED",
        toc_titles=[("Part One V2", 1), ("Part Two V2", 4)],
    )
    new_bytes = pdf_path.read_bytes()
    new_sha = _sha256(pdf_path)

    # Before refresh: /pdf returns 409 with X-Source-Issue: pdf_changed
    pdf_before = client.get(f"{base}/pdf")
    assert pdf_before.status_code == 409
    assert pdf_before.headers.get("X-Source-Issue") == "pdf_changed"

    # text-health flags pdf_changed with can_repair=False and can_refresh_source=True
    health_before = client.get(f"{base}/text-health").json()
    assert health_before["source_issue"] == "pdf_changed"
    assert health_before["can_repair"] is False
    assert health_before["can_refresh_source"] is True

    # Refresh in place
    refreshed = client.post(f"{base}/refresh-source")
    assert refreshed.status_code == 200
    report = refreshed.json()
    assert report["edition_id"] == "primary"
    assert report["changed"] is True
    assert report["old_pages"] == 10
    assert report["pages"] == 6
    assert report["new_sha256"] == new_sha[:12]

    # After refresh: health ok, /pdf streams new bytes, reflow/toc updated, assets preserved, page clamped
    health_after = client.get(f"{base}/text-health").json()
    assert health_after["status"] == "ok"
    assert health_after["source_issue"] is None
    assert health_after["can_refresh_source"] is False

    pdf_after = client.get(f"{base}/pdf")
    assert pdf_after.status_code == 200
    assert pdf_after.content == new_bytes

    reflow = client.get(f"{base}/reflow?start=1&end=6").json()
    joined = "\n".join(b["text"] for pg in reflow for b in pg["blocks"])
    assert "EDITION_V2_REVISED" in joined
    assert "EDITION_V1" not in joined

    toc = client.get(f"{base}/toc").json()
    titles = [n["title"] for n in toc["nodes"]]
    assert "Part One V2" in titles and "Part Two V2" in titles

    assert client.get(f"{base}/highlights").json()[0]["note"] == "keep this annotation"
    assert client.get(f"{base}/threads").json()[0]["thread_id"] == "t-keep"
    assert "保留下来的导读正文" in store.get_prelude_bundle(book_id).reading_map_md
    assert store.get_structure_map(book_id).book_summary == "保留下来的总纲摘要"
    assert store.get_reading_state(book_id).last_page == 6
    assert store.get_manifest(book_id).primary_doc.sha256 == new_sha


def test_secondary_edition_refresh_isolated_from_primary(client: TestClient, tmp_path: Path):
    primary_pdf = _make_pdf(
        tmp_path / "primary.pdf",
        page_count=5,
        marker="PRIMARY_STABLE",
        toc_titles=[("Primary Ch1", 1)],
    )
    edition_pdf = _make_pdf(
        tmp_path / "rev_en.pdf",
        page_count=4,
        marker="REV_EN_V1",
        toc_titles=[("Rev EN Ch1 V1", 1)],
    )

    book_id = client.post("/api/v1/books/import", json={"abs_path": str(primary_pdf)}).json()["book_id"]
    base = f"/api/v1/books/{book_id}"
    attached = client.post(
        f"{base}/editions",
        json={
            "path": str(edition_pdf),
            "label": "Revised EN",
            "short_label": "REV",
            "edition_id": "rev_en",
            "language": "en",
        },
    )
    assert attached.status_code == 200
    primary_sha_before = client.get(base).json()["primary_doc"]["sha256"]

    # Overwrite only the secondary edition PDF (4 -> 7 pages)
    _make_pdf(
        edition_pdf,
        page_count=7,
        marker="REV_EN_V2_GROWN",
        toc_titles=[("Rev EN Ch1 V2", 1), ("Rev EN Ch2 V2", 5)],
    )
    new_ed_bytes = edition_pdf.read_bytes()

    # Primary stays healthy; rev_en reports pdf_changed and 409
    assert client.get(f"{base}/text-health").json()["source_issue"] is None
    ed_health = client.get(f"{base}/text-health?edition=rev_en").json()
    assert ed_health["source_issue"] == "pdf_changed"
    assert ed_health["can_repair"] is False
    assert ed_health["can_refresh_source"] is True

    ed_pdf_before = client.get(f"{base}/pdf?edition=rev_en")
    assert ed_pdf_before.status_code == 409
    assert ed_pdf_before.headers.get("X-Source-Issue") == "pdf_changed"

    # Refresh only rev_en
    res = client.post(f"{base}/refresh-source?edition=rev_en")
    assert res.status_code == 200
    assert res.json()["old_pages"] == 4
    assert res.json()["pages"] == 7

    ed_pdf_after = client.get(f"{base}/pdf?edition=rev_en")
    assert ed_pdf_after.status_code == 200
    assert ed_pdf_after.content == new_ed_bytes

    ed_reflow = client.get(f"{base}/reflow?start=1&end=7&edition=rev_en").json()
    joined = "\n".join(b["text"] for pg in ed_reflow for b in pg["blocks"])
    assert "REV_EN_V2_GROWN" in joined

    ed_toc = client.get(f"{base}/toc?edition=rev_en").json()
    assert any("Rev EN Ch2 V2" in n["title"] for n in ed_toc["nodes"])

    # Primary unchanged
    manifest_after = client.get(base).json()
    assert manifest_after["primary_doc"]["sha256"] == primary_sha_before
    assert manifest_after["primary_doc"]["page_count"] == 5


def test_refresh_missing_source_and_unknown_edition(client: TestClient, tmp_path: Path):
    pdf_path = _make_pdf(
        tmp_path / "to_delete.pdf",
        page_count=3,
        marker="KEEP_DATA",
        toc_titles=[("Ch1", 1)],
    )
    book_id = client.post("/api/v1/books/import", json={"abs_path": str(pdf_path)}).json()["book_id"]
    base = f"/api/v1/books/{book_id}"
    sha_before = client.get(base).json()["primary_doc"]["sha256"]

    pdf_path.unlink()
    missing_res = client.post(f"{base}/refresh-source")
    assert missing_res.status_code == 409
    assert client.get(base).json()["primary_doc"]["sha256"] == sha_before
    assert client.get(f"{base}/reflow?start=1&end=3").status_code == 200

    unknown_health = client.get(f"{base}/text-health?edition=nonexistent").json()
    assert unknown_health["status"] == "unavailable"
    assert unknown_health["can_repair"] is False
    assert unknown_health["can_refresh_source"] is False


def test_replace_source_file_upload_preserves_assets(client: TestClient, tmp_path: Path):
    v1_path = _make_pdf(
        tmp_path / "uploaded_v1.pdf",
        page_count=6,
        marker="UPLOAD_V1",
        toc_titles=[("Upload Ch1 V1", 1), ("Upload Ch2 V1", 4)],
    )
    v1_bytes = v1_path.read_bytes()
    imported = client.post(
        "/api/v1/books/import-file",
        content=v1_bytes,
        headers={
            "Content-Type": "application/pdf",
            "X-PDF-Name": "uploaded_v1.pdf",
            "Content-Length": str(len(v1_bytes)),
        },
    )
    assert imported.status_code == 200
    book_id = imported.json()["book_id"]
    base = f"/api/v1/books/{book_id}"

    # Seed highlight, prelude, and reading progress past the new page count (3)
    hl = client.post(
        f"{base}/highlights",
        json={
            "doc_slot": "primary",
            "page_num": 1,
            "text": "UPLOAD_V1 translation",
            "note": "keep after upload replace",
            "color": "gold",
            "rects": [[0.1, 0.2, 0.5, 0.25]],
        },
    )
    assert hl.status_code == 200
    store = PackStore(get_settings())
    store.save_prelude_markdown(book_id, "# 导读\n\n上传替换后仍保留的导读。", "")
    store.save_reading_state(book_id, ReadingState(last_page=5, view_mode="reader"))

    # Mismatched format (.epub uploaded for a PDF slot) must be rejected with 422
    bad = client.post(
        f"{base}/replace-source-file",
        content=b"PK\x03\x04fake-epub",
        headers={
            "Content-Type": "application/epub+zip",
            "X-PDF-Name": "wrong.epub",
            "Content-Length": str(len(b"PK\x03\x04fake-epub")),
        },
    )
    assert bad.status_code == 422

    # Upload revised PDF (6 -> 3 pages)
    v2_path = _make_pdf(
        tmp_path / "uploaded_v2.pdf",
        page_count=3,
        marker="UPLOAD_V2_REVISED",
        toc_titles=[("Upload Ch1 V2", 1)],
    )
    v2_bytes = v2_path.read_bytes()
    v2_sha = _sha256(v2_path)
    replaced = client.post(
        f"{base}/replace-source-file",
        content=v2_bytes,
        headers={
            "Content-Type": "application/pdf",
            "X-PDF-Name": "uploaded_v2.pdf",
            "Content-Length": str(len(v2_bytes)),
        },
    )
    assert replaced.status_code == 200
    report = replaced.json()
    assert report["changed"] is True
    assert report["old_pages"] == 6
    assert report["pages"] == 3
    assert report["new_sha256"] == v2_sha[:12]

    pdf_after = client.get(f"{base}/pdf")
    assert pdf_after.status_code == 200
    assert pdf_after.content == v2_bytes

    reflow = client.get(f"{base}/reflow?start=1&end=3").json()
    joined = "\n".join(b["text"] for pg in reflow for b in pg["blocks"])
    assert "UPLOAD_V2_REVISED" in joined
    assert "UPLOAD_V1" not in joined

    assert client.get(f"{base}/highlights").json()[0]["note"] == "keep after upload replace"
    assert "上传替换后仍保留的导读" in store.get_prelude_bundle(book_id).reading_map_md
    assert store.get_reading_state(book_id).last_page == 3
    assert store.get_manifest(book_id).primary_doc.sha256 == v2_sha

