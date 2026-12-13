"""First visit through a cold restart. Requires Tesseract eng, Node and Chromium."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

from browser_book_ocr import ROOT, protect, wait


def sample(path):
    import pymupdf as pdf
    with pdf.open() as book:
        for n in range(1, 65):
            with pdf.open() as source:
                page = source.new_page(width=480, height=680)
                page.insert_text((42, 82), "Reason and experience", fontname="tiro", fontsize=26)
                page.insert_text((42, 124), "What makes a prediction reliable?", fontsize=18)
                page.insert_text((42, 171), "Repeated cases can guide our expectations.\n"
                                 "Yet the next case may still surprise us.\n"
                                 "How far can we trust an example?", fontsize=16, lineheight=1.6)
                page.insert_text((42, 595), f"Reading exercise   {n}", fontsize=15)
                book.new_page(width=480, height=680).insert_image(
                    page.rect, stream=page.get_pixmap(matrix=pdf.Matrix(2, 2)).tobytes("png"))
        book.set_toc([[1, f"Chapter {i+1}", 1 + 16*i] for i in range(4)])
        book.save(path)


def serve():
    import uvicorn
    from fastapi.staticfiles import StaticFiles
    from app.main import create_app
    from app.llm.mock_provider import MockLLMProvider
    original = MockLLMProvider.complete_json

    async def guide(self, system, user, schema):
        result, usage = await original(self, system, user, schema)
        if hasattr(result, "reading_map_md"):
            result.reading_map_md = ("# 离线导读\n\n从「Reason and experience」[[p:17]] 读起。"
                                     "重复出现的例子足以保证下一次也一样吗？")
        return result, usage

    MockLLMProvider.complete_json = guide
    app = create_app()
    app.mount("/", StaticFiles(directory="dist", html=True))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        Path("endpoint").write_text(f"http://127.0.0.1:{sock.getsockname()[1]}/")
        uvicorn.Server(uvicorn.Config(app, log_level="warning")).run(sockets=[sock])


def run(root):
    os.chdir(root)
    for name in list(os.environ):
        if name != "SCHOLIUM_TESSERACT_BIN" and (name.startswith("SCHOLIUM_") or name.upper().endswith("_API_KEY")):
            del os.environ[name]
    for key in ("DATA_DIR", "LIBRARY_DATA_DIR", "CLI_SANDBOX_DIR", "TERM_BANK_DIR", "OBSIDIAN_VAULT_DIR", "FTS_DB_PATH"):
        os.environ["SCHOLIUM_" + key] = str(root / key)
    os.environ.update(SCHOLIUM_LLM_PROVIDER="mock", SCHOLIUM_PRELUDE_PROVIDER="mock",
                      SCHOLIUM_PRELUDE_MODEL="mock-scholar")
    pdf = root / "经验与推断 扫描本.pdf"
    sample(pdf)
    before = protect([pdf])
    frontend = ROOT / "frontend"
    subprocess.run(["node", "node_modules/vite/bin/vite.js", "build", "--outDir", str(root/"dist")],
                   check=True, cwd=frontend)
    for phase in ("first", "return"):
        endpoint = root / "endpoint"
        endpoint.unlink(missing_ok=True)
        child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "serve"])
        try:
            wait(endpoint, child)
            subprocess.run(["node", frontend/"tests/journey.cjs", endpoint.read_text(), pdf, phase],
                           timeout=250, check=True)
        finally:
            child.terminate()
            child.wait(timeout=10)
        assert protect([pdf]) == before
        pack, = (root / "DATA_DIR").glob("*.bookpack")
        assert len(list((pack / "ocr/pages").glob("*.json"))) == 64
        files = [pack / name for name in ("workspace/threads.json", "workspace/highlights.json",
                                          "primary/pages.json", "prelude/reading_map.md")]
        copy, = (root / "DATA_DIR" / "pdfs").glob("*/source.pdf")
        assert protect([copy])[0][0] == before[0][0]
        files.append(copy)
        if phase == "first":
            saved = protect(files)
        else:
            assert saved == protect(files)
    print("Original, guide, chat, notes, highlights and extraction unchanged after restart")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        serve()
    else:
        origin = Path.cwd()
        with tempfile.TemporaryDirectory(prefix="sch-journey-") as directory:
            try:
                run(Path(directory).resolve())
            finally:
                os.chdir(origin)
