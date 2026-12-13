"""Offline R3 -> R3.1 -> R3 data check. Pass both verified trial ZIPs in that order.
Uses the current Python and installed backend dependencies, not the Windows runtime.
All application copies, PDF and progress are disposable and local to this run.
"""
from contextlib import contextmanager
import hashlib
from http.client import HTTPConnection
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote
from zipfile import ZipFile

DIGESTS = (
    "b87e2254529ad76b9b3919255751f0b14b015fdc8c0cb363143cf5200550c18d",
    "039ed9a4ba7c8b0e408da77c0d340cb0feb21039fb23509b1911a93a567739ab",
)


def unpack(archive, expected, dest):
    with archive.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != expected:
            raise ValueError("Unexpected trial archive")
        f.seek(0)
        with ZipFile(f) as z:
            for n in z.namelist():
                if n.startswith(("dist/", "app/")) or n in ("OFFLINE-TEST.txt", "launch.py"):
                    z.extract(n, dest)
    if not (dest / "OFFLINE-TEST.txt").is_file():
        raise ValueError("Missing trial marker")


@contextmanager
def service(app, data):
    marker = data / "DATA_DIR/.reader-port"
    marker.unlink(missing_ok=True)
    worker = subprocess.Popen([sys.executable, "-I", "-B", "-X", "utf8", app / "launch.py",
                               "--port", "0", "--check", data, "--no-browser"], cwd=app,
                              stdout=subprocess.DEVNULL)
    try:
        for _ in range(300):
            if worker.poll() is not None:
                raise RuntimeError("Trial service stopped")
            if marker.is_file() and marker.stat().st_size:
                break
            time.sleep(.1)
        port = int(marker.read_text("ascii"))

        def request(endpoint, method="GET", body=None):
            conn = HTTPConnection("127.0.0.1", port, timeout=30)
            try:
                conn.request(method, "/api/v1/" + endpoint, json.dumps(body) if body else None,
                             {"Content-Type": "application/json"})
                reply = conn.getresponse()
                raw = reply.read()
                assert reply.status == 200, reply.status
                return json.loads(raw) if not endpoint.endswith("/qa/stream") else raw
            finally:
                conn.close()

        health = request("system/health")
        assert Path(health["data_dir"]) == marker.parent
        assert all(t["provider"] == "mock" for t in health["defaults"].values())
        assert request("ai/config")["provider_override"] == "mock"
        yield request
    finally:
        if worker.poll() is None:
            worker.terminate()
        worker.wait(timeout=15)


def snapshot(data):
    return {f.relative_to(data): (hashlib.sha256(f.read_bytes()).hexdigest(), f.stat().st_mtime_ns)
            for f in data.rglob("*") if f.is_file() and (f.suffix == ".pdf" or
            any(part.endswith(".bookpack") for part in f.parts))}


def run(root, archives):
    original, updated, data = root / "R3", root / "R3.1", root / "试读资料"
    for archive, digest, target in zip(archives, DIGESTS, [original, updated], strict=True):
        unpack(Path(archive), digest, target)
    with service(original, data) as call:
        book = call("books/reading-sample", "POST")
        base = "books/" + quote(book["book_id"])
        # Open the R3 guide first so its lazily built location index is in the snapshot too.
        assert call(base+"/prelude")["inline_citations"][1]["page_num"] == 2
        call(base+"/reading-state", "PATCH", {"last_page":2, "view_mode":"reader"})
        call(base+"/highlights", "POST", {"page_num":2, "text":"知道", "note":"合成试读笔记",
                                         "study":{"kind":"假说", "locator":"第二日"}})
        call(base+"/qa/stream", "POST", {"question":"这两天的前提有什么变化？","page_num":2})
        assert call(base+"/threads")[0]["messages"][-1]["role"] == "assistant"
    saved = snapshot(data)
    assert len(saved) >= 6 and any(f.suffix == ".pdf" for f in saved)
    with service(updated, root / "另一书架") as fresh:
        assert fresh("books") == []
    # Take the old program offline without ever removing any data.
    retired = original.rename(root / "已停用 R3")
    for label, program in (("R3.1", updated), ("R3", retired)):
        with service(program, data) as call:
            row, = call("books")
            assert row["last_page"] == 2 and row["source_exists"]
            assert call(base+"/highlights")[0]["note"] == "合成试读笔记"
            assert call(base+"/prelude")["inline_citations"][1]["page_num"] == 2
            assert call(base+"/threads")[0]["messages"][-1]["role"] == "assistant"
        current = snapshot(data)
        assert current == saved, [str(p) for p in current.keys() | saved.keys() if current.get(p) != saved.get(p)]
        print("PASS", label, "page 2, guide, note, QA, protected file hashes and mtimes", len(saved))


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 3:
        raise SystemExit("Use python alpha-r31-switch.py R3.zip R3.1.zip")
    with tempfile.TemporaryDirectory(prefix="scholium-switch-") as tmp:
        run(Path(tmp).resolve(), sys.argv[1:])
