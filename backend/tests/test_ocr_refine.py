"""Isolated tests for Stage-2 pluggable crop refinement & archive isolation."""
from __future__ import annotations

import base64
import hashlib
import json
import sys
import time
from pathlib import Path

import pymupdf
import pytest
from test_page_ocr import local, make_scan

from app.config import Settings
from app.pipelines import ocr_archive, ocr_refine, page_ocr


def _make_multicolumn_or_skew_scan(path: Path) -> Path:
    with pymupdf.open() as doc:
        with pymupdf.open() as src:
            sp = src.new_page(width=600, height=840)
            for i in range(6):
                sp.insert_text((45, 90 + i * 32), f"Left col line {i} Erkenntiliss", fontsize=14)
                sp.insert_text((320, 90 + i * 32), f"Right col line {i}", fontsize=14)
            img = sp.get_pixmap(matrix=pymupdf.Matrix(2, 2)).tobytes("png")
        pg = doc.new_page(width=600, height=840)
        pg.insert_image(pg.rect, stream=img)
        doc.save(path)
    return path


def test_anti_bleed_crop_and_pixel_cap(tmp_path):
    pdf = _make_multicolumn_or_skew_scan(tmp_path / "cols.pdf")
    lines = [
        page_ocr.OcrLine(text="Left line", confidence=0.9, bbox=(0.08, 0.10, 0.45, 0.13)),
        page_ocr.OcrLine(text="Right line", confidence=0.9, bbox=(0.53, 0.10, 0.90, 0.13)),
        page_ocr.OcrLine(text="Left next", confidence=0.9, bbox=(0.08, 0.14, 0.45, 0.17)),
    ]
    cbox = ocr_refine.safe_line_crop_box(lines, 0)
    # Right edge must stop at midpoint between left and right columns: (0.45 + 0.53)/2 = 0.49
    assert cbox[2] <= 0.49 + 1e-6
    # Bottom edge must stop at midpoint between row 0 and row 2: (0.13 + 0.14)/2 = 0.135
    assert cbox[3] <= 0.135 + 1e-6

    png = ocr_refine.render_crop_png(
        pdf, 1, cbox,
        max_w=ocr_refine.LINE_MAX_WIDTH, max_h=ocr_refine.LINE_MAX_HEIGHT,
        max_pixels=ocr_refine.LINE_MAX_WIDTH * ocr_refine.LINE_MAX_HEIGHT,
    )
    pix = pymupdf.Pixmap(png)
    assert pix.width <= ocr_refine.LINE_MAX_WIDTH and pix.height <= ocr_refine.LINE_MAX_HEIGHT

    big_png = ocr_refine.render_crop_png(
        pdf, 1, (0.05, 0.05, 0.95, 0.95),
        max_w=ocr_refine.BLOCK_MAX_SIDE, max_h=ocr_refine.BLOCK_MAX_SIDE,
        max_pixels=ocr_refine.BLOCK_MAX_PIXELS, target_scale=12.0,
    )
    bpix = pymupdf.Pixmap(big_png)
    assert max(bpix.width, bpix.height) <= ocr_refine.BLOCK_MAX_SIDE
    assert bpix.width * bpix.height <= ocr_refine.BLOCK_MAX_PIXELS


def test_block_to_line_fallback_and_skew_gate(tmp_path):
    pdf = make_scan(tmp_path / "gate.pdf")
    non_skew_lines = [
        page_ocr.OcrLine(text=f"Line {i} Erkenntiliss", confidence=0.9, bbox=(0.1, 0.10 + i * 0.06, 0.8, 0.14 + i * 0.06))
        for i in range(5)
    ]
    prev = page_ocr.PageOcr(
        version=1, source_sha256="abc", page_num=1, engine="vision", language="auto",
        created_at="2026-12-13T00:00:00Z", lines=non_skew_lines,
    )

    class MismatchRefiner:
        id = "mismatch"
        label = "M"
        kind = "mock"
        calls = 0

        def status(self):
            return ocr_refine.RefinerStatus(id="mismatch", label="M", kind="mock", available=True)

        def refine_crop(self, png_bytes, *, hint_lines=None):
            self.calls += 1
            if self.calls == 1:
                # Block call merges into 2 paragraphs -> triggers strict line-count fallback to per-line
                return ocr_refine.CropTextOutput(lines=["Para 1", "Para 2"], raw_text="Para 1\nPara 2")
            return ocr_refine.CropTextOutput(lines=["Fixed single line"], raw_text="Fixed single line")

    refiner = MismatchRefiner()
    cand, res = ocr_refine.refine_page_lines(pdf, prev, [0, 1, 2, 3], refiner, mode="auto")
    assert cand is not None
    assert res.actual_mode == "line" and res.fallback_used is True and not res.alignment_mismatch
    assert refiner.calls == 5  # 1 block + 4 per-line calls
    assert len(res.diffs) == 4 and all(d.new_text == "Fixed single line" for d in res.diffs)

    # Skew overlap (> 25% vertical overlap between consecutive same-column boxes): MUST NOT fall back to PerLine!
    skew_lines = [
        page_ocr.OcrLine(text=f"Skew {i}", confidence=0.9, bbox=(0.1, 0.10 + i * 0.03, 0.8, 0.15 + i * 0.03))
        for i in range(4)
    ]
    skew_prev = prev.model_copy(update={"lines": skew_lines})
    assert ocr_refine.detect_line_skew_overlap(skew_lines, [0, 1, 2, 3]) is True
    skew_refiner = MismatchRefiner()
    skew_cand, skew_res = ocr_refine.refine_page_lines(pdf, skew_prev, [0, 1, 2, 3], skew_refiner, mode="auto")
    assert skew_cand is None
    assert skew_res.skew_overlap is True
    assert skew_res.alignment_mismatch is True
    assert skew_res.actual_mode == "block"
    assert skew_refiner.calls == 1  # Strictly stopped after mismatched block, never called per-line
    assert skew_res.block_crop_png_b64 is not None
    assert "禁止回退单行" in skew_res.warning


def test_http_loopback_validation():
    bad = ocr_refine.HttpCropRefiner("https://example.com/refine")
    assert not bad.status().available
    with pytest.raises(page_ocr.OcrError):
        bad.refine_crop(b"\x89PNG\r\n\x1a\n")
    ok = ocr_refine.HttpCropRefiner("http://127.0.0.1:9999")
    assert ok.status().available


def test_subprocess_refiner_lazy_start_and_idle_unload(tmp_path):
    worker = tmp_path / "dummy_worker.py"
    worker.write_text(
        "import json, sys\n"
        "sys.stdout.write(json.dumps({'ready': True}) + '\\n')\n"
        "sys.stdout.flush()\n"
        "for raw in sys.stdin:\n"
        "    req = json.loads(raw)\n"
        "    if req.get('cmd') == 'quit': break\n"
        "    sys.stdout.write(json.dumps({'id': req['id'], 'ok': True, 'lines': ['Clean output'], 'raw_text': 'Clean output'}) + '\\n')\n"
        "    sys.stdout.flush()\n",
        encoding="utf-8",
    )
    mgr = ocr_refine.ManagedSubprocessRefiner(f'"{sys.executable}" "{worker}"' , idle_seconds=1)
    assert mgr.status().available
    assert not mgr.is_running()
    out = mgr.refine_crop(b"\x89PNG\r\n\x1a\n")
    assert out.lines == ["Clean output"]
    assert mgr.is_running()
    # Wait past idle_seconds (worker checks min 5s? Note ManagedSubprocessRefiner clamps max(5, idle_seconds))
    mgr.idle_seconds = 0.3
    mgr._schedule_idle_unload()
    time.sleep(0.6)
    assert not mgr.is_running()
    mgr.shutdown()


def test_refine_api_candidate_isolation_adoption_and_legacy_compat(local, tmp_path, monkeypatch):
    pdf = make_scan(tmp_path / "refine_flow.pdf")
    before = pdf.read_bytes()
    imp = local.post("/api/v1/books/import", json={"abs_path": str(pdf)}).json()
    bid = imp["book_id"]
    base = f"/api/v1/books/{bid}"
    root = tmp_path / "packs" / f"{bid}.bookpack"

    monkeypatch.setenv("SCHOLIUM_OCR_REFINER_MOCK", "1")
    from app.config import get_settings
    get_settings.cache_clear()
    try:
        refs = local.get("/api/v1/system/ocr/refiners").json()["refiners"]
        assert any(r["id"] == "mock_refiner" and r["available"] for r in refs)

        monkeypatch.setattr(page_ocr, "engines", lambda *_: {"vision": ["auto"]})
        stage1_lines = [
            page_ocr.OcrLine(text="Die Erkenntiliss iſt hier", confidence=1.0, bbox=(0.10, 0.12, 0.70, 0.16)),
            page_ocr.OcrLine(text="woll klar und deutlich.", confidence=1.0, bbox=(0.10, 0.18, 0.70, 0.22)),
        ]
        monkeypatch.setattr(page_ocr, "recognize", lambda *_: stage1_lines)
        stage1 = local.post(base + "/ocr/1", json={"engine": "vision", "language": "auto"}).json()
        s1_rev = stage1["revision"]

        # Verify legacy JSON without `refinement` key still loads with identical revision hash
        legacy_path = root / "ocr" / "pages" / "1.json"
        raw_legacy = json.loads(legacy_path.read_text())
        raw_legacy.pop("refinement", None)
        legacy_path.write_text(json.dumps(raw_legacy))
        assert local.get(base + "/ocr/1").json()["revision"] == s1_rev

        # Stale expected revision -> 409
        assert local.post(base + "/ocr/1/refine", json={
            "expected": "stale", "line_indices": [0, 1], "mode": "line",
        }).status_code == 409

        # Busy engine_slot -> 409
        assert ocr_archive.engine_slot.acquire(blocking=False)
        try:
            assert local.post(base + "/ocr/1/refine", json={
                "expected": s1_rev, "line_indices": [0, 1], "mode": "line",
            }).status_code == 409
        finally:
            ocr_archive.engine_slot.release()

        # Run Stage-2 refinement -> archives candidate ONLY, active page and search index remain Stage-1!
        res = local.post(base + "/ocr/1/refine", json={
            "expected": s1_rev, "line_indices": [0, 1], "mode": "line",
        }).json()
        assert res["candidate_key"]
        assert res["diffs"][0]["old_text"] == "Die Erkenntiliss iſt hier"
        assert res["diffs"][0]["new_text"] == "Die Erkenntniss ist hier"
        assert res["diffs"][1]["new_text"] == "wohl klar und deutlich."
        assert base64.b64decode(res["diffs"][0]["crop_png_b64"]).startswith(b"\x89PNG\r\n\x1a\n")
        assert res["record"]["lines"][0]["bbox"] == [0.10, 0.12, 0.70, 0.16]
        # Active cache & search index must NOT be overwritten
        assert local.get(base + "/ocr/1").json()["revision"] == s1_rev
        assert local.get(base + "/search", params={"q": "Erkenntniss"}).json() == []
        # Archive has candidate
        hist = local.get(base + "/ocr/1/versions").json()
        assert len(hist) == 2

        # Protect corrected=True revision from any Stage-2 candidate overwrite
        reviewed = local.post(base + "/ocr/1/versions", json={
            "expected": s1_rev,
            "lines": ["Manual confirmed line", "Manual second line"],
        }).json()
        assert reviewed["corrected"] is True
        res2 = local.post(base + "/ocr/1/refine", json={
            "expected": reviewed["revision"], "line_indices": [0], "mode": "line",
        }).json()
        assert res2["candidate_key"]
        assert local.get(base + "/ocr/1").json()["revision"] == reviewed["revision"]

        # Explicitly adopt Stage-2 candidate version via existing revise endpoint -> bbox kept & searchable!
        adopted = local.post(base + "/ocr/1/versions", json={
            "expected": reviewed["revision"], "version": res["candidate_key"],
        }).json()
        assert adopted["lines"][0]["bbox"] == [0.10, 0.12, 0.70, 0.16]
        assert adopted["lines"][0]["text"] == "Die Erkenntniss ist hier"
        hits = local.get(base + "/search", params={"q": "Erkenntniss"}).json()
        assert len(hits) == 1 and hits[0]["box" if "box" in hits[0] else "bbox"] == [0.10, 0.12, 0.70, 0.16]

        assert local.post(base + "/ocr/1/refine", json={
            "expected": reviewed["revision"], "region_bbox": [0.05,0.1,0.85,0.4],
        }).status_code == 409
        assert local.get(base + "/ocr/1").json()["revision"] == adopted["revision"]
        # Manual region_bbox refinement works and does not touch active cache
        reg = local.post(base + "/ocr/1/refine", json={
            "expected": adopted["revision"], "region_bbox": [0.05, 0.10, 0.85, 0.40],
        }).json()
        assert reg["region_bbox"] == [0.05, 0.1, 0.85, 0.4]
        assert base64.b64decode(reg["crop_png_b64"]).startswith(b"\x89PNG\r\n\x1a\n")
        assert local.get(base + "/ocr/1").json()["revision"] == adopted["revision"]
        assert pdf.read_bytes() == before
    finally:
        ocr_refine.shutdown_refiners()
        get_settings.cache_clear()


def _page(boxes):
    return page_ocr.PageOcr(version=1, source_sha256="test", page_num=1, engine="vision",
        language="auto", created_at="t", lines=[
            page_ocr.OcrLine(text=f"row {i}", confidence=.91, bbox=box)
            for i, box in enumerate(boxes)])


@pytest.mark.parametrize("size,box,width,height,pixels", [
    ((7200, 1200), (.01, .02, .99, .98), 1280, 192, 1280*192),
    ((600, 840), (.05, .05, .95, .95), 1280, 1280, 900000),
    ((1040, 900), (.111, .21, .991, .27), 1280, 192, 1280*192),
])
def test_strict_pixels(tmp_path, size, box, width, height, pixels):
    pdf = tmp_path/"large.pdf"
    with pymupdf.open() as doc:
        doc.new_page(width=size[0], height=size[1])
        doc.save(pdf)
    pix = pymupdf.Pixmap(ocr_refine.render_crop_png(pdf, 1, box, max_w=width,
                                                   max_h=height, max_pixels=pixels))
    assert pix.width <= width and pix.height <= height and pix.width*pix.height <= pixels


def test_interleaved_skew_blocks_individual_candidates(tmp_path):
    pdf = make_scan(tmp_path/"scan.pdf")
    rows = _page([(.05,.10,.43,.20),(.51,.10,.94,.20),(.04,.15,.41,.25)])
    assert ocr_refine.detect_line_skew_overlap(rows.lines, [0])
    for mode in ("auto", "line"):
        with pytest.raises(page_ocr.OcrError, match="重叠"):
            ocr_refine.refine_page_lines(pdf, rows, [0], ocr_refine.MockCropRefiner(), mode=mode)


def test_multiple_transcribed_rows_never_merge_into_one_box(tmp_path):
    pdf = make_scan(tmp_path/"scan.pdf")
    class Split(ocr_refine.MockCropRefiner):
        def refine_crop(self, *args, **kwargs):
            return ocr_refine.CropTextOutput(["one", "another"], "one\nanother")
    prev = _page([(.10,.10,.75,.15)])
    with pytest.raises(page_ocr.OcrError, match="行"):
        ocr_refine.refine_page_lines(pdf, prev, [0], Split())


def test_pre_refinement_history_keeps_original_key(tmp_path):
    previous = _page([(.10,.10,.75,.15)])
    data = previous.model_dump_json(exclude={"refinement"}).encode()
    old_id = hashlib.sha256(data).hexdigest()
    folder = tmp_path/"ocr/versions/1"
    folder.mkdir(parents=True)
    (folder/(old_id+".json")).write_bytes(data)
    assert old_id in ocr_archive.versions(tmp_path, "test", 1)
    assert ocr_archive.version_id(previous) == old_id


def test_missing_binary_reports_unavailable():
    assert not ocr_refine.ManagedSubprocessRefiner("not-a-real-refiner-x80").status().available


@pytest.mark.parametrize("fault", ["early", "bad", "badid", "handshake", "blocked", "reading", "stderr"])
def test_worker_recovery_and_boundaries(tmp_path, monkeypatch, fault):
    import subprocess
    import os
    worker = tmp_path / "dummy worker.py"
    worker.write_text("""
import sys, os, json, time, signal
fault=sys.argv[1]
if hasattr(signal,"SIGTERM"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
assert "GEMINI_API_KEY" not in os.environ and "SCHOLIUM_DATA_DIR" not in os.environ
if fault=="early": sys.exit(2)
if fault=="bad": print("[]",flush=True)
if fault=="handshake" or fault=="bad": time.sleep(20)
if fault=="stderr": sys.stderr.write("s"*400000);sys.stderr.flush()
print('{"ready":true}',flush=True)
if fault=="blocked": time.sleep(20)
req=json.loads(input())
if fault=="reading": time.sleep(20)
print(json.dumps({"id":"wrong" if fault=="badid" else req["id"],"ok":True,"lines":["ok"]}),flush=True)
time.sleep(20)
""", encoding="utf8")
    monkeypatch.setenv("GEMINI_API_KEY", "test-only")
    children = []
    spawn = subprocess.Popen
    def capture(*args, **kwargs):
        child = spawn(*args, **kwargs)
        children.append(child)
        return child
    monkeypatch.setattr(subprocess, "Popen", capture)
    manager = ocr_refine.ManagedSubprocessRefiner(f'"{sys.executable}" "{worker}" {fault}')
    manager.startup_timeout = .4 if fault == "handshake" else 3
    manager.request_timeout = .35 if fault in ("blocked","reading") else 2
    start = time.monotonic()
    try:
        if fault == "stderr":
            assert manager.refine_crop(b"test").lines == ["ok"]
        else:
            with pytest.raises(page_ocr.OcrError):
                manager.refine_crop(b"x"*1_000_000)
            assert not manager.is_running()
    finally:
        manager.shutdown()
    assert children and all(p.returncode is not None and p.stdout.closed and p.stdin.closed for p in children)
    assert time.monotonic()-start < 8


def test_windows_binary_and_stage2_output_contract():
    assert ocr_refine._command_args(r'"C:\Program Files\OCR\python.exe" D:\model\main.py', windows=True) == [
        r"C:\Program Files\OCR\python.exe",r"D:\model\main.py"]
    for data in [None, [], {"lines": "fake"}, {"lines":[None]}, {"lines":[]}]:
        with pytest.raises(page_ocr.OcrError):
            ocr_refine._text_output(data)
    assert not ocr_refine.HttpCropRefiner("http://user:secret@localhost/refine").status().available
    assert not ocr_refine.HttpCropRefiner("http://localhost:x").status().available


def test_true_line_crops_allow_dense_footnotes(tmp_path):
    pdf = make_scan(tmp_path/"notes.pdf")
    prev = _page([(.08,.3,.55,.303)])
    candidate, res = ocr_refine.refine_page_lines(pdf,prev,[0],ocr_refine.MockCropRefiner())
    assert candidate.lines[0].bbox == prev.lines[0].bbox
    assert res.diffs[0].crop_png_b64
