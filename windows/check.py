"""Offline test of the packaged application. Run after extracting to a scratch directory."""
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import platform
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent


def check(work, results):
    # Hold the requested port open to check colliding programs are left alone.
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        requested = busy.getsockname()[1]
        cmd = [sys.executable, "-I", "-B", "-X", "utf8", str(ROOT / "launch.py"),
               "--check", str(work), "--no-browser", "--port", str(requested)]
        marker = work / "DATA_DIR" / ".reader-port"
        started = time.monotonic()
        results["step"] = "launch"
        proc = subprocess.Popen(cmd, cwd=work)
        try:
            for _ in range(1200):
                if proc.poll() is not None:
                    raise RuntimeError("startup")
                if marker.exists() and marker.stat().st_size:
                    break
                time.sleep(.1)
            port = int(marker.read_text("ascii"))
            assert port != requested
            results["startup_seconds"] = round(time.monotonic() - started, 2)

            def call(path, method="GET", body=None, headers=None, status=200):
                client = HTTPConnection("127.0.0.1", port, timeout=45)
                try:
                    client.request(method, path, body=body, headers=headers or {})
                    response = client.getresponse()
                    data = response.read()
                    if response.status != status:
                        results["http_status"] = response.status
                        raise ValueError("http")
                    return data
                finally:
                    client.close()

            results["step"] = "local-only"
            assert b'scholium-trial' in call("/")
            health = json.loads(call("/api/v1/system/health"))
            assert Path(health["data_dir"]) == work / "DATA_DIR"
            assert health["defaults"]["qa"]["provider"] == "mock"
            assert json.loads(call("/api/v1/system/ocr/refiners")) == {"refiners":[]}
            results["refiners_disabled"] = True
            books = "/api/v1/books"
            assert not json.loads(call(books))
            call(books, headers={"Origin": "https://other.invalid"}, status=403)
            call("/api/v1/ai/test", "POST", status=403)
            call("/api/v1/ai/config", "POST", status=403)
            config = json.loads(call("/api/v1/ai/config"))
            assert config["provider_override"] == "mock" and not config["gemini_configured"]
            results["step"] = "sample"
            sample = json.loads(call(books + "/reading-sample", "POST"))
            base = books + "/" + quote(sample["book_id"])
            refs = json.loads(call(base + "/prelude"))["inline_citations"]
            assert [r["page_num"] for r in refs] == [1, 2] and all(r["verified"] and r["phrase"] for r in refs)
            error = call(base + "/ocr/1/refine", "POST", b'{"region_bbox":[0.1,0.1,0.5,0.5]}',
                         {"Content-Type":"application/json"}, 422)
            assert "未启用" in json.loads(error)["detail"]
            pdf = call(base + "/pdf")
            digest = hashlib.sha256(pdf).hexdigest()
            assert digest == sample["manifest"]["primary_doc"]["sha256"]
            results["step"] = "deduplication"
            headers = {"Content-Type": "application/pdf", "X-PDF-Name": quote("试读 A & B.PDF")}
            assert json.loads(call(books + "/import-file", "POST", pdf, headers))["already_exists"]
            assert len(json.loads(call(books))) == 1
            results["step"] = "progress-safety"
            progress = work / "DATA_DIR" / (sample["book_id"] + ".bookpack") / "workspace" / "reading_state.json"
            previous = progress.read_bytes()
            progress.write_bytes(b'{"last_page":')
            assert json.loads(call(books))[0]["progress_blocked"]
            call(base + "/reading-state", "PATCH", b'{"last_page":1}', {"Content-Type":"application/json"}, 409)
            assert progress.read_bytes() == b'{"last_page":'
            progress.write_bytes(previous)
            assert not json.loads(call(books))[0]["progress_blocked"]
            results["progress_protected"] = True
            results["step"] = "second-launch"
            subprocess.run(cmd, cwd=work, timeout=45, check=True)
            assert proc.poll() is None and int(marker.read_text("ascii")) == port
            results["step"] = "fixtures"
            folder = ROOT / "Samples"
            if not folder.exists():
                import pymupdf
                sub = folder / "子目录"
                sub.mkdir(parents=True)
                (folder / "01 正文.PDF").write_bytes(pdf)
                (folder / "02 重复.pdf").write_bytes(pdf)
                (folder / "03 损坏.pdf").write_bytes(b"not a PDF")
                (folder / "04 跳过.txt").write_bytes(b"not a book")
                with pymupdf.open() as book:
                    book.new_page().insert_text((50, 120), "Two clocks. A different edition.")
                    book.save(sub / "01 正文.PDF")
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=20)


if __name__ == "__main__":
    if not (ROOT / "OFFLINE-TEST.txt").is_file():
        raise SystemExit("请使用完整的离线验收包")
    result = dict(platform=platform.system(), version=platform.version(), machine=platform.machine(),
                  python=platform.python_version(), passed=False, step="scratch")
    try:
        with tempfile.TemporaryDirectory(prefix="Scholium 试读 ") as scratch:
            check(Path(scratch).resolve(), result)
        result.update(passed=True, step="complete")
    except Exception as error:
        result["failure"] = type(error).__name__
        result["winerror"] = getattr(error, "winerror", None)
    report = json.dumps(result, indent=2)
    print(report, flush=True)
    (ROOT / "check-result.json").write_text(report, encoding="utf8")
    sys.exit(0 if result["passed"] else 1)
