"""Portable offline browser smoke test. --real runs installed OCR on synthetic pages only."""
import argparse
import hashlib
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time

from test_page_ocr import make_scan

ROOT = Path(__file__).resolve().parents[2]


def run(root: Path, real: bool):
    work = root / "work"
    work.mkdir()
    os.chdir(work)
    for name in list(os.environ):
        if real and name == "SCHOLIUM_TESSERACT_BIN":
            continue
        if name.startswith("SCHOLIUM_") or name.upper().endswith("_API_KEY"):
            del os.environ[name]
    for key in ("DATA_DIR", "CLI_SANDBOX_DIR", "LIBRARY_DATA_DIR", "TERM_BANK_DIR",
                "OBSIDIAN_VAULT_DIR", "FTS_DB_PATH"):
        os.environ["SCHOLIUM_" + key] = str(root / key)
    os.environ["SCHOLIUM_LLM_PROVIDER"] = "mock"
    sys.path.insert(0, str(ROOT / "backend"))
    import uvicorn
    from fastapi.staticfiles import StaticFiles
    from app.main import create_app
    from app.pipelines import page_ocr
    from app.config import get_settings

    pdf = make_scan(work / "扫描样本 original.pdf")
    before = hashlib.sha256(pdf.read_bytes()).hexdigest()
    frontend = ROOT / "frontend"
    dist = root / "dist"
    subprocess.run(["node", "node_modules/vite/bin/vite.js", "build", "--outDir", str(dist)],
                   cwd=frontend, check=True)
    app = create_app()
    app.mount("/", StaticFiles(directory=dist, html=True))
    if real:
        available = page_ocr.engines(get_settings().tesseract_bin)
        if not ("vision" in available or "eng" in available.get("tesseract", [])):
            raise RuntimeError("Requires macOS Vision or Tesseract with English data")
    else:
        available = {"tesseract": ["eng", "grc", "deu", "chi_sim+eng+deu"]}
        page_ocr.engines = lambda configured: available

        seen = set()
        def fake(pdf, page, *args):
            time.sleep(.15)
            words = ["Reading", "the", "original", "page"] if page == 1 else ["Next", "chapter"]
            if page in seen:
                words = ["Updated", "transcript"]
            seen.add(page)
            rows = []
            for n in range(2):
                x = 100
                for i, text in enumerate(words):
                    w = len(text) * 19
                    rows.append(f"5\t1\t1\t1\t{n+1}\t{i+1}\t{x}\t{120+120*n}\t{w}\t31\t91\t{text}")
                    x += w + 12
            if page == 1 and words[0] == "Reading":
                for i, text in enumerate(("知", "性", "与")):
                    rows.append(f"5\t1\t1\t1\t3\t{i+1}\t{100+32*i}\t355\t32\t31\t92\t{text}")
                rows.append("5\t1\t1\t1\t4\t1\t100\t396\t128\t31\t93\tReason")
            return page_ocr.parse_tsv("\r\n".join(rows), 1000, 1000)
        page_ocr.recognize = fake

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
                time.sleep(.025)
            assert server.started
            subprocess.run(["node", frontend / "tests/ocr.cjs", url, pdf, "real" if real else "mock"], check=True, timeout=190)
        finally:
            server.should_exit = True
            thread.join(timeout=5)
    assert hashlib.sha256(pdf.read_bytes()).hexdigest() == before
    files = list((root / "DATA_DIR").glob("*.bookpack/ocr/pages/*.json"))
    assert len(files) == 2
    for f in files:
        item = page_ocr.PageOcr.model_validate_json(f.read_bytes())
        print("Real" if real else "Mock", item.engine, item.language, item.page_num, len(item.lines), "lines")
    print("OCR archive and original SHA-256 OK")
    if real:
        from fastapi.testclient import TestClient
        # Verify installed engines also run inside the queue worker, not just
        # from a synchronous single-page route.
        with TestClient(create_app()) as client:
            for engine, language in (("vision","auto"), ("tesseract","eng")):
                if language not in available.get(engine, []):
                    continue
                mixed = make_scan(work / (engine + " 混合.pdf"), mixed=True)
                digest = hashlib.sha256(mixed.read_bytes()).digest()
                bid = client.post("/api/v1/books/import",json={"abs_path":str(mixed)}).json()["book_id"]
                base = "/api/v1/books/" + bid
                client.post(base+"/ocr-job", json={"action":"start","engine":engine,
                                                    "language":language}).raise_for_status()
                deadline = time.monotonic()+175
                while time.monotonic() < deadline:
                    job = client.get(base+"/ocr-job").json()
                    if job["state"] == "finished":
                        break
                    time.sleep(.15)
                assert job["state"] == "finished" and not job["failed"],job
                assert job["native"] == 1 and job["cursor"] == 2 and job["skipped"] == 0
                assert client.get(base+"/search",params={"q":"Next chapter"}).json()[0]["page_num"] == 2
                assert client.get(base+"/ocr/3").json() is None
                assert hashlib.sha256(mixed.read_bytes()).digest() == digest
                print("Real queued mixed book, native skip and search OK", engine)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--real", action="store_true")
    origin = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="scholium-ocr-") as tmp:
        try:
            run(Path(tmp), parser.parse_args().real)
        finally:
            os.chdir(origin)
