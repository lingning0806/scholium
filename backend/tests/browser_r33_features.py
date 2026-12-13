"""Isolated Playwright E2E regression for R3.3 prelude pause/chapter-select and library pack backup/restore."""
from __future__ import annotations

import asyncio
import hashlib
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[2]


def _make_monograph_pdf(path: Path, title_prefix: str, chapters: int) -> Path:
    with pymupdf.open() as doc:
        toc = []
        for i in range(1, chapters + 1):
            pg = doc.new_page(width=595, height=842)
            pg.insert_text(
                (64, 140),
                f"{title_prefix} Chapter {i}: synthetic philosophical argument and evidence.",
                fontsize=14,
            )
            toc.append([1, f"{title_prefix} 章 {i}", i])
        doc.set_toc(toc)
        doc.save(path)
    return path


def run(root: Path) -> None:
    work = root / "work"
    shots = Path(os.environ.get("R33_SHOTS", root / "shots")).resolve()
    work.mkdir()
    shots.mkdir(parents=True, exist_ok=True)
    os.chdir(work)
    for name in list(os.environ):
        if name.startswith("SCHOLIUM_") or name.upper().endswith(("_API_KEY", "_TOKEN")):
            del os.environ[name]
    for key in (
        "DATA_DIR",
        "CLI_SANDBOX_DIR",
        "LIBRARY_DATA_DIR",
        "TERM_BANK_DIR",
        "OBSIDIAN_VAULT_DIR",
        "FTS_DB_PATH",
    ):
        os.environ["SCHOLIUM_" + key] = str(root / key)
    os.environ["SCHOLIUM_LLM_PROVIDER"] = "mock"
    sys.path.insert(0, str(ROOT / "backend"))

    import uvicorn
    from fastapi.staticfiles import StaticFiles
    from app.config import get_settings
    from app.llm.mock_provider import MockLLMProvider
    from app.main import create_app

    get_settings.cache_clear()
    pdf_a = _make_monograph_pdf(work / "导读第一本.pdf", "AlphaCritique", 14)
    pdf_b = _make_monograph_pdf(work / "书库第二本.pdf", "BetaLogic", 4)
    before_a = hashlib.sha256(pdf_a.read_bytes()).hexdigest()
    before_b = hashlib.sha256(pdf_b.read_bytes()).hexdigest()

    original_complete_json = MockLLMProvider.complete_json

    async def paced_complete_json(self, system, user, schema):
        if schema.__name__ == "ChapterBatchBriefOutput":
            await asyncio.sleep(0.55)
        return await original_complete_json(self, system, user, schema)

    MockLLMProvider.complete_json = paced_complete_json  # type: ignore[method-assign]

    frontend = ROOT / "frontend"
    dist = root / "dist"
    subprocess.run(
        ["node", "node_modules/vite/bin/vite.js", "build", "--outDir", str(dist)],
        cwd=frontend,
        check=True,
    )

    app = create_app()
    app.mount("/", StaticFiles(directory=dist, html=True))

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}/"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(250):
                if server.started:
                    break
                time.sleep(0.025)
            assert server.started
            subprocess.run(
                ["node", str(frontend / "tests" / "r33Features.cjs"), url, str(pdf_a), str(pdf_b), str(shots)],
                check=True,
                timeout=150,
            )
        finally:
            MockLLMProvider.complete_json = original_complete_json  # type: ignore[method-assign]
            server.should_exit = True
            thread.join(timeout=5)
            get_settings.cache_clear()

    assert hashlib.sha256(pdf_a.read_bytes()).hexdigest() == before_a
    assert hashlib.sha256(pdf_b.read_bytes()).hexdigest() == before_b
    print("R3.3 browser regression (batch backup/restore + pause/resume + partial chapters + multi-viewport) OK")


if __name__ == "__main__":
    origin = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="scholium-r33-") as tmp:
        try:
            run(Path(tmp).resolve())
        finally:
            os.chdir(origin)
