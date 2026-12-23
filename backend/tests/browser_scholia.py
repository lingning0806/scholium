"""Isolated local server harness + CDP runner for ParagraphScholia, IME guards, and QA auto-flush.

Never touches ~/.local/share/scholium/bookpacks/.
Runs against a fresh temporary SCHOLIUM_DATA_DIR with SCHOLIUM_LLM_PROVIDER=mock.

Usage:
    backend/.venv/bin/python backend/tests/browser_scholia.py
"""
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


def _make_sample_pdf(path: Path) -> Path:
    with pymupdf.open() as doc:
        p1 = doc.new_page(width=420, height=595)
        p1.insert_text((54, 68), "A. Transcendental Idealism", fontsize=15)
        p1.insert_text(
            (54, 102),
            "Understanding judges exclusively by means of concepts applied to appearances.",
            fontsize=11,
        )
        p1.insert_text(
            (54, 122),
            "Without sensibility no object would be given to us in pure intuition.",
            fontsize=11,
        )
        p1.insert_text(
            (54, 160),
            "Kant states the second thesis directly on the unity of apperception:",
            fontsize=11,
        )
        p1.insert_text(
            (80, 186),
            "Thoughts without content are empty, intuitions without concepts are blind.",
            fontsize=10.5,
        )
        p1.insert_text(
            (54, 224),
            "This third paragraph provides sufficient vertical height for scroll anchoring tests.",
            fontsize=11,
        )
        p1.insert_text(
            (54, 244),
            "The synthetic unity of apperception grounds every objective judgment of experience.",
            fontsize=11,
        )
        p1.insert_text(
            (54, 276),
            "Footnote reference marker appears here for scholarly layout completeness.",
            fontsize=11,
        )
        p1.insert_text(
            (54, 520),
            "1. See Kant, Kritik der reinen Vernunft, A51/B75, regarding the mutual dependence of sensibility and understanding.",
            fontsize=8.5,
        )

        p2 = doc.new_page(width=420, height=595)
        p2.insert_text((54, 68), "B. Space and Time", fontsize=15)
        p2.insert_text(
            (54, 102),
            "Space is a necessary a priori representation underlying all outer intuitions.",
            fontsize=11,
        )
        doc.set_toc([[1, "A. Transcendental Idealism", 1], [1, "B. Space and Time", 2]])
        doc.save(path)
    return path


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def main() -> int:
    shots_dir = Path(os.environ.get("SCHOLIA_SHOTS", "/tmp/scholium-scholia-shots")).resolve()
    shots_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scholium-scholia-") as tmp:
        root = Path(tmp)
        work = root / "work"
        work.mkdir()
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
        from app.ingest.book_import import import_pdf, local_digest
        from app.main import create_app
        from app.storage.pack_store import PackStore

        get_settings.cache_clear()
        pdf_path = _make_sample_pdf(work / "scholia_sample.pdf")
        store = PackStore(get_settings())
        book, _ = import_pdf(store, pdf_path, local_digest(pdf_path), "monograph", "夹批测试样书")

        dist_dir = ROOT / "frontend" / "dist"
        if not dist_dir.exists():
            print("ERROR: frontend/dist not found. Run npm run build first.", file=sys.stderr)
            return 2

        app = create_app()
        app.mount("/", StaticFiles(directory=dist_dir, html=True), name="frontend")
        port = _free_port()
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        if not server.started:
            print("ERROR: local server failed to start", file=sys.stderr)
            return 2

        try:
            cmd = [
                "node",
                str(ROOT / "frontend" / "tests" / "scholiaAndIme.cjs"),
                "--url",
                f"http://127.0.0.1:{port}/",
                "--book",
                book.title,
                "--book-id",
                book.book_id,
                "--shots-dir",
                str(shots_dir),
            ]
            res = subprocess.run(cmd, cwd=ROOT, check=False)
            return res.returncode
        finally:
            server.should_exit = True
            thread.join(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
