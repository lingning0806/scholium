"""Isolated Playwright E2E for Reflow reading mode, Aa live reflow, selection tools, and PDF round-trip."""
from __future__ import annotations

import base64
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

        # Pages 2..14: normal text pages (Page 2 also carries a Chinese variant for term matching)
        for n in range(2, 15):
            pg = doc.new_page(width=420, height=595)
            pg.insert_text((54, 68), f"Section {n}: Continuing Inquiry", fontsize=14)
            pg.insert_text((54, 100), f"Page {n} provides semantic paragraphs for continuous reflow scrolling.", fontsize=11)
            if n == 2:
                pg.insert_text((54, 132), "它关乎从人的立场看物之认识的条件。", fontname="china-s", fontsize=11)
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
    from app.ingest.book_import import import_epub, import_pdf, local_digest
    from app.ingest.pdf_extractor import flatten_toc
    from app.main import create_app
    from app.schemas.bookpack import PageBlock
    from app.schemas.prelude import ChapterBrief, GlossaryEntry
    from app.storage.pack_store import PackStore
    from tests.test_epub_and_notes import build_sample_epub

    get_settings.cache_clear()
    pdf_path = _make_reflow_pdf(work / "重排测试书.pdf")
    store = PackStore(get_settings())
    book, _ = import_pdf(store, pdf_path, local_digest(pdf_path), "monograph", "重排测试书")
    # Exercise the legacy page-block path and inline note resolution on the synthetic book only.
    pages = store.get_pages(book.book_id)
    first = pages.pages[0]
    first.blocks.append(PageBlock(block_id="nref1", kind="paragraph", text="See also the bottom footnote〔1〕for details.", bbox=[0.1, 0.36, 0.86, 0.40]))
    first.blocks.append(PageBlock(block_id="fn1", kind="footnote", text="1. 这是第 1 页底部的测试脚注，验证原地浮层弹出与关闭。", bbox=[0.1, 0.86, 0.88, 0.91]))
    for i, (label, top) in enumerate([("原 244", .16), ("Axix", .25), ("原 114/115", .265)]):
        first.blocks.append(PageBlock(block_id=f"m{i}", text=label, bbox=[.945, top, .99, top + .009]))
    first.text = "\n\n".join(b.text for b in first.blocks if b.kind != "header_footer")
    store.save_pages(book.book_id, pages)
    nodes = flatten_toc(store.get_toc(book.book_id).nodes)
    first_node = nodes[0]
    store.save_chapter_briefs(
        book.book_id,
        [
            ChapterBrief(
                node_id=first_node.node_id,
                title=first_node.title,
                start_page=1,
                end_page=15,
                core_thesis=(
                    "康德在此处点出认知相继的根本问题：「Appearance is always successive」[[p:1]]。\n\n"
                    "这一区分决定了随后类比论证的全部走向。"
                ),
                argument_steps=["区分领会中的相继与对象中的并存。"],
                key_terms=["Transcendental Idealism"],
                key_pages=[1],
            )
        ],
    )
    store.save_glossary(
        book.book_id,
        [
            GlossaryEntry(
                id="term-ti",
                original_term="Transcendental Idealism",
                language="en",
                standard_zh="先验观念论",
                book_specific_sense="康德用以指感性条件与认识形式下的现象立场。",
                first_page=1,
                key_pages=[1],
            ),
            GlossaryEntry(
                id="term-epistemic",
                original_term="epistemic condition / condition of cognition",
                language="en",
                standard_zh="认识条件",
                book_specific_sense="使对象表象成为可能的先验条件；第3页仅作未命中回退校验。",
                first_page=2,
                key_pages=[2, 3],
            ),
        ],
    )

    # Also import a synthetic JPXDecode (JPEG 2000) scan PDF to verify PDF.js WASM/ICC assets.
    jpx_pdf = work / "JPX扫描测试书.pdf"
    jpx_stream = base64.b64decode(
        "AAAADGpQICANCocKAAAAFGZ0eXBqcDIgAAAAAGpwMiAAAAAtanAyaAAAABZpaGRyAAAAeAAAAHgAAQcHAAAAAAAPY29scgEAAAAAABEAAALKanAyY/9P/1EAKQAAAAAAeAAAAHgAAAAAAAAAAAAAAHgAAAB4AAAAAAAAAAAAAQcBAf9SAAwAAAABAAUEBAAB/1wAE0BASEhQSEhQSEhQSEhQSEhQ/2QAJQABQ3JlYXRlZCBieSBPcGVuSlBFRyB2ZXJzaW9uIDIuNS40/5AACgAAAAACSQAB/5PfgKAOk2ipRNAESCQ1LZ8yMs2nQXKwf9+YlPwEo/ASIKSL3yAmZuETfoY10PDqUHltGBUgrytwtztVGEoh/zQoyDTrIXbpuZ4iSAAxbZrXaxZFv30Hz8B6fgRQ+0VAGG5aTLpV+Gh1zoETBoOYvaszl/nnhJ241ms68XA3YVNFBEr0ProWflkZevZF3Ln0sHbdnkQREk3sPdUkBUeOHEyo9DGoOu6wd5IuavItfGOLox7gf8faZT8DWD6hcGk7PdURj53Q94WCc6CcLJmgix5Sqxf/SvzMYOnCxubuQhIaDLgxqR9JhEKcsRL2aUp/JM06yDtTJ0LMtSNZnsk4QC3koAsyRncdsE6SE5VsjqQ9qNtzkR714V50VAWTN8ZG1JXwjR8frZX1QEbQrFNp909whi+7k69gAxknBM/A9n4HkPtFgI7HU3Anzp1Z0b06r9eq+laHPEznMSk9EKRHbCP0NAh2ZhkBTs0V6SwKBmQjaePR8SyPcOgkeDXVwnW+ti+RAsSVt+4Lcxl/i1SF3qQAl9vbwqFGuJwAAMEKglGf095AyDpujtIYxquQGgAAAAYk4A5Mh6XDo9qOaL+O8Xti/qWVm+KE51l6mrqpGJvk/winz8CqPtK4PqCw3OHiEGnf1/VtAClHaqWdLEHrzRew0JD15uuaoNYLCQl5hHAMJCXQLoEf3TL6W3Mbqzmk2HiiLXpFaSSIvWMHRmSFAABhIS+B9QDCQl61vgMJAZYvndz5PE7MRCMxDsEM/9k="
    )
    with pymupdf.open() as jdoc:
        jpg = jdoc.new_page(width=420, height=595)
        jpg.insert_image(jpg.rect, stream=jpx_stream)
        jdoc.save(jpx_pdf)
    import_pdf(store, jpx_pdf, local_digest(jpx_pdf), "monograph", "JPX扫描测试书")

    epub_path = build_sample_epub(work / "先验观念论短论.epub")
    import_epub(store, epub_path, local_digest(epub_path), "article", None)

    frontend = ROOT / "frontend"
    dist = root / "dist"
    subprocess.run(
        ["node", "--input-type=module", "-e",
         "import { build } from 'vite'; await build({envDir:process.argv[1],build:{outDir:process.argv[2]}})",
         str(work), str(dist)],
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
                cwd=frontend,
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
