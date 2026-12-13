"""Windows-style shortcuts, picker and real on-disk drag payloads via local Chromium."""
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


def run(root: Path):
    work = root / "work"
    work.mkdir()
    os.chdir(work)
    for key in list(os.environ):
        if key.startswith("SCHOLIUM_") or key.upper().endswith(("_API_KEY", "_TOKEN")):
            del os.environ[key]
    for key in ("DATA_DIR", "CLI_SANDBOX_DIR", "LIBRARY_DATA_DIR", "TERM_BANK_DIR",
                "OBSIDIAN_VAULT_DIR", "FTS_DB_PATH"):
        os.environ["SCHOLIUM_" + key] = str(root / key)
    os.environ.update(SCHOLIUM_LLM_PROVIDER="mock", SCHOLIUM_PRELUDE_PROVIDER="mock",
                      SCHOLIUM_PRELUDE_MODEL="mock-scholar")
    sys.path.insert(0, str(ROOT / "backend"))
    import pymupdf
    import uvicorn
    from app.main import create_app

    terms = root / "TERM_BANK_DIR"
    terms.mkdir(exist_ok=True)
    (terms / "英语术语与人名长期翻译记忆.md").write_text("| reason | 理由 | 本地测试词义 |", encoding="utf8")
    native = work / "书目 A & B 100% + #3.PDF"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((70,170),"What makes a reason reliable?", fontsize=20)
        doc[0].insert_text((70,695),"1. Compare the second clock.",fontsize=9)
        doc.new_page().insert_text((70,180),"Endnote: the second clock lost fifteen seconds.",fontsize=14)
        doc[0].insert_link({"kind":pymupdf.LINK_GOTO,"from":pymupdf.Rect(70,150,250,178),
                            "page":1,"to":pymupdf.Point(70,180)})
        doc.set_page_labels([{"startpage":0,"prefix":"A","style":"D","firstpagenum":51}])
        doc.save(native)
    scan = make_scan(work / "扫描 阅读.PDF")
    bad = work / "损坏.pdf"
    bad.write_bytes(b"not a PDF")
    wrong = work / "请勿导入.txt"
    wrong.write_text("test", encoding="utf8")
    files = [native, scan, bad, wrong]

    folder = work / "试读 & 合集"
    sub = folder / "第二册"
    sub.mkdir(parents=True)
    (folder / "01.pdf").write_bytes(scan.read_bytes())
    (folder / "02.pdf").write_bytes(bad.read_bytes())
    (folder / "03.txt").write_bytes(wrong.read_bytes())
    (folder / "04.pdf").write_bytes(native.read_bytes())
    for i, target in enumerate((folder / "05.PDF", sub / "05.PDF")):
        with pymupdf.open() as doc:
            doc.new_page().insert_text((70,170), f"Selected text {i}", fontsize=20)
            doc.save(target)
    files = [*files, *sorted(f for f in folder.rglob("*") if f.is_file())]

    def guard():
        return [(hashlib.sha256(f.read_bytes()).hexdigest(), f.stat().st_mtime_ns) for f in files]

    before = guard()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(create_app(), log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets":[sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(300):
                if server.started:
                    break
                time.sleep(.025)
            assert server.started
            subprocess.run(["node", ROOT/"frontend/tests/import.cjs", url, root/"dist", *files[:4], folder],
                           check=True, timeout=140, cwd=ROOT/"frontend")
        finally:
            server.should_exit = True
            thread.join(timeout=10)
    assert guard() == before
    library = root / "DATA_DIR"
    assert len(list(library.glob("*.bookpack"))) == 5
    for digest, _ in before[:2]:
        assert hashlib.sha256((library/"pdfs"/digest/"source.pdf").read_bytes()).hexdigest() == digest
    assert not list(library.glob(".upload-*")) and not list(library.glob(".pack-*"))
    print("Original SHA-256 and mtimes, isolated copies, five packs, temporary cleanup OK")


if __name__ == "__main__":
    origin = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="sch-import-") as directory:
        try:
            run(Path(directory).resolve())
        finally:
            os.chdir(origin)
