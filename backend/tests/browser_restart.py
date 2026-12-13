"""End-to-end recovery test: independent uvicorn processes over one temporary library."""
from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[2]
FRONT = ROOT / "frontend"
sys.path.insert(0, str(ROOT / "backend"))


def serve(stage: str, fd: int, dist: Path):
    import uvicorn
    from fastapi.staticfiles import StaticFiles
    from app.main import create_app
    from app.routers import library_health

    from datetime import datetime
    from app.pipelines import page_repair

    # Advance only the scheduler clock in the isolated worker, with no host clock change.
    def test_clock():
        day = 18 if stage == "history" else 14
        hour = 11 if Path("tick").exists() else 8
        return datetime(2026, 12, day, hour, tzinfo=library_health.SHANGHAI)

    original_source = page_repair.check_source

    def offline_source(manifest, **kwargs):
        if stage in ("reopen", "history") and manifest.title == "Volume D" and Path("tick").exists():
            raise page_repair.MissingPDF("测试原件离线")
        return original_source(manifest, **kwargs)

    page_repair.check_source = offline_source
    library_health.schedule_time = test_clock
    library_health.POLL_SECONDS = 0.1
    app = create_app()
    app.mount("/", StaticFiles(directory=dist, html=True))
    repair = library_health.repair_pages

    def hold():
        # The parent kills this particular child, never the user's own server.
        Path("checkpoint").write_text(stage)
        time.sleep(40)
        raise AssertionError("test supervisor did not stop worker")

    def controlled_repair(store, book_id):
        name = store.get_manifest(book_id).title
        with Path("attempts").open("a") as log:
            print(name, file=log)
        if stage == "pause" and name == "Volume A":
            deadline = time.monotonic() + 15
            while not app.state.library_health.read(store).pause_requested:
                assert time.monotonic() < deadline
                time.sleep(.025)
        if stage == "before" and name == "Volume C":
            hold()
        result = repair(store, book_id)
        if stage == "after" and name == "Volume B":
            hold()
        return result

    library_health.repair_pages = controlled_repair
    if stage == "relink":
        apply = library_health.apply_link

        def gated_apply(store, bid, sha, link):
            deadline = time.monotonic() + 15
            while not app.state.library_health.read(store).pause_requested:
                assert time.monotonic() < deadline
                time.sleep(.025)
            apply(store, bid, sha, link)

        library_health.apply_link = gated_apply

    class Worker(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            Path(f"ready-{stage}").touch()

    with socket.socket(fileno=fd) as sock:
        Worker(uvicorn.Config(app, log_level="warning")).run(sockets=[sock])


def run(tmp: Path, dist: Path | None = None):
    work = tmp / "work"
    work.mkdir()
    os.chdir(work)
    for key in list(os.environ):
        if key.startswith("SCHOLIUM_"):
            del os.environ[key]
    for key in ("DATA_DIR", "CLI_SANDBOX_DIR", "LIBRARY_DATA_DIR", "TERM_BANK_DIR",
                "OBSIDIAN_VAULT_DIR", "FTS_DB_PATH"):
        os.environ["SCHOLIUM_" + key] = str(tmp / key)
    os.environ["SCHOLIUM_LLM_PROVIDER"] = "mock"
    from test_scholium_e2e import _create_scholarly_pdf, _sha256
    from app.config import get_settings
    from app.main import create_app
    from app.storage.pack_store import PackStore, atomic_write_json
    from fastapi.testclient import TestClient
    import pymupdf

    if dist is None:
        dist = tmp / "dist"
        subprocess.run([FRONT / "node_modules/.bin/vite", "build", "--outDir", dist],
                       cwd=FRONT, check=True)
    store = PackStore(get_settings())
    protected = {}
    books = {}
    with TestClient(create_app()) as client:
        base = _create_scholarly_pdf(work / "base.pdf")
        for letter in "ABCD":
            title = "Volume " + letter
            path = work / f"{letter}.pdf"
            with pymupdf.open(base) as doc:
                doc.set_metadata({"title": title})
                doc.save(path)
            result = client.post("/api/v1/books/import", json={"abs_path": str(path), "title_override": title})
            result.raise_for_status()
            bid = result.json()["book_id"]
            root = store.pack_dir(bid)
            books[letter] = root / "primary/pages.json"
            books[letter].write_text('{"broken":')
            store.save_prelude_markdown(bid, "保留导读「GW 9」[[p:7]]", "保留研究备忘")
            atomic_write_json(root / "prelude/citations.json", [{"raw_ref": "GW 9", "mentioned_pages": [7]}])
            stamp = "2025-01-02T03:04:05Z"
            atomic_write_json(root / "workspace/threads.json", [{
                "thread_id": "t1", "title": "原有问答", "created_at": stamp, "updated_at": stamp,
                "messages": [{"role": "assistant", "message_id": "a1", "created_at": stamp,
                              "content": "保留回答「GW 9」[[p:7]]", "citations": [{"page_num": 7}]}],
            }])
            atomic_write_json(root / "workspace/highlights.json", [{
                "highlight_id": "h1", "page_num": 7, "text": "GW 9", "note": "保留批注",
                "created_at": stamp,
            }])
            for item in [path, root / "manifest.json", *root.glob("prelude/*"),
                         root / "workspace/threads.json", root / "workspace/highlights.json",
                         root / "primary/toc.json", root / "primary/structure_map.json"]:
                protected[item] = _sha256(item), item.stat().st_mtime_ns

    completed = {}
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}/"
        for stage in ("pause", "after", "before", "finish", "reopen", "history", "relink", "linked"):
            if stage == "relink":
                folder = work / "候选文件"
                nested = folder / "归档"
                nested.mkdir(parents=True)
                destinations = {"A": folder / "甲改名.PDF", "B": nested / "乙原件.pdf", "C": work / "丙移位.pdf"}
                expected_manifests = {}
                for letter, target in destinations.items():
                    old = work / f"{letter}.pdf"
                    old.rename(target)
                    protected[target] = protected.pop(old)
                    manifest = books[letter].parent.parent / "manifest.json"
                    assert protected.pop(manifest) == (_sha256(manifest), manifest.stat().st_mtime_ns)
                    data = json.loads(manifest.read_bytes())
                    data["primary_doc"]["abs_path"] = str(target.resolve())
                    expected_manifests[manifest] = data
                for candidate, source in [(work / "B.pdf", base), (folder / "C.pdf", base),
                                          (folder / "副本.pdf", destinations["B"])]:
                    candidate.write_bytes(source.read_bytes())
                    protected[candidate] = _sha256(candidate), candidate.stat().st_mtime_ns
            child = subprocess.Popen([sys.executable, SCRIPT, "--serve", stage, str(sock.fileno()), dist],
                                     pass_fds=(sock.fileno(),))
            try:
                deadline = time.monotonic() + 15
                while not Path(f"ready-{stage}").exists():
                    assert child.poll() is None and time.monotonic() < deadline, stage
                    time.sleep(.025)
                subprocess.run(["node", FRONT / "tests/restart.cjs", url, stage],
                               check=True, timeout=30)
                if stage in ("before", "after"):
                    assert Path("checkpoint").read_text() == stage
                    child.kill()
                else:
                    child.terminate()
                child.wait(timeout=10)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()
            for letter, mtime in completed.items():
                assert books[letter].stat().st_mtime_ns == mtime
            for letter, path in books.items():
                if '"broken"' not in path.read_text():
                    completed[letter] = path.stat().st_mtime_ns

    for path, data in expected_manifests.items():
        actual = json.loads(path.read_bytes())
        assert actual == data, [(k, actual.get(k), v) for k,v in data.items() if actual.get(k) != v]
    assert set(completed) == set("ABCD")
    assert Path("attempts").read_text().splitlines() == ["Volume " + c for c in "ABCCD"]
    for path, state in protected.items():
        assert (_sha256(path), path.stat().st_mtime_ns) == state, path
    with Path("report.csv").open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert [r["书名"] for r in rows] == ["Volume " + c for c in "ABCD"]
    assert all(r["任务状态"] == "完成" for r in rows)
    for path in books.values():
        pack = path.parent.parent
        assert json.loads(path.read_text())["page_count"] == 12
        for kind in ("prelude", "qa"):
            assert (pack / f"workspace/{kind}_locations.json").exists()
    print("Recovery OK: 8 processes, 2 hard stops, ABCCD, protected sources and CSV verified")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--serve":
        serve(sys.argv[2], int(sys.argv[3]), Path(sys.argv[4]))
    else:
        with tempfile.TemporaryDirectory(prefix="scholium-restart-") as tmp:
            run(Path(tmp), Path(sys.argv[1]) if len(sys.argv) > 1 else None)
