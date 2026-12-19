"""Smoke test for a packaged Windows x64 Scholium portable build or archive."""
import argparse
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile


def find_app_root(base: Path) -> Path:
    if (base / "launch.py").is_file() and (base / "python" / "python.exe").is_file():
        return base
    children = [p for p in base.iterdir() if p.is_dir()]
    if len(children) == 1:
        nested = children[0]
        if (nested / "launch.py").is_file() and (nested / "python" / "python.exe").is_file():
            return nested
    raise FileNotFoundError(f"Could not locate launch.py and python/python.exe under {base}")


def request(port: int, path: str, headers: dict | None = None, timeout: float = 15.0) -> tuple[int, bytes]:
    conn = HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", path, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def wait_for_ready(proc: subprocess.Popen, marker: Path, timeout_seconds: float = 60.0) -> int:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"Scholium exited prematurely with code {proc.returncode}")
        if marker.is_file():
            raw = marker.read_text("ascii", errors="ignore").strip()
            if raw.isdigit():
                port = int(raw)
                if 0 < port < 65536:
                    try:
                        status, _ = request(port, "/_scholium", timeout=2.0)
                        if status == 200:
                            return port
                    except (OSError, ValueError, HTTPException):
                        pass
        time.sleep(0.25)
    raise TimeoutError(f"Timed out after {timeout_seconds}s waiting for {marker} and /_scholium")


def run_smoke(app_root: Path, work_dir: Path, port_hint: int) -> dict:
    python_exe = app_root / "python" / "python.exe"
    if not python_exe.is_file():
        python_exe = Path(sys.executable)

    data_dir = (work_dir / "DATA_DIR").resolve()
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith("SCHOLIUM_") and not k.upper().endswith(("_API_KEY", "_TOKEN"))
    }
    for key in (
        "DATA_DIR",
        "CLI_SANDBOX_DIR",
        "LIBRARY_DATA_DIR",
        "TERM_BANK_DIR",
        "OBSIDIAN_VAULT_DIR",
        "FTS_DB_PATH",
    ):
        env["SCHOLIUM_" + key] = str((work_dir / key).resolve())

    log_path = work_dir / "launch.log"
    cmd = [
        str(python_exe),
        "-I",
        "-B",
        "-X",
        "utf8",
        str(app_root / "launch.py"),
        "--no-browser",
        "--port",
        str(port_hint),
    ]

    marker = data_dir / ".reader-port"
    started = time.monotonic()
    with log_path.open("wb") as log_file:
        proc = subprocess.Popen(
            cmd,
            cwd=app_root,
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        try:
            port = wait_for_ready(proc, marker, timeout_seconds=60.0)
            startup_seconds = round(time.monotonic() - started, 2)

            status, index_body = request(port, "/")
            assert status == 200, f"GET / returned {status}"
            index_text = index_body.decode("utf-8", errors="replace")
            assert "Konstellation · Scholium" in index_text, "GET / missing brand title"
            assert "scholium_logo_favicon.svg" in index_text, "GET / missing favicon link"

            for svg_path in ("/brand/scholium_logo_badge.svg", "/brand/scholium_logo_favicon.svg"):
                status, svg_body = request(port, svg_path)
                assert status == 200, f"GET {svg_path} returned {status}"
                assert b"<svg" in svg_body, f"GET {svg_path} does not contain <svg"

            status, wasm_body = request(port, "/pdfjs/wasm/openjpeg.wasm")
            assert status == 200, f"GET /pdfjs/wasm/openjpeg.wasm returned {status}"
            assert len(wasm_body) > 1024, f"openjpeg.wasm too small: {len(wasm_body)} bytes"

            status, health_body = request(port, "/api/v1/system/health")
            assert status == 200, f"GET /api/v1/system/health returned {status}"
            health = json.loads(health_body.decode("utf-8"))
            assert health.get("status") == "ok", f"Unexpected health status: {health}"
            assert "data_dir" in health, f"Health response missing data_dir: {health}"
            assert Path(health["data_dir"]).resolve() == data_dir, (
                f"data_dir mismatch: {health['data_dir']} != {data_dir}"
            )

            status, books_body = request(port, "/api/v1/books")
            assert status == 200, f"GET /api/v1/books returned {status}"
            books = json.loads(books_body.decode("utf-8"))
            assert isinstance(books, list), f"Expected list from /api/v1/books, got {type(books).__name__}"

            status, _ = request(port, "/api/v1/books", headers={"Origin": "https://other.invalid"})
            assert status == 403, f"Expected 403 for cross-origin /api/v1/books, got {status}"

            return {
                "passed": True,
                "port": port,
                "startup_seconds": startup_seconds,
                "health_status": health["status"],
                "books_count": len(books),
                "openjpeg_wasm_bytes": len(wasm_body),
            }
        except Exception:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
            log_text = log_path.read_text("utf-8", errors="replace") if log_path.is_file() else ""
            if log_text:
                print("=== Scholium subprocess output ===", file=sys.stderr)
                print(log_text, file=sys.stderr)
            raise
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)


def main() -> None:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--zip", type=Path, dest="zip_path")
    group.add_argument("--dir", type=Path, dest="dir_path")
    parser.add_argument("--port", type=int, default=18420)
    args = parser.parse_args()

    temp_root = Path(tempfile.mkdtemp(prefix="scholium-smoke-"))
    try:
        if args.zip_path:
            extract_dir = temp_root / "unpacked"
            extract_dir.mkdir()
            with zipfile.ZipFile(args.zip_path) as zf:
                zf.extractall(extract_dir)
            app_root = find_app_root(extract_dir)
        else:
            app_root = find_app_root(args.dir_path.resolve())

        work_dir = temp_root / "runtime"
        work_dir.mkdir()
        summary = run_smoke(app_root, work_dir, args.port)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)


if __name__ == "__main__":
    main()
