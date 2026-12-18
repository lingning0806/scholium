"""Isolated Playwright E2E for multi-edition attachment, alignment, expanded/flipped/re-anchor UX, and viewports."""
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
            (52, 114),
            "康德在 B132 明确主张，我思必须能够伴随我的一切表象。",
            fontname="china-s",
            fontsize=11,
        )
        p1.insert_text(
            (52, 580),
            "先验统觉的综合统一性在认识论上不依赖于经验性心理联想，",
            fontname="china-s",
            fontsize=11,
        )

        p2 = doc.new_page(width=460, height=640)
        p2.insert_text(
            (52, 72),
            "而毋宁说使一切概念与判断的客观有效性首次成为可能。",
            fontname="china-s",
            fontsize=11,
        )
        p2.insert_text(
            (52, 140),
            "纯粹知性范畴由此获得对可能经验对象的先验规定力。",
            fontname="china-s",
            fontsize=11,
        )

        p3 = doc.new_page(width=460, height=640)
        p3.insert_text((52, 68), "第二章 客观有效性的批判论证", fontname="china-s", fontsize=15)
        p3.insert_text(
            (52, 114),
            "这一论证在 A90 与 B122 之间展开详细的先验阐明。",
            fontname="china-s",
            fontsize=11,
        )
        p3.insert_text(
            (52, 160),
            "实体与因果类比在时间经验的客观秩序中得到确立 A183。",
            fontname="china-s",
            fontsize=11,
        )
        doc.set_toc([[1, "第一章 先验演绎的出发点", 1], [1, "第二章 客观有效性的批判论证", 3]])
        doc.set_metadata({"title": "康德先验演绎多语测试本", "author": "Allison"})
        doc.save(path)
    return path


def _make_en_pdf(path: Path) -> Path:
    with pymupdf.open() as doc:
        p0 = doc.new_page(width=460, height=640)
        p0.insert_text((52, 80), "Title Page", fontsize=14)

        p1 = doc.new_page(width=460, height=640)
        p1.insert_text((400, 32), "244", fontsize=9)
        p1.insert_text((52, 68), "Chapter 1 Point of Departure of the Deduction", fontsize=14)
        p1.insert_text(
            (52, 114),
            "Kant asserts in B132 that the I think must be able to accompany all my representations.",
            fontsize=11,
        )
        p1.insert_text(
            (52, 168),
            "The synthetic unity of transcendental apperception does not depend epistemically on empirical psychological association, but renders the objective validity of judgments possible.",
            fontsize=11,
        )
        p1.insert_text(
            (52, 232),
            "Pure categories of understanding thereby acquire a priori determinative force for possible objects of experience.",
            fontsize=11,
        )

        p2 = doc.new_page(width=460, height=640)
        p2.insert_text((400, 32), "245", fontsize=9)
        p2.insert_text((52, 68), "Chapter 2 Critical Argument for Objective Validity", fontsize=14)
        p2.insert_text(
            (52, 114),
            "This argument unfolds in detailed transcendental exposition between A90 and B122.",
            fontsize=11,
        )

        p3 = doc.new_page(width=460, height=640)
        p3.insert_text((400, 32), "246", fontsize=9)
        p3.insert_text(
            (52, 72),
            "Analogies of substance and causality establish objective temporal order A183.",
            fontsize=11,
        )

        p4 = doc.new_page(width=460, height=640)
        p4.insert_text((400, 32), "247", fontsize=9)
        p4.insert_text(
            (52, 72),
            "Concluding remarks on epistemic conditions and appearances in Kantian philosophy.",
            fontsize=11,
        )

        doc.set_toc(
            [
                [1, "Chapter 1 Point of Departure of the Deduction", 2],
                [1, "Chapter 2 Critical Argument for Objective Validity", 3],
            ]
        )
        doc.set_metadata({"title": "Kant's Transcendental Deduction (EN)", "author": "Allison"})
        doc.save(path)
    return path


def run(root: Path) -> None:
    work = root / "work"
    shots = Path(os.environ.get("STAGE3_SHOTS", root / "shots")).resolve()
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
    zh_pdf = _make_zh_pdf(work / "康德先验演绎_中文测试版.pdf")
    en_pdf = _make_en_pdf(work / "Kants_Transcendental_Deduction_EN.pdf")
    store = PackStore(get_settings())
    import_pdf(store, zh_pdf, local_digest(zh_pdf), "monograph", "康德先验演绎多语测试本")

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
                    str(frontend / "tests" / "editionsParallel.cjs"),
                    url,
                    str(en_pdf),
                    str(shots),
                ],
                cwd=frontend,
                check=True,
                timeout=210,
            )
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            get_settings.cache_clear()

    print("Multi-edition Playwright E2E regression OK")


if __name__ == "__main__":
    origin = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="scholium-editions-e2e-") as tmp:
        try:
            run(Path(tmp).resolve())
        finally:
            os.chdir(origin)
