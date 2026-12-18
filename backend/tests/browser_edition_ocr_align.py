"""Isolated Playwright E2E for scanned parallel PDF local OCR-then-align workflow and viewports."""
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


def _make_zh_pdf(path: Path) -> Path:
    with pymupdf.open() as doc:
        p1 = doc.new_page(width=460, height=640)
        p1.insert_text((52, 68), "第一章 先验演绎的出发点", fontname="china-s", fontsize=15)
        p1.insert_text(
            (52, 118),
            "康德在 B132 明确主张，我思必须能够伴随我的一切表象。",
            fontname="china-s",
            fontsize=11,
        )
        p1.insert_text(
            (52, 178),
            "先验统觉的综合统一性使概念与判断的客观有效性成为可能。",
            fontname="china-s",
            fontsize=11,
        )

        p2 = doc.new_page(width=460, height=640)
        p2.insert_text((52, 68), "第二章 类比与时间秩序", fontname="china-s", fontsize=15)
        p2.insert_text(
            (52, 118),
            "实体与因果类比在 A183 的客观时间经验中得到阐明。",
            fontname="china-s",
            fontsize=11,
        )
        doc.set_toc([[1, "第一章 先验演绎的出发点", 1], [1, "第二章 类比与时间秩序", 2]])
        doc.set_metadata({"title": "康德先验观念论扫描对照测试", "author": "Allison"})
        doc.save(path)
    return path


def _make_en_scan_pdf(path: Path) -> Path:
    """Render clean 200-DPI English pages as raster-only PDF pages (no text layer)."""
    pages_spec = [
        [
            (52, 90, 18, "Kant's Transcendental Idealism"),
            (52, 140, 12, "Editorial Preface and Overview."),
        ],
        [
            (390, 34, 9, "244"),
            (52, 76, 17, "Chapter 1 Point of Departure"),
            (52, 132, 11, "Kant argues in B132 that the I think must accompany all representations."),
            (52, 192, 11, "The synthetic unity of apperception renders objective validity possible."),
        ],
        [
            (390, 34, 9, "245"),
            (52, 76, 17, "Chapter 2 Analogies and Temporal Order"),
            (52, 132, 11, "Analogies of substance and causality are clarified in A183 experience."),
        ],
        [
            (390, 34, 9, "246"),
            (52, 76, 11, "Concluding analysis of epistemic conditions in Kantian philosophy."),
        ],
    ]
    src = pymupdf.open()
    out = pymupdf.open()
    for spec in pages_spec:
        sp = src.new_page(width=460, height=640)
        for x, y, fsize, txt in spec:
            sp.insert_text((x, y), txt, fontname="helv", fontsize=fsize)
        pix = sp.get_pixmap(dpi=200)
        op = out.new_page(width=460, height=640)
        op.insert_image(op.rect, pixmap=pix)
    src.close()
    out.set_metadata({"title": "Kant Transcendental Idealism (Scan)"})
    out.save(path)
    out.close()
    return path


def run(root: Path) -> None:
    work = root / "work"
    shots = Path(os.environ.get("OCR_ALIGN_SHOTS", root / "shots")).resolve()
    work.mkdir(parents=True, exist_ok=True)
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
    from app.ingest.book_import import import_pdf, local_digest
    from app.main import create_app
    from app.storage.pack_store import PackStore

    get_settings.cache_clear()
    zh_pdf = _make_zh_pdf(work / "康德先验观念论_中文测试版.pdf")
    en_scan_pdf = _make_en_scan_pdf(work / "Kant_Transcendental_Idealism_EN_Scan.pdf")
    store = PackStore(get_settings())
    import_pdf(store, zh_pdf, local_digest(zh_pdf), "monograph", "康德先验观念论扫描对照测试")

    frontend = ROOT / "frontend"
    dist = root / "dist"
    subprocess.run(
        [
            "node",
            "--input-type=module",
            "-e",
            "import { build } from 'vite'; await build({envDir:process.argv[1],build:{outDir:process.argv[2]}})",
            str(work),
            str(dist),
        ],
        cwd=frontend,
        check=True,
        timeout=90,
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
                [
                    "node",
                    str(frontend / "tests" / "editionOcrAlign.cjs"),
                    url,
                    str(en_scan_pdf),
                    str(shots),
                ],
                cwd=frontend,
                check=True,
                timeout=240,
            )
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            get_settings.cache_clear()

    print("Scanned edition OCR-then-align Playwright E2E regression OK")


if __name__ == "__main__":
    origin = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="scholium-ed-ocr-e2e-") as tmp:
        try:
            run(Path(tmp).resolve())
        finally:
            os.chdir(origin)
