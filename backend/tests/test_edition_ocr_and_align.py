"""Tests for scanned parallel edition OCR-then-align pipeline, batch Vision, partial OCR, and honest QA/parallel citations."""
from __future__ import annotations

import json
import time
from pathlib import Path
from threading import Event
from typing import AsyncIterator

import pymupdf
from fastapi.testclient import TestClient

from app.config import get_settings
from app.llm.base import LLMUsage, StreamChunk
from app.llm.mock_provider import MockLLMProvider
from app.main import create_app
from app.pipelines import page_ocr
from app.schemas.bookpack import EvidenceTier


def _make_zh_primary_pdf(dest: Path, pages_lines: list[list[str]], *, toc: list | None = None) -> Path:
    doc = pymupdf.open()
    for lines in pages_lines:
        page = doc.new_page(width=460, height=640)
        y = 72
        for idx, line in enumerate(lines):
            fontsize = 15 if idx == 0 and len(line) < 28 else 11
            page.insert_text((52, y), line, fontsize=fontsize, fontname="china-s")
            y += 52
    if toc:
        doc.set_toc(toc)
    doc.set_metadata({"title": "康德的先验观念论测试本", "author": "Allison"})
    doc.save(dest)
    doc.close()
    return dest


def _make_scan_only_pdf(dest: Path, page_count: int = 4) -> Path:
    """Create a genuine image-only PDF with no selectable text layer."""
    src = pymupdf.open()
    out = pymupdf.open()
    for i in range(page_count):
        p = src.new_page(width=460, height=640)
        p.insert_text((52, 72), f"Scan Page {i + 1}", fontsize=14)
        pix = p.get_pixmap(dpi=72)
        op = out.new_page(width=460, height=640)
        op.insert_image(op.rect, pixmap=pix)
    src.close()
    out.set_metadata({"title": "Kants Transcendental Idealism Scan"})
    out.save(dest)
    out.close()
    return dest


def _line(text: str, score: float = 0.94, bbox=(0.12, 0.16, 0.88, 0.24)) -> page_ocr.OcrLine:
    return page_ocr.OcrLine(text=text, confidence=score, bbox=bbox)


def _wait_job(client: TestClient, book_id: str, edition_id: str, state: str = "finished") -> dict:
    data = None
    for _ in range(250):
        data = client.get(f"/api/v1/books/{book_id}/ocr-job", params={"edition": edition_id}).json()
        if data and data["state"] == state and not data["in_flight"]:
            return data
        time.sleep(0.025)
    raise AssertionError(f"OCR job did not reach {state}: {data}")


def test_recognize_batch_vision_chunks_and_isolates_errors(monkeypatch, tmp_path):
    pdf = _make_scan_only_pdf(tmp_path / "scan.pdf", page_count=3)
    monkeypatch.setattr(page_ocr, "engines", lambda *_: {"vision": ["auto"]})
    monkeypatch.setattr(page_ocr, "raster", lambda _pdf, pg: (f"png-{pg}".encode(), 460, 640))

    seen_calls: list[list[str]] = []

    def fake_run(args, *, data=b"", timeout=75):
        img_paths = [a for a in args if a.endswith(".png")]
        seen_calls.append(img_paths)
        payload = []
        for path in img_paths:
            if "page_2.png" in path:
                payload.append({"ok": False, "error": "bad image"})
            else:
                payload.append(
                    {
                        "ok": True,
                        "rows": [
                            {
                                "text": f"Recognized from {Path(path).name}",
                                "confidence": 0.92,
                                "bbox": [0.1, 0.1, 0.8, 0.2],
                            }
                        ],
                    }
                )
        return json.dumps(payload)

    monkeypatch.setattr(page_ocr, "_run", fake_run)
    res = page_ocr.recognize_batch_vision(pdf, [1, 2, 3], batch_size=2)
    assert len(seen_calls) == 2
    assert isinstance(res[1], list) and res[1][0].text == "Recognized from page_1.png"
    assert isinstance(res[2], page_ocr.OcrError)
    assert isinstance(res[3], list) and res[3][0].text == "Recognized from page_3.png"


def test_edition_scan_ocr_auto_align_reflow_search_and_delete_guard(monkeypatch, tmp_path):
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "packs"))
    monkeypatch.setenv("SCHOLIUM_LLM_PROVIDER", "mock")
    get_settings.cache_clear()
    monkeypatch.setattr(page_ocr, "engines", lambda *_: {"tesseract": ["eng"], "vision": ["auto"]})

    zh_pdf = _make_zh_primary_pdf(
        tmp_path / "zh_primary.pdf",
        [
            ["第一章 认识条件", "康德在 B132 提出先验统觉原则。", "因此知觉的综合是经验可能的条件。"],
            ["第二章 类比与时间", "实体与因果关系在 A183 处得到阐明。", "时间秩序不依赖于主观联想。"],
        ],
        toc=[[1, "第一章 认识条件", 1], [1, "第二章 类比与时间", 2]],
    )
    en_scan = _make_scan_only_pdf(tmp_path / "en_scan.pdf", page_count=4)

    pages_ocr_content = {
        1: [_line("Title Page of Transcendental Idealism", 0.96)],
        2: [
            _line("244", 0.96, bbox=(0.82, 0.04, 0.90, 0.08)),
            _line("Chapter 1 Epistemic Conditions", 0.96, bbox=(0.12, 0.12, 0.72, 0.17)),
            _line("Kant introduces the principle of transcendental apperception in B132.", 0.95, bbox=(0.12, 0.22, 0.88, 0.30)),
            _line("Hence the synthesis of apprehension is an epistemic condition of experience.", 0.95, bbox=(0.12, 0.35, 0.88, 0.43)),
        ],
        3: [
            _line("245", 0.96, bbox=(0.82, 0.04, 0.90, 0.08)),
            _line("Chapter 2 Analogies and Time", 0.96, bbox=(0.12, 0.12, 0.72, 0.17)),
            _line("Substance and causality are clarified in A183.", 0.94, bbox=(0.12, 0.22, 0.88, 0.30)),
            _line("Objective temporal order does not depend on subjective association.", 0.50, bbox=(0.12, 0.35, 0.88, 0.43)),
        ],
        4: [
            _line("246", 0.96, bbox=(0.82, 0.04, 0.90, 0.08)),
            _line("Concluding remark on epistemic idealism.", 0.94, bbox=(0.12, 0.18, 0.88, 0.26)),
        ],
    }

    entered, release = Event(), Event()

    def fake_recognize(pdf, page, engine, lang, cfg):
        if page == 1:
            entered.set()
            release.wait(5)
        return pages_ocr_content[page]

    monkeypatch.setattr(page_ocr, "recognize", fake_recognize)

    with TestClient(create_app(), base_url="http://127.0.0.1") as client:
        bid = client.post("/api/v1/books/import", json={"abs_path": str(zh_pdf)}).json()["book_id"]
        att = client.post(
            f"/api/v1/books/{bid}/editions",
            json={
                "path": str(en_scan),
                "label": "Allison EN Scan",
                "short_label": "EN",
                "language": "en",
            },
        )
        att.raise_for_status()
        eid = att.json()["edition"]["edition_id"]
        assert att.json()["edition"]["has_text_layer"] is False
        assert att.json()["edition"]["ocr_page_count"] == 0

        # Before OCR, aligning gracefully returns scan_only_pending_ocr.
        pre_align = client.post(f"/api/v1/books/{bid}/editions/{eid}/align")
        pre_align.raise_for_status()
        assert pre_align.json()["strategy"] == "scan_only_pending_ocr"
        assert pre_align.json()["status"] == "none"

        # Start OCR job with auto_align=True.
        job_resp = client.post(
            f"/api/v1/books/{bid}/ocr-job",
            json={
                "action": "start",
                "edition_id": eid,
                "engine": "tesseract",
                "language": "eng",
                "auto_align": True,
            },
        )
        job_resp.raise_for_status()
        assert entered.wait(3)

        # Cannot delete edition while OCR is actively running.
        del_busy = client.delete(f"/api/v1/books/{bid}/editions/{eid}")
        assert del_busy.status_code == 409

        release.set()
        done = _wait_job(client, bid, eid, "finished")
        assert done["edition_id"] == eid
        assert done["cursor"] == 4
        assert done["align_status"] == "done"
        assert 3 in done["low"]

        pack_root = tmp_path / "packs" / f"{bid}.bookpack"
        # Edition OCR is isolated under editions/<eid>/ocr, leaving primary ocr/ clean.
        assert (pack_root / "editions" / eid / "ocr" / "pages" / "2.json").is_file()
        assert not (pack_root / "ocr" / "pages" / "2.json").exists()

        eds = {e["edition_id"]: e for e in client.get(f"/api/v1/books/{bid}/editions").json()}
        assert eds[eid]["ocr_page_count"] == 4
        assert eds[eid]["alignment_status"] == "ready"
        assert eds[eid]["segment_count"] > 0

        # Reflow & search work on the OCR'd edition directly.
        reflow = client.get(
            f"/api/v1/books/{bid}/reflow",
            params={"edition": eid, "start": 2, "end": 3},
        ).json()
        assert reflow[0]["source"] == "ocr_machine"
        assert any("B132" in b["text"] for b in reflow[0]["blocks"])
        assert all(b["segment_id"] for b in reflow[0]["blocks"])

        hits = client.get(f"/api/v1/books/{bid}/search", params={"q": "B132", "edition": eid}).json()
        assert len(hits) == 1 and hits[0]["page_num"] == 2 and hits[0]["ocr"] is not None

        # Parallel matches report honest OCR provenance & low-confidence cap on page 3.
        par = client.get(
            f"/api/v1/books/{bid}/parallel",
            params={"edition": "primary", "target": eid, "start_page": 1, "end_page": 2},
        ).json()
        assert par["alignment_status"] == "ready"
        ocr_matches = [m for m in par["matches"] if m["has_ocr"]]
        assert ocr_matches
        low_matches = [m for m in par["matches"] if m.get("ocr_low_confidence")]
        assert low_matches
        assert all(m["confidence"] <= 0.78 for m in low_matches)

        # AI Companion QA against primary + OCR'd parallel edition marks L0.5 as OCR and refuses BOOK_TEXT upgrade.
        captured_prompts: list[str] = []
        orig_stream = MockLLMProvider.stream_chat

        async def capture_stream(self, system: str, messages: list[dict], **kwargs) -> AsyncIterator[StreamChunk]:
            captured_prompts.append(system + "\n" + messages[-1]["content"])
            yield StreamChunk(
                delta='中文主张「康德在 B132 提出先验统觉原则」[p.1]，英文 OCR 本作「Kant introduces the principle」[EN p.244]。',
                done=False,
            )
            yield StreamChunk(delta="", done=True, usage=LLMUsage(input_tokens=10, output_tokens=10, total_tokens=20))

        monkeypatch.setattr(MockLLMProvider, "stream_chat", capture_stream)
        qa_res = client.post(
            f"/api/v1/books/{bid}/qa/stream",
            json={
                "page_num": 1,
                "question": "对比英文 OCR 原文与 B132 段落。",
                "active_edition_id": "primary",
                "parallel_edition_id": eid,
                "mode": "fast",
            },
        )
        qa_res.raise_for_status()
        assert captured_prompts and "【OCR 转写】" in captured_prompts[-1]

        thread = client.get(f"/api/v1/books/{bid}/threads").json()[0]
        cites = thread["messages"][-1]["citations"]
        pri_cite = next(c for c in cites if c.get("edition_id") in (None, "primary"))
        en_cite = next(c for c in cites if c.get("edition_id") == eid)
        assert pri_cite["verified"] is True and pri_cite["tier"] == EvidenceTier.BOOK_TEXT.value
        assert en_cite["verified"] is False and en_cite["tier"] == EvidenceTier.OCR.value
        assert en_cite["page_num"] == 2 and en_cite["printed_page_label"] == "244"

        # Translation against OCR'd non-primary edition succeeds with honest OCR source label.
        tr_res = client.post(
            f"/api/v1/books/{bid}/translate",
            json={
                "page_num": 2,
                "edition_id": eid,
                "text": "Kant introduces the principle of transcendental apperception in B132.",
                "target": "简体中文",
                "provider": "mock",
                "model": "mock",
                "terms": [],
            },
        )
        tr_res.raise_for_status()
        assert "OCR" in tr_res.json()["source"]


def test_partial_page_range_ocr_prealign_and_incremental_completion(monkeypatch, tmp_path):
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "packs"))
    monkeypatch.setenv("SCHOLIUM_LLM_PROVIDER", "mock")
    get_settings.cache_clear()
    monkeypatch.setattr(page_ocr, "engines", lambda *_: {"tesseract": ["eng"]})

    zh_pdf = _make_zh_primary_pdf(
        tmp_path / "zh_long.pdf",
        [
            ["导论", "导论讨论经验与先验区分。"],
            ["第一章", "第一章讨论空间与时间形式 A22。"],
            ["第二章", "第二章聚焦 B132 统觉综合统一。"],
            ["第三章", "第三章讨论 A183 时间类比问题。"],
        ],
    )
    en_scan = _make_scan_only_pdf(tmp_path / "en_long_scan.pdf", page_count=4)

    pages_ocr_content = {
        1: [_line("Introduction examines experience and the transcendental distinction.")],
        2: [_line("Chapter 1 treats space and time forms A22.")],
        3: [_line("Chapter 2 focuses on B132 synthetic unity of apperception.")],
        4: [_line("Chapter 3 discusses A183 problem of analogies of time.")],
    }
    monkeypatch.setattr(page_ocr, "recognize", lambda _pdf, pg, *_args: pages_ocr_content[pg])

    with TestClient(create_app(), base_url="http://127.0.0.1") as client:
        bid = client.post("/api/v1/books/import", json={"abs_path": str(zh_pdf)}).json()["book_id"]
        eid = client.post(
            f"/api/v1/books/{bid}/editions",
            json={"path": str(en_scan), "label": "EN Scan", "short_label": "EN", "language": "en"},
        ).json()["edition"]["edition_id"]

        # 1. Partial range OCR: pages 3..3 only, with auto_align=True.
        client.post(
            f"/api/v1/books/{bid}/ocr-job",
            json={
                "action": "start",
                "edition_id": eid,
                "engine": "tesseract",
                "language": "eng",
                "start_page": 3,
                "end_page": 3,
                "auto_align": True,
            },
        ).raise_for_status()
        partial_job = _wait_job(client, bid, eid, "finished")
        assert partial_job["total"] == 1
        assert partial_job["align_status"] == "done"

        par_p3 = client.get(
            f"/api/v1/books/{bid}/parallel",
            params={"edition": "primary", "target": eid, "start_page": 3, "end_page": 3},
        ).json()
        matched_p3 = [m for m in par_p3["matches"] if m["target_segments"]]
        assert any("B132" in m["combined_text"] for m in matched_p3)
        # Uncovered primary page 1 must not be forcibly matched to OCR page 3.
        par_p1 = client.get(
            f"/api/v1/books/{bid}/parallel",
            params={"edition": "primary", "target": eid, "start_page": 1, "end_page": 1},
        ).json()
        assert all(not m["target_segments"] for m in par_p1["matches"])

        # Pin a manual anchor on page 3 before full completion.
        p3_segs = client.get(
            f"/api/v1/books/{bid}/editions/primary/segments", params={"start_page": 3, "end_page": 3}
        ).json()["segments"]
        e3_segs = client.get(
            f"/api/v1/books/{bid}/editions/{eid}/segments", params={"start_page": 3, "end_page": 3}
        ).json()["segments"]
        client.post(
            f"/api/v1/books/{bid}/editions/{eid}/anchors",
            json={
                "pivot_segment_ids": [p3_segs[-1]["segment_id"]],
                "edition_segment_ids": [e3_segs[-1]["segment_id"]],
            },
        ).raise_for_status()

        # 2. Complete the remaining pages (full book): page 3 must be skipped and manual anchor preserved!
        client.post(
            f"/api/v1/books/{bid}/ocr-job",
            json={
                "action": "start",
                "job_id": partial_job["id"],
                "edition_id": eid,
                "engine": "tesseract",
                "language": "eng",
                "auto_align": True,
            },
        ).raise_for_status()
        full_job = _wait_job(client, bid, eid, "finished")
        assert full_job["total"] == 4
        assert full_job["skipped"] == 1
        assert full_job["align_status"] == "done"

        detail = client.get(f"/api/v1/books/{bid}/editions/{eid}/alignment").json()
        assert detail["stats"]["manual_anchor_count"] == 1
        assert detail["stats"]["locked_count"] == 1


def test_delete_edition_races_with_start(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from app.routers import editions as editions_router
    from app.storage.pack_store import PackStore

    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "packs"))
    get_settings.cache_clear()
    monkeypatch.setattr(page_ocr, "engines", lambda *_: {"tesseract": ["eng"]})
    monkeypatch.setattr(page_ocr, "recognize", lambda _pdf, _pg, *_args: [_line("Scan text line.")])

    zh_pdf = _make_zh_primary_pdf(tmp_path / "zh.pdf", [["第一章", "正文测试"]])
    en_scan = _make_scan_only_pdf(tmp_path / "en.pdf", page_count=2)

    with TestClient(create_app(), base_url="http://127.0.0.1") as client:
        bid = client.post("/api/v1/books/import", json={"abs_path": str(zh_pdf)}).json()["book_id"]
        eid = client.post(
            f"/api/v1/books/{bid}/editions",
            json={"path": str(en_scan), "label": "EN Scan", "short_label": "EN", "language": "en"},
        ).json()["edition"]["edition_id"]

        in_delete = Event()
        allow_finish_delete = Event()
        orig_delete_dir = PackStore.delete_edition_dir

        def gated_delete_dir(self, book_id_arg: str, edition_id_arg: str):
            in_delete.set()
            allow_finish_delete.wait(3)
            return orig_delete_dir(self, book_id_arg, edition_id_arg)

        monkeypatch.setattr(PackStore, "delete_edition_dir", gated_delete_dir)

        with ThreadPoolExecutor(max_workers=2) as pool:
            del_fut = pool.submit(lambda: client.delete(f"/api/v1/books/{bid}/editions/{eid}"))
            assert in_delete.wait(3)
            start_fut = pool.submit(
                lambda: client.post(
                    f"/api/v1/books/{bid}/ocr-job",
                    json={"action": "start", "edition_id": eid, "engine": "tesseract", "language": "eng"},
                )
            )
            # Allow start attempt to hit deleting guard, then finish delete.
            time.sleep(0.05)
            allow_finish_delete.set()
            del_resp = del_fut.result()
            start_resp = start_fut.result()

        assert del_resp.status_code == 200
        assert start_resp.status_code in (404, 409)
        assert client.app.state.ocr_jobs.status(bid, eid) is None
        assert not (tmp_path / "packs" / f"{bid}.bookpack" / "editions" / eid).exists()
        assert editions_router  # keep module reference clean


def test_resume_checkpoint_during_auto_align(monkeypatch, tmp_path):
    from app.pipelines.ocr_jobs import Batch, OcrJobs
    from app.storage.pack_store import PackStore, atomic_write_json

    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "packs"))
    get_settings.cache_clear()
    monkeypatch.setattr(page_ocr, "engines", lambda *_: {"tesseract": ["eng"]})

    zh_pdf = _make_zh_primary_pdf(
        tmp_path / "zh_resume.pdf",
        [
            ["第一章 认识条件", "康德在 B132 提出先验统觉原则。"],
            ["第二章 类比", "实体在时间变迁中持存 A183。"],
        ],
    )
    en_scan = _make_scan_only_pdf(tmp_path / "en_resume.pdf", page_count=2)

    pages_ocr = {
        1: [_line("Chapter 1 Epistemic Conditions Kant introduces B132 apperception.")],
        2: [_line("Chapter 2 Analogies substance persists across time A183.")],
    }
    monkeypatch.setattr(page_ocr, "recognize", lambda _pdf, pg, *_args: pages_ocr[pg])

    with TestClient(create_app(), base_url="http://127.0.0.1") as client:
        bid = client.post("/api/v1/books/import", json={"abs_path": str(zh_pdf)}).json()["book_id"]
        eid = client.post(
            f"/api/v1/books/{bid}/editions",
            json={"path": str(en_scan), "label": "EN Scan", "short_label": "EN", "language": "en"},
        ).json()["edition"]["edition_id"]

        client.post(
            f"/api/v1/books/{bid}/ocr-job",
            json={"action": "start", "edition_id": eid, "engine": "tesseract", "language": "eng"},
        ).raise_for_status()
        _wait_job(client, bid, eid, "finished")

        # Simulate crash checkpoint right after last OCR page but before auto_align finished.
        store = PackStore(get_settings())
        _, res = store.resolve_edition(bid, eid)
        crashed = Batch(
            book=bid,
            edition_id=eid,
            sha=res.doc.sha256,
            engine="tesseract",
            language="eng",
            pages=[1, 2],
            native=0,
            auto_align=True,
            state="running",
            cursor=2,
            align_status="running",
        )
        jobs = client.app.state.ocr_jobs
        atomic_write_json(jobs._path(crashed.key), crashed)

    # New app startup reloads checkpoint and finishes auto-align without calling recognize again.
    monkeypatch.setattr(
        page_ocr,
        "recognize",
        lambda *_args, **_kw: (_ for _ in ()).throw(AssertionError("should not OCR page 0")),
    )
    with TestClient(create_app(), base_url="http://127.0.0.1") as client2:
        done = _wait_job(client2, bid, eid, "finished")
        assert done["cursor"] == 2
        assert done["align_status"] == "done"
        assert done["error"] == ""


def test_auto_align_preserves_concurrent_attach_and_delete(monkeypatch, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from app.routers import editions as editions_router

    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "packs"))
    get_settings.cache_clear()

    zh_pdf = _make_zh_primary_pdf(
        tmp_path / "zh_conc.pdf",
        [["第一章", "康德在 B132 讨论先验统觉原则。"], ["第二章", "实体在时间中持存。"]],
    )
    en_pdf = _make_zh_primary_pdf(
        tmp_path / "en_conc.pdf",
        [["Chapter 1", "Kant discusses B132 apperception."], ["Chapter 2", "Substance persists."]],
    )
    de_pdf = _make_zh_primary_pdf(
        tmp_path / "de_conc.pdf",
        [["Kapitel 1", "Kant B132 Apperzeption."]],
    )
    fr_pdf = _make_zh_primary_pdf(
        tmp_path / "fr_conc.pdf",
        [["Chapitre 1", "Kant B132 aperception."]],
    )

    with TestClient(create_app(), base_url="http://127.0.0.1") as client:
        bid = client.post("/api/v1/books/import", json={"abs_path": str(zh_pdf)}).json()["book_id"]
        en_id = client.post(
            f"/api/v1/books/{bid}/editions",
            json={"path": str(en_pdf), "label": "EN", "short_label": "EN", "language": "en"},
        ).json()["edition"]["edition_id"]
        de_id = client.post(
            f"/api/v1/books/{bid}/editions",
            json={"path": str(de_pdf), "label": "DE", "short_label": "DE", "language": "de"},
        ).json()["edition"]["edition_id"]

        entered, proceed = Event(), Event()
        orig_align = editions_router.align_editions

        def slow_align(*args, **kwargs):
            entered.set()
            proceed.wait(5)
            return orig_align(*args, **kwargs)

        monkeypatch.setattr(editions_router, "align_editions", slow_align)

        with ThreadPoolExecutor(max_workers=2) as pool:
            align_fut = pool.submit(lambda: client.post(f"/api/v1/books/{bid}/editions/{en_id}/align"))
            assert entered.wait(3)
            client.delete(f"/api/v1/books/{bid}/editions/{de_id}").raise_for_status()
            fr_att = client.post(
                f"/api/v1/books/{bid}/editions",
                json={"path": str(fr_pdf), "label": "FR", "short_label": "FR", "language": "fr"},
            )
            fr_att.raise_for_status()
            fr_id = fr_att.json()["edition"]["edition_id"]
            proceed.set()
            assert align_fut.result().status_code == 200

        eds = {e["edition_id"]: e for e in client.get(f"/api/v1/books/{bid}/editions").json()}
        assert en_id in eds and eds[en_id]["alignment_status"] == "ready"
        assert de_id not in eds
        assert fr_id in eds


def test_legacy_companion_reflow_and_search(monkeypatch, tmp_path):
    from app.schemas.bookpack import DocSlotInfo, PageBlock, PageData, PagesDocument, TocDocument
    from app.storage.pack_store import PackStore

    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "packs"))
    get_settings.cache_clear()

    zh_pdf = _make_zh_primary_pdf(tmp_path / "zh_leg.pdf", [["第一章", "中文测试段落。"]])
    with TestClient(create_app(), base_url="http://127.0.0.1") as client:
        bid = client.post("/api/v1/books/import", json={"abs_path": str(zh_pdf)}).json()["book_id"]
        store = PackStore(get_settings())
        manifest = store.get_manifest(bid)
        comp_doc = DocSlotInfo(
            slot="companion",
            abs_path=str(zh_pdf),
            sha256="deadbeef" * 8,
            page_count=1,
            file_size_bytes=zh_pdf.stat().st_size,
            extracted_at="2026-12-01T00:00:00Z",
            has_text_layer=True,
            language="en",
            source_type="pdf",
        )
        manifest.companion_doc = comp_doc
        store.save_manifest(manifest)
        store.save_toc(bid, TocDocument(doc_slot="companion"), slot="companion")
        comp_pages = PagesDocument(
            doc_slot="companion",
            source_pdf_sha256=comp_doc.sha256,
            page_count=1,
            pages=[
                PageData(
                    page_num=1,
                    page_label="1",
                    width_pt=460,
                    height_pt=640,
                    text="Legacy companion apperception passage.",
                    blocks=[
                        PageBlock(
                            block_id="c1-b1",
                            kind="paragraph",
                            text="Legacy companion apperception passage.",
                            bbox=[0.1, 0.1, 0.9, 0.2],
                        )
                    ],
                )
            ],
        )
        store.save_pages(bid, comp_pages, slot="companion")

        rf = client.get(f"/api/v1/books/{bid}/reflow", params={"slot": "companion", "start": 1, "end": 1})
        assert rf.status_code == 200, rf.text
        assert "apperception" in rf.json()[0]["blocks"][0]["text"]

        sr = client.get(f"/api/v1/books/{bid}/search", params={"slot": "companion", "q": "apperception"})
        assert sr.status_code == 200, sr.text
        assert len(sr.json()) == 1
        assert not (store.pack_dir(bid) / "editions" / "companion").exists()


def test_vision_batch_malformed_page_and_fatal_cursor(monkeypatch, tmp_path):
    from app.pipelines.ocr_jobs import Batch, OcrJobs
    from app.storage.pack_store import PackStore

    pdf = _make_scan_only_pdf(tmp_path / "malformed.pdf", page_count=3)
    monkeypatch.setattr(page_ocr, "engines", lambda *_: {"vision": ["auto"]})
    monkeypatch.setattr(page_ocr, "raster", lambda _pdf, pg: (f"png-{pg}".encode(), 460, 640))

    def fake_run(args, *, data=b"", timeout=75):
        return json.dumps(
            [
                {"ok": True, "rows": [{"text": "Good page 1", "confidence": 0.9, "bbox": [0.1, 0.1, 0.8, 0.2]}]},
                {"ok": True, "rows": [{"text": "Bad bbox", "confidence": 0.9, "bbox": [0.9, 0.9, 0.2, 0.2]}]},
                {"ok": True, "rows": [{"text": "Good page 3", "confidence": 0.9, "bbox": [0.1, 0.1, 0.8, 0.2]}]},
            ]
        )

    monkeypatch.setattr(page_ocr, "_run", fake_run)
    res = page_ocr.recognize_batch_vision(pdf, [1, 2, 3], batch_size=3)
    assert isinstance(res[1], list) and res[1][0].text == "Good page 1"
    assert isinstance(res[2], page_ocr.OcrError)
    assert isinstance(res[3], list) and res[3][0].text == "Good page 3"

    # Also test fatal conflict preserves failed prior pages & cursor order.
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "packs2"))
    get_settings.cache_clear()
    zh = _make_zh_primary_pdf(tmp_path / "zh_f.pdf", [["一", "二"]])
    en = _make_scan_only_pdf(tmp_path / "en_f.pdf", page_count=3)
    with TestClient(create_app(), base_url="http://127.0.0.1") as client:
        bid = client.post("/api/v1/books/import", json={"abs_path": str(zh)}).json()["book_id"]
        eid = client.post(
            f"/api/v1/books/{bid}/editions",
            json={"path": str(en), "label": "EN F", "short_label": "EN", "language": "en"},
        ).json()["edition"]["edition_id"]
        store = PackStore(get_settings())
        _, resolved = store.resolve_edition(bid, eid)
        from app.pipelines import ocr_jobs as ocr_jobs_mod

        monkeypatch.setattr(page_ocr, "_DEFAULT_RECOGNIZE", page_ocr.recognize)
        monkeypatch.setattr(
            ocr_jobs_mod,
            "recognize_batch_vision",
            lambda _pdf, chunk, batch_size=8: {
                1: page_ocr.OcrError("page 1 error"),
                2: [_line("page 2 ok")],
                3: [_line("page 3 conflict")],
            },
        )
        orig_pub = ocr_jobs_mod.publish_batch_record

        def pub_with_conflict(st, man, ed_id, pg, eng, lang, items, *, pdf):
            if pg == 3:
                raise ocr_jobs_mod.RepairConflict("并发校订冲突")
            return orig_pub(st, man, ed_id, pg, eng, lang, items, pdf=pdf)

        monkeypatch.setattr(ocr_jobs_mod, "publish_batch_record", pub_with_conflict)
        jobs = client.app.state.ocr_jobs
        job = Batch(
            book=bid,
            edition_id=eid,
            sha=resolved.doc.sha256,
            engine="vision",
            language="auto",
            pages=[1, 2, 3],
            native=0,
            state="running",
        )
        with jobs.lock:
            jobs.jobs[job.key] = job
        jobs._step(job)
        st = jobs.status(bid, eid)
        assert st["state"] == "paused"
        assert st["cursor"] == 2
        assert 1 in st["failed"]


def test_manual_anchor_local_realign_respects_low_conf_cap(monkeypatch, tmp_path):
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "packs"))
    get_settings.cache_clear()
    monkeypatch.setattr(page_ocr, "engines", lambda *_: {"tesseract": ["eng"]})

    zh_pdf = _make_zh_primary_pdf(
        tmp_path / "zh_cap.pdf",
        [
            ["第一章", "第一段 康德提出 B132 先验统觉。", "第二段 客观有效性依赖直观形式。", "第三段 范畴应用于经验对象。"],
        ],
    )
    en_scan = _make_scan_only_pdf(tmp_path / "en_cap.pdf", page_count=1)
    monkeypatch.setattr(
        page_ocr,
        "recognize",
        lambda *_a: [
            _line("First paragraph Kant proposes B132 apperception.", 0.95, bbox=(0.1, 0.10, 0.9, 0.18)),
            _line("Second paragraph objective validity relies on intuition.", 0.50, bbox=(0.1, 0.30, 0.9, 0.38)),
            _line("Third paragraph categories apply to objects of experience.", 0.50, bbox=(0.1, 0.50, 0.9, 0.58)),
        ],
    )

    with TestClient(create_app(), base_url="http://127.0.0.1") as client:
        bid = client.post("/api/v1/books/import", json={"abs_path": str(zh_pdf)}).json()["book_id"]
        eid = client.post(
            f"/api/v1/books/{bid}/editions",
            json={"path": str(en_scan), "label": "EN Cap", "short_label": "EN", "language": "en"},
        ).json()["edition"]["edition_id"]
        client.post(
            f"/api/v1/books/{bid}/ocr-job",
            json={"action": "start", "edition_id": eid, "engine": "tesseract", "language": "eng", "auto_align": True},
        ).raise_for_status()
        _wait_job(client, bid, eid, "finished")

        p_segs = [
            s
            for s in client.get(f"/api/v1/books/{bid}/editions/primary/segments").json()["segments"]
            if s["kind"] != "footnote"
        ]
        e_segs = [
            s
            for s in client.get(f"/api/v1/books/{bid}/editions/{eid}/segments").json()["segments"]
            if s["kind"] != "footnote"
        ]
        pinned = client.post(
            f"/api/v1/books/{bid}/editions/{eid}/anchors",
            json={
                "pivot_segment_ids": [p_segs[1]["segment_id"]],
                "edition_segment_ids": [e_segs[1]["segment_id"]],
            },
        )
        pinned.raise_for_status()
        detail = client.get(
            f"/api/v1/books/{bid}/editions/{eid}/alignment", params={"include_links": True}
        ).json()
        unlocked_low = [
            lnk
            for lnk in detail["segment_links"]
            if not lnk["locked"] and any(e_segs[-1]["segment_id"] == sid for sid in lnk["edition_segment_ids"])
        ]
        assert unlocked_low and all(lnk["confidence"] <= 0.78 for lnk in unlocked_low)


def test_cached_page_numbers_ignores_corrupt_and_dataless(tmp_path):
    pages_dir = tmp_path / "ocr" / "pages"
    pages_dir.mkdir(parents=True)
    sha = "a" * 64
    # Valid page 1
    (pages_dir / "1.json").write_text(
        json.dumps({"source_sha256": sha, "page_num": 1, "lines": [{"text": "ok"}]}),
        encoding="utf-8",
    )
    # Corrupt non-JSON containing SHA string (page 2)
    (pages_dir / "2.json").write_text(f"{{corrupt {sha}", encoding="utf-8")
    # Wrong internal page_num (page 3 says page_num=9)
    (pages_dir / "3.json").write_text(
        json.dumps({"source_sha256": sha, "page_num": 9, "lines": [{"text": "wrong"}]}),
        encoding="utf-8",
    )
    assert page_ocr.cached_page_numbers(tmp_path, sha, 5) == [1]


def test_ocr_choose_auto_refresh_qa_gate_and_not_covered_reason(monkeypatch, tmp_path):
    from app.routers.qa import _build_parallel_excerpt
    from app.schemas.alignment import AlignmentFile, SegmentGroupLink
    from app.storage.pack_store import PackStore

    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "packs"))
    get_settings.cache_clear()
    monkeypatch.setattr(page_ocr, "engines", lambda *_: {"tesseract": ["eng"]})

    zh_pdf = _make_zh_primary_pdf(
        tmp_path / "zh_cov.pdf",
        [
            ["第1章 导论", "第一段 康德提出 B132 先验统觉原理。"],
            ["第2章 演绎", "第二段 超越感性与客观有效性论证 A111。"],
        ],
    )
    en_scan = _make_scan_only_pdf(tmp_path / "en_cov.pdf", page_count=4)
    monkeypatch.setattr(
        page_ocr,
        "recognize",
        lambda _pdf, pg, *_a: (
            [_line("Chapter 1 Introduction", bbox=(0.12, 0.10, 0.60, 0.15)), _line("First paragraph Kant proposes B132 apperception.", bbox=(0.12, 0.22, 0.88, 0.30))]
            if pg == 1
            else []
        ),
    )

    with TestClient(create_app(), base_url="http://127.0.0.1") as client:
        bid = client.post("/api/v1/books/import", json={"abs_path": str(zh_pdf)}).json()["book_id"]
        eid = client.post(
            f"/api/v1/books/{bid}/editions",
            json={"path": str(en_scan), "label": "EN Scan", "short_label": "EN", "language": "en"},
        ).json()["edition"]["edition_id"]

        # Only OCR page 1 out of 4
        client.post(
            f"/api/v1/books/{bid}/ocr-job",
            json={
                "action": "start",
                "edition_id": eid,
                "engine": "tesseract",
                "language": "eng",
                "start_page": 1,
                "end_page": 1,
                "auto_align": True,
            },
        ).raise_for_status()
        _wait_job(client, bid, eid, "finished")

        # 1) Page 2 in zh maps beyond covered page 1 -> unmatched_reason == "not_covered"
        par = client.get(
            f"/api/v1/books/{bid}/parallel",
            params={"edition": "primary", "target": eid, "start_page": 2, "end_page": 2},
        )
        assert par.status_code == 200, par.text
        body = par.json()
        assert body["target_ocr_covered_pages"] == 1
        assert body["target_total_pages"] == 4
        assert any(m["unmatched_reason"] == "not_covered" for m in body["matches"])

        # 2) Pin an anchor on page 1, then revise OCR lines on page 1 via /versions
        zh_segs = client.get(f"/api/v1/books/{bid}/editions/primary/segments").json()["segments"]
        en_segs = client.get(f"/api/v1/books/{bid}/editions/{eid}/segments").json()["segments"]
        zh_p1_sid = [s["segment_id"] for s in zh_segs if "B132" in s["text"]][0]
        en_p1_sid = [s["segment_id"] for s in en_segs if "B132" in s["text"]][0]
        client.post(
            f"/api/v1/books/{bid}/editions/{eid}/anchors",
            json={"pivot_segment_ids": [zh_p1_sid], "edition_segment_ids": [en_p1_sid]},
        ).raise_for_status()

        hist = client.get(f"/api/v1/books/{bid}/ocr/1/versions", params={"edition": eid}).json()
        rev = hist[0]["record"]["revision"]
        edited = client.post(
            f"/api/v1/books/{bid}/ocr/1/versions",
            params={"edition": eid},
            json={
                "expected": rev,
                "lines": [
                    "Chapter 1 Introduction",
                    "First paragraph Kant defends B132 transcendental apperception carefully.",
                ],
            },
        )
        assert edited.status_code == 200, edited.text

        # Segments rebuilt and locked anchor preserved
        en_segs_after = client.get(f"/api/v1/books/{bid}/editions/{eid}/segments").json()["segments"]
        assert any("defends B132 transcendental apperception carefully" in s["text"] for s in en_segs_after)
        detail = client.get(
            f"/api/v1/books/{bid}/editions/{eid}/alignment", params={"include_links": True}
        ).json()
        assert detail["stats"]["manual_anchor_count"] == 1
        assert any(lnk["locked"] for lnk in detail["segment_links"])

        # 3) _build_parallel_excerpt skips stale and <0.60 unlocked links
        store = PackStore(get_settings())
        manifest = store.get_manifest(bid)
        zh_all = store.get_segments(bid, "primary")
        en_all = store.get_segments(bid, eid)
        assert zh_all is not None and en_all is not None
        store.save_edition_alignment(
            bid,
            eid,
            AlignmentFile(
                pivot_edition_id="primary",
                target_edition_id=eid,
                strategy="test",
                pivot_segments_revision=zh_all.source_revision,
                edition_segments_revision=en_all.source_revision,
                segment_links=[
                    SegmentGroupLink(
                        link_id="bad-stale",
                        pivot_segment_ids=[zh_p1_sid],
                        edition_segment_ids=[en_segs_after[-1]["segment_id"]],
                        confidence=0.95,
                        locked=False,
                        stale=True,
                    ),
                    SegmentGroupLink(
                        link_id="bad-low",
                        pivot_segment_ids=[zh_p1_sid],
                        edition_segment_ids=[en_segs_after[-1]["segment_id"]],
                        confidence=0.45,
                        locked=False,
                        stale=False,
                    ),
                ],
            ),
        )
        excerpt = _build_parallel_excerpt(
            store,
            bid,
            manifest,
            active_edition_id="primary",
            parallel_edition_id=eid,
            focus_page=1,
            selection=None,
        )
        assert excerpt is None

