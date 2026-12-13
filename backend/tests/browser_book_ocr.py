"""Isolated real Chromium + three local server processes. No system OCR or model required."""
import hashlib
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

HEADINGS = ("Reading the original page", "Next chapter", "Confirmed glyph", "Different sample")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))


def server(phase):
    import pymupdf
    import uvicorn
    from fastapi.staticfiles import StaticFiles
    from app.main import create_app
    from app.pipelines import page_ocr
    from app.llm.mock_provider import MockLLMProvider

    def recognize(pdf, n, engine, language, configured):
        with Path("calls").open("a", encoding="utf-8") as file:
            file.write(f"{n}:{engine}\n")
        if n == 1:
            time.sleep(.7)
        if n == 2 and phase == "resume":
            Path("inflight").touch()
            time.sleep(90)
        if n == 4 and engine == "tesseract":
            raise page_ocr.OcrError("模拟失败")
        assert n != 5
        heading = HEADINGS[n-1]
        text = "Doubtful glyph" if n == 3 else heading
        right = 64 + pymupdf.get_text_length(heading, fontname="tiro", fontsize=28)
        return [page_ocr.OcrLine(text=text, bbox=(64/595,102/842,right/595,129/842),
                                 confidence=.45 if n == 3 else .96)]

    page_ocr.recognize = recognize
    page_ocr.engines = lambda _: {"tesseract":["eng"],"vision":["auto"]}
    original = MockLLMProvider.complete_json

    async def guide(self,system,user,schema):
        result, usage = await original(self,system,user,schema)
        if "扫描材料规则" in system and hasattr(result, "reading_map_md"):
            assert "Confirmed glyph" in user and "Doubtful glyph" not in user
            result.reading_map_md = "[原书页码实证]「Confirmed glyph」[[p:3]] 及「Next chapter」[[p:2]]"
        return result,usage

    MockLLMProvider.complete_json = guide
    app = create_app()
    app.mount("/", StaticFiles(directory="dist",html=True))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        sock.listen()
        Path(phase).write_text(f"http://127.0.0.1:{sock.getsockname()[1]}/")
        uvicorn.Server(uvicorn.Config(app,log_level="warning")).run(sockets=[sock])


def wait(path, child):
    for _ in range(400):
        if path.is_file() and (path.name == "inflight" or path.stat().st_size > 0):
            return
        assert child.poll() is None
        time.sleep(.05)
    raise TimeoutError(path)


def protect(paths):
    return [(hashlib.sha256(p.read_bytes()).digest(),p.stat().st_mtime_ns) for p in paths]


def run(root):
    from test_page_ocr import make_scan
    os.chdir(root)
    for name in list(os.environ):
        if name.startswith("SCHOLIUM_") or name.upper().endswith("_API_KEY"):
            del os.environ[name]
    for key in ("DATA_DIR","LIBRARY_DATA_DIR","CLI_SANDBOX_DIR","TERM_BANK_DIR","OBSIDIAN_VAULT_DIR","FTS_DB_PATH"):
        os.environ["SCHOLIUM_"+key] = str(root / key)
    os.environ["SCHOLIUM_LLM_PROVIDER"] = "mock"
    os.environ["SCHOLIUM_PRELUDE_PROVIDER"] = "mock"
    os.environ["SCHOLIUM_PRELUDE_MODEL"] = "mock-scholar"
    from fastapi.testclient import TestClient
    from app.main import create_app
    pdf = root/"整本 验收.pdf"
    make_scan(pdf, mixed=True, headings=HEADINGS)
    with TestClient(create_app()) as api:
        bid = api.post("/api/v1/books/import",json={"abs_path":str(pdf)}).json()["book_id"]
        base = "/api/v1/books/"+bid
        api.post(base+"/highlights",json={"page_num":1,"note":"保留","text":""}).raise_for_status()
        api.post(base+"/qa/stream",json={"question":"native","page_num":5}).raise_for_status()
        api.post(base+"/prelude/generate",json={"profile":"article"}).raise_for_status()
        api.get(base+"/prelude/stream").raise_for_status()
    pack = root/"DATA_DIR"/(bid+".bookpack")
    keep = [pdf,pack/"primary/pages.json",pack/"workspace/highlights.json"]
    histories = [pack/"prelude/reading_map.md",pack/"workspace/threads.json"]
    before, old = protect(keep), protect(histories)
    frontend = ROOT/"frontend"
    subprocess.run(["node","node_modules/vite/bin/vite.js","build","--outDir",str(root/"dist")],
                   check=True,cwd=frontend)
    for phase in ("pause","resume","finish"):
        child = subprocess.Popen([sys.executable, str(Path(__file__).resolve()),phase])
        try:
            wait(Path(phase),child)
            subprocess.run(["node",frontend/"tests/bookOcr.cjs",Path(phase).read_text(),phase],
                           timeout=110,check=True)
            if phase == "resume":
                wait(Path("inflight"), child)
            if phase != "finish":
                assert protect(histories) == old
        finally:
            child.kill()
            child.wait(timeout=10)
        assert protect(keep) == before
    calls = Path("calls").read_text().splitlines()
    assert calls == ["1:tesseract","2:tesseract","2:tesseract","3:tesseract","4:tesseract","4:vision","3:vision"],calls
    assert "native" in histories[1].read_text(encoding="utf-8")
    print("Book OCR recovery OK",calls,"protected PDFs, extraction, notes, previous guide and chat OK")


if __name__ == "__main__":
    if len(sys.argv)>1:
        server(sys.argv[1])
    else:
        origin = Path.cwd()
        with tempfile.TemporaryDirectory(prefix="sch-book-ocr-") as directory:
            try:
                run(Path(directory))
            finally:
                os.chdir(origin)
