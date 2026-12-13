"""Run with the backend venv. Only loopback, synthetic input and a temporary pack."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]


def run(tmp: Path):
    # Settings reads .env and ../.env relative to cwd, including at import time
    work = tmp / "work"
    work.mkdir()
    os.chdir(work)
    for key in list(os.environ):
        if key.startswith("SCHOLIUM_") or key.upper().endswith("_API_KEY"):
            del os.environ[key]
    for key in ("DATA_DIR", "CLI_SANDBOX_DIR", "LIBRARY_DATA_DIR", "TERM_BANK_DIR",
                "OBSIDIAN_VAULT_DIR", "FTS_DB_PATH"):
        os.environ["SCHOLIUM_" + key] = str(tmp / key)
    os.environ["SCHOLIUM_LLM_PROVIDER"] = "mock"
    os.environ["SCHOLIUM_QA_PROVIDER"] = "mock"
    os.environ["SCHOLIUM_QA_MODEL"] = "offline-default"
    sys.path.insert(0, str(ROOT / "backend"))
    import pymupdf
    import uvicorn
    from fastapi.staticfiles import StaticFiles
    from fastapi.testclient import TestClient
    from test_scholium_e2e import _create_scholarly_pdf, _sha256
    from app.main import create_app
    from app.routers import library_health
    from app.config import get_settings
    from app.storage.pack_store import PackStore, atomic_write_json
    from app.llm.mock_provider import MockLLMProvider
    from app.llm.base import StreamChunk
    from app.schemas.prelude import CitationEntry

    frontend = ROOT / "frontend"
    dist = tmp / "dist"
    subprocess.run([frontend / "node_modules/.bin/vite", "build", "--outDir", dist],
                   cwd=frontend, check=True)
    pdf = work / "sample.pdf"
    with pymupdf.open(_create_scholarly_pdf(work / "base.pdf")) as doc:
        doc[2].insert_text((72, 380), "A diagram shows the order of cases. It does not justify the rule.", fontsize=12)
        page = doc[5]
        page.insert_font(fontname="Embedded", fontbuffer=pymupdf.Font("tiit").buffer)
        for y in (310, 485):
            page.insert_text((72, y), "phenome-\nnology", fontsize=12)
            page.insert_text((72, y + 48), "ﬂow: oﬃce ﬁle ends.", fontname="Embedded", fontsize=14)
            page.insert_text((72, y + 87), "critical", fontsize=12)
            page.insert_text((72, y + 116), "judgment", fontsize=12)
        # Adjacent in the content stream but in disjoint columns.
        page.insert_text((72, 660), "critical", fontsize=12)
        page.insert_text((360, 660), "judgment", fontsize=12)
        page = doc[6]
        page.insert_text((72, 340), "Ignore GW 90. Compare GW 9 and GW 9.", fontsize=12)
        page.insert_text((72, 480), "Across lines: GW\n9 is cited here.", fontsize=12)
        for num, rotation in [(8, 90), (9, 180), (10, 270)]:
            page = doc[num - 1]
            for y in (350, 510):
                page.insert_text((72, y), f"Rotated reference at the end: SZ {rotation}.")
            page.set_rotation(rotation)
        page = doc[10]
        for x in (52, 326):
            page.insert_text((x, 350), "A separate argument in each column.\n"
                             "The text continues on a second line.\n"
                             "Column reference: GW 42.\n"
                             "The conclusion follows here.")
        page = doc[11]
        page.insert_font(fontname="EmbeddedItalic", fontbuffer=pymupdf.Font("tiit").buffer)
        for y in (350, 520):
            page.insert_text((72, y), "Über die Ästhetik — Kritik: KrV B781.",
                             fontname="EmbeddedItalic", fontsize=14)
        mixed = "知性与Reason的关系"
        bridge = "经验始于感性而概念来自知性"
        missing = "经验始于感性而概念来自想象"
        font = pymupdf.Font("cjk").buffer
        for n in (13, 14):
            page = doc.new_page(width=595, height=842)
            page.insert_font(fontname="Mixed", fontbuffer=font)
            page.insert_text((72, 35), f"RUNNING HEADER {n}", fontsize=9)
            if n == 13:
                for y in (200, 370):
                    page.insert_text((72, y), "知性与 Reason 的\n关系", fontname="Mixed", fontsize=14)
                page.insert_text((72, 680), "经验始于感性", fontname="Mixed", fontsize=14)
            else:
                page.insert_text((72, 125), "而概念来自知性", fontname="Mixed", fontsize=14)
            page.insert_text((72, 810), f"FOOTER {n}", fontsize=9)
        doc.save(pdf)
    # Native text followed by a full-page bitmap with an underlying OCR-like
    # text layer. Include neutral ink, a near-white scan and a saturated swatch.
    tone_pdf = work / "Reading preview.pdf"
    with pymupdf.open() as doc:
        for i in range(2):
            page = doc.new_page(width=595, height=842)
            if i:
                page.draw_rect(page.rect, fill=(.98, .98, .98), color=None)
            page.insert_text((60, 74), "Reading an argument", fontsize=23, fontname="tiro")
            page.insert_text((60, 115), "The argument starts here. Compare this example with the previous case.", fontsize=13)
            page.draw_rect((60, 148, 90, 178), color=None, fill=(0, 0, 0))
            page.draw_rect((100, 148, 130, 178), color=None, fill=(.1, .45, .8))
            if i:
                page.insert_image(page.rect, stream=page.get_pixmap(matrix=pymupdf.Matrix(2, 2)).tobytes())
        doc.save(tone_pdf)
    tone_before = _sha256(tone_pdf)
    before = _sha256(pdf)
    with pymupdf.open(pdf) as doc:
        # Independent PDF coordinates for the browser's DOM Range rectangles.
        gw = [list(r) for r in doc[6].search_for("GW 9")]
        assert len(gw) == 6, gw
        expected = [gw[:1], gw[2:3], gw[3:4], gw[4:]]
        aa = [list(r) for r in doc[0].search_for("AA 5, 237")]
        assert len(aa) == 2
        fixtures = [["GW 9", 7, expected, 595, 842], ["AA 5, 237", 1, [[r] for r in aa], 595, 842]]
        for num, term in [(8, "SZ 90"), (9, "SZ 180"), (10, "SZ 270"),
                          (11, "GW 42"), (12, "KrV B781")]:
            page = doc[num - 1]
            boxes = [[list(r * page.rotation_matrix)] for r in page.search_for(term)]
            assert len(boxes) == 2, (term, boxes)
            fixtures.append([term, num, boxes, page.rect.width, page.rect.height])
        # Use a genuine prose quotation, not the reference, for the font QA case.
        prose = [[list(r)] for r in doc[11].search_for("Über die Ästhetik")]
        assert len(prose) == 2
        fixtures[-1].extend(["Über die Ästhetik", prose])
        assert any(doc.extract_font(f[0])[3] for f in doc[11].get_fonts())
        page = doc[5]
        phrases = {
            "phenomenology": ["phenome-", "nology"],
            "office file": ["oﬃce ﬁle"],
            "critical judgment": ["critical", "judgment"],
        }
        blocks = page.get_text("blocks")
        assert sum(b[4].strip() == "critical" and b[1] < 630 for b in blocks) == 2
        for term, pieces in phrases.items():
            fragments = [[list(r) for r in page.search_for(piece, flags=pymupdf.TEXTFLAGS_TEXT)
                          if 280 < r.y0 < 630] for piece in pieces]
            assert all(len(part) == 2 for part in fragments), fragments
            fixtures.append([term, 6, list(zip(*fragments)), 595, 842])

        rows = [doc[12].search_for(part) for part in ("知性与 Reason 的", "关系")]
        assert all(len(row) == 2 for row in rows)
        fixtures.append([mixed, 13, [[list(r) for r in pair] for pair in zip(*rows)], 595, 842])
        cross = [bridge, missing, [list(doc[i].search_for(term)[0])
                                  for i, term in [(12, "经验始于感性"), (13, "而概念来自知性")]]]

    # Supply deterministic free-text citations at the mock model boundary.
    complete = MockLLMProvider.complete_json

    async def with_quotes(self, *args, **kwargs):
        output, usage = await complete(self, *args, **kwargs)
        if type(output).__name__ == "ReduceGlobalOutput":
            output.citations.extend(CitationEntry(raw_ref=q, normalized_key="same edition", mentioned_pages=[6]) for q in phrases)
            output.citations.extend(CitationEntry(raw_ref=q, mentioned_pages=[13])
                                    for q in (mixed, bridge, missing))
        return output, usage

    original_stream = MockLLMProvider.stream_chat

    async def with_bad_quote(self, system_prompt, messages, *args, **kwargs):
        if "测试连续阅读" in messages[-1]["content"]:
            import asyncio
            for i in range(24):
                yield StreamChunk(delta=f"第 {i + 1} 段。请保留当前阅读位置，以便对照前文。\n\n")
                await asyncio.sleep(.08)
            yield StreamChunk(delta=" ".join(f"「{word}」[[p:1]]" for word in
                                             ("argument", "starts", "Compare", "example", "previous")))
            yield StreamChunk(done=True)
            return
        if "测试未核实引文" in messages[-1]["content"]:
            yield StreamChunk(delta=f"「{missing}」[[p:13]]", done=False)
            yield StreamChunk(delta="", done=True)
            return
        async for chunk in original_stream(self, system_prompt, messages, *args, **kwargs):
            yield chunk

    app = create_app()
    with patch.object(MockLLMProvider, "complete_json", with_quotes), TestClient(app) as client:
        result = client.post("/api/v1/books/import",
                             json={"abs_path": str(pdf), "profile": "monograph"})
        result.raise_for_status()
        endpoint = f"/api/v1/books/{result.json()['book_id']}/prelude"
        client.post(endpoint + "/generate", json={"profile": "monograph"}).raise_for_status()
        client.get(endpoint + "/stream").raise_for_status()
        prelude = client.get(endpoint).json()
        assert prelude["status"] == "ready"
        boxes = {c["raw_ref"]: c["page_bboxes"]["6"] for c in prelude["citations"]
                 if c["raw_ref"] in phrases}
        special = {c["raw_ref"]: c for c in prelude["citations"]}
        assert special[bridge]["page_segments"]["13"] == ["经验始于感性", "而概念来自知性"]
        assert special[mixed]["page_bboxes"]["13"]
        assert not special[missing]["page_segments"]
        assert set(boxes) == set(phrases)
        assert len({tuple(box) for box in boxes.values()}) == 3
        # Handcraft a pre-location pack. No model calls or previous cache.
        legacy_pdf = work / "legacy.pdf"
        with pymupdf.open(pdf) as old:
            old.set_metadata({"title": "Legacy archive"})
            old.save(legacy_pdf)
        imported = client.post("/api/v1/books/import", json={
            "abs_path": str(legacy_pdf), "title_override": "Legacy archive",
        })
        imported.raise_for_status()
        legacy_id = imported.json()["book_id"]
        store = PackStore(get_settings())
        root = store.pack_dir(legacy_id)
        manifest = store.get_manifest(legacy_id)
        manifest.prelude_state.status = "ready"
        store.save_manifest(manifest)
        store.save_prelude_markdown(legacy_id, f"历史导读正文「{bridge}」[页 13]",
                                    "历史语境备忘「critical judgment」[p.6]")
        atomic_write_json(root / "prelude/citations.json", [
            {"id": "old-bridge", "raw_ref": bridge, "mentioned_pages": [13, 14],
             "page_bboxes": {"13": [0.1, 0.1, 0.2, 0.2]}, "legacy_field": "keep"},
            {"id": "old-mixed", "raw_ref": mixed, "mentioned_pages": [13]},
        ])
        stamp = "2025-01-02T03:04:05Z"
        atomic_write_json(root / "workspace/threads.json", [{
            "thread_id": "original", "title": "历史对话", "created_at": stamp, "updated_at": stamp,
            "messages": [
                {"role": "user", "message_id": "u1", "content": "旧问题", "created_at": stamp},
                {"role": "assistant", "message_id": "a1", "created_at": stamp,
                 "content": f"历史回答「{bridge}」（[p:13]）、「{mixed}」[页 13]、「{missing}」[[p:13]]。",
                 "citations": [{"page_num": 13, "verified": True, "bbox": [0.1, 0.1, 0.2, 0.2]}],
                 "context_manifest": {"focus_page": 13, "has_selection": False,
                                      "estimated_input_tokens": 150, "budget_tokens": 2048},
                 "legacy_field": "preserve this"},
            ]}])
        atomic_write_json(root / "workspace/highlights.json", [{
            "highlight_id": "old-highlight", "page_num": 6, "text": "critical",
            "note": "历史批注", "created_at": stamp,
        }])
        protected = [legacy_pdf] + [root / name for name in (
            "manifest.json", "primary/pages.json", "prelude/citations.json",
            "prelude/reading_map.md", "prelude/context_memo.md",
            "workspace/threads.json", "workspace/highlights.json")]
        original = {path: (_sha256(path), path.stat().st_mtime_ns) for path in protected}

        damaged = {}
        batch_ids = {}
        for fault in ("missing", "corrupt", "stale", "legacy", "mismatch",
                      "Alpha", "Beta", "Gamma", "Untouched", "Detached", "Delta", "Epsilon"):

            path = work / f"fault-{fault}.pdf"
            batch = fault[0].isupper()
            title = f"Batch {fault}" if batch else f"Repair {fault}"
            with pymupdf.open(pdf) as copy:
                copy.set_metadata({"title": title})
                copy.save(path)
            imp = client.post("/api/v1/books/import", json={
                "abs_path": str(path), "title_override": title,
            })
            imp.raise_for_status()
            bid = imp.json()["book_id"]
            dest = store.pack_dir(bid)
            record = store.get_manifest(bid)
            record.prelude_state.status = "ready"
            store.save_manifest(record)
            for name in ("prelude/citations.json", "prelude/reading_map.md",
                         "prelude/context_memo.md", "workspace/threads.json", "workspace/highlights.json"):
                (dest / name).write_bytes((root / name).read_bytes())
            for item in (path, dest / "manifest.json", dest / "primary/toc.json",
                         dest / "primary/structure_map.json", *dest.glob("prelude/*"),
                         dest / "workspace/threads.json", dest / "workspace/highlights.json"):
                original[item] = (_sha256(item), item.stat().st_mtime_ns)
            text_path = dest / "primary/pages.json"
            if fault == "Detached":
                path.rename(path.with_suffix(".offline"))
                original.pop(path)
                original[text_path] = (_sha256(text_path), text_path.stat().st_mtime_ns)
                continue
            if fault == "Untouched":
                text_path.write_text("broken")
                original[text_path] = (_sha256(text_path), text_path.stat().st_mtime_ns)
                continue
            if batch:
                batch_ids[bid] = fault
                fault = "stale" if fault in ("Delta", "Epsilon") else "missing"
            if fault == "mismatch":
                # The path now points to a different valid PDF.
                with pymupdf.open(path) as other:
                    other.set_metadata({"title": "Repair replaced"})
                    changed = other.tobytes()
                path.write_bytes(changed)
                original[path] = (_sha256(path), path.stat().st_mtime_ns)
                original[text_path] = (_sha256(text_path), text_path.stat().st_mtime_ns)
                assert not client.get(f"/api/v1/books/{bid}/text-health").json()["can_repair"]
                continue
            damaged[bid] = text_path
            if fault == "missing":
                text_path.unlink()
            elif fault == "corrupt":
                text_path.write_text('{"pages": [', encoding="utf-8")
            else:
                stale = json.loads(text_path.read_text())
                if fault == "legacy":
                    for key in ("source_sha256", "extractor_version", "payload_sha256"):
                        stale.pop(key)
                else:
                    stale["extractor_version"] = 0
                atomic_write_json(text_path, stale)
            assert client.get(f"/api/v1/books/{bid}/text-health").json()["status"] == fault
    attempts = []
    repair = library_health.repair_pages

    def fail_once(store, book_id):
        name = batch_ids[book_id]
        attempts.append(name)
        if name == "Beta" and attempts.count(name) == 1:
            # Make the intermediate 1/3 state observable across a browser refresh.
            time.sleep(1.6)
        if name in ("Beta", "Gamma", "Epsilon") and attempts.count(name) == 1:
            raise OSError("simulated transient I/O failure")
        return repair(store, book_id)

    app.mount("/", StaticFiles(directory=dist, html=True))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}/"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(0.025)
            assert server.started
            with patch.object(MockLLMProvider, "stream_chat", with_bad_quote), \
                 patch.object(library_health, "repair_pages", fail_once):
                subprocess.run(["node", frontend / "tests/citations.cjs", url,
                                json.dumps(fixtures), json.dumps(cross)], check=True, timeout=150)
                subprocess.run(["node", frontend / "tests/reading.cjs", url, tone_pdf],
                               check=True, timeout=55)
                assert tone_before == _sha256(tone_pdf)
        finally:
            server.should_exit = True
            thread.join(timeout=5)
    assert attempts == ["Delta", "Epsilon", "Epsilon", "Alpha", "Beta", "Gamma", "Beta", "Gamma"], attempts
    print("Batch repairs and failure-only retries OK", attempts)
    for bid, text_path in damaged.items():
        restored = store.get_pages(bid)
        assert restored.page_count == 14
        assert "经验始于感性" in restored.pages[12].text
        # Check the rotated block against independent PDF coordinates.
        with pymupdf.open(pdf) as doc:
            page = doc[7]
            expected_box = page.search_for("Rotated reference at the end: SZ 90.")[0] * page.rotation_matrix
            block = next(b for b in restored.pages[7].blocks if "SZ 90" in b.text)
            scale = [page.rect.width, page.rect.height] * 2
            assert all(abs(v * s - r) < 1 for v, s, r in zip(block.bbox, scale, expected_box))
        for kind in ("prelude", "qa"):
            loc = store.pack_dir(bid) / f"workspace/{kind}_locations.json"
            assert json.loads(loc.read_text())["source"][0] == text_path.stat().st_ino
    assert before == _sha256(pdf)
    for path, state in original.items():
        assert (_sha256(path), path.stat().st_mtime_ns) == state, path
    for kind in ("prelude", "qa"):
        assert (root / "workspace" / f"{kind}_locations.json").is_file()
    print("Legacy and repair source hashes, mtimes and rotated coordinates OK", flush=True)
    # Exercise real process restarts against a separate temporary library.
    subprocess.run([sys.executable, Path(__file__).with_name("browser_restart.py"), dist],
                   check=True, timeout=150)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="scholium-browser-") as directory:
        run(Path(directory))
