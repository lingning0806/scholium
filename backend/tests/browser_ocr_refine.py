"""Isolated Playwright E2E regression for Stage-2 OCR crop refinement."""
from __future__ import annotations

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


def _make_refine_scan(path: Path) -> Path:
    with pymupdf.open() as doc:
        with pymupdf.open() as src:
            sp = src.new_page(width=595, height=842)
            sp.insert_text((64, 140), "Die Erkenntniss ist hier.", fontsize=24)
            sp.insert_text((64, 200), "wohl klar und deutlich.", fontsize=22)
            img = sp.get_pixmap(matrix=pymupdf.Matrix(2, 2)).tobytes("png")
        pg = doc.new_page(width=595, height=842)
        pg.insert_image(pg.rect, stream=img)
        doc.save(path)
    return path


def run(root: Path):
    work = root / "work"
    work.mkdir()
    os.chdir(work)
    for name in list(os.environ):
        if name.startswith("SCHOLIUM_") or name.upper().endswith("_API_KEY"):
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
    os.environ["SCHOLIUM_OCR_REFINER_MOCK"] = "1"
    sys.path.insert(0, str(ROOT / "backend"))

    import uvicorn
    from fastapi.staticfiles import StaticFiles
    from app.config import get_settings
    from app.main import create_app
    from app.pipelines import page_ocr

    get_settings.cache_clear()
    pdf = _make_refine_scan(work / "精读样本.pdf")
    before_sha = hashlib.sha256(pdf.read_bytes()).hexdigest()

    frontend = ROOT / "frontend"
    dist = root / "dist"
    subprocess.run(
        ["node", "node_modules/vite/bin/vite.js", "build", "--outDir", str(dist)],
        cwd=frontend,
        check=True,
    )

    page_ocr.engines = lambda _: {"tesseract": ["deu", "eng"]}
    page_ocr.recognize = lambda *_a: [
        page_ocr.OcrLine(text="Die Erkenntiliss iſt hier.", confidence=0.84, bbox=(0.10, 0.12, 0.65, 0.18)),
        page_ocr.OcrLine(text="woll klar und deutlich.", confidence=0.88, bbox=(0.10, 0.20, 0.62, 0.26)),
    ]

    app = create_app()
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
            subprocess.run(
                ["node", str(frontend / "tests" / "ocrRefine.cjs"), url, str(pdf)],
                check=True,
                timeout=120,
            )
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            get_settings.cache_clear()

    assert hashlib.sha256(pdf.read_bytes()).hexdigest() == before_sha
    ocr_file, = list((root / "DATA_DIR").glob("*.bookpack/ocr/pages/1.json"))
    rec = page_ocr.PageOcr.model_validate_json(ocr_file.read_bytes())
    assert rec.corrected is True
    assert rec.lines[0].text == "Die Erkenntniss ist hier."
    assert rec.lines[0].bbox == (0.10, 0.12, 0.65, 0.18)
    assert rec.lines[1].text == "wohl klar und deutlich."
    print("Stage-2 OCR refine browser regression + SHA-256 + bbox preservation OK")


if __name__ == "__main__":
    origin = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="scholium-ocr-refine-") as tmp:
        try:
            run(Path(tmp))
        finally:
            os.chdir(origin)
