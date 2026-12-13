"""Isolated Playwright E2E for Reflow reading mode, Aa live reflow, selection tools, and PDF round-trip."""
from __future__ import annotations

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


def _make_reflow_pdf(path: Path) -> Path:
    with pymupdf.open() as doc:
        toc = []
        # Page 1: running header, heading, wrapped paragraph, indented quote, footer page number
        p1 = doc.new_page(width=420, height=595)
        p1.insert_text((50, 28), "Running Header", fontsize=8.5)
        p1.insert_text((54, 68), "A. Transcendental Idealism", fontsize=15)
        p1.insert_text((54, 98), "This first line flows naturally into the second line without", fontsize=11)
        p1.insert_text((54, 114), "breaking the sentence so reflow merges it into one clean prose block.", fontsize=11)
        p1.insert_text((54, 134), "Kant states the thesis directly:", fontsize=11)
        p1.insert_text((82, 154), "Appearance is always successive in our apprehension of parts.", fontsize=10.5)
        p1.insert_text((82, 169), "Whether parts succeed one another in the object is another point.", fontsize=10.5)
        p1.insert_text((205, 566), "279", fontsize=9)
        toc.append([1, "A. Transcendental Idealism", 1])

        # Pages 2..14: normal text pages
        for n in range(2, 15):
            pg = doc.new_page(width=420, height=595)
            pg.insert_text((54, 68), f"Section {n}: Continuing Inquiry", fontsize=14)
            pg.insert_text((54, 100), f"Page {n} provides semantic paragraphs for continuous reflow scrolling.", fontsize=11)
            toc.append([1, f"Section {n}", n])

        # Page 15: blank / textless scan-like page to verify graceful switch-to-PDF card
        doc.new_page(width=420, height=595)
        toc.append([1, "Section 15", 15])
        doc.set_toc(toc)
        doc.save(path)
    return path


def run(root: Path) -> None:
    work = root / "work"
    shots = Path(os.environ.get("REFLOW_SHOTS", root / "shots")).resolve()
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
    from app.main import create_app

    get_settings.cache_clear()
    pdf_path = _make_reflow_pdf(work / "重排测试书.pdf")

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
                ["node", str(frontend / "tests" / "reflowReader.cjs"), url, str(pdf_path), str(shots)],
                check=True,
                timeout=120,
            )
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            get_settings.cache_clear()

    print("Reflow browser regression OK")


if __name__ == "__main__":
    origin = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="scholium-reflow-") as tmp:
        try:
            run(Path(tmp).resolve())
        finally:
            os.chdir(origin)
