"""Smoke test for a packaged macOS Scholium.app or Scholium.dmg."""
from __future__ import annotations

import argparse
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile
import time


def request(
    port: int,
    path: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> tuple[int, bytes]:
    conn = HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request(method, path, headers=headers or {})
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def wait_for_ready(proc: subprocess.Popen[bytes], marker: Path, timeout_seconds: float = 60.0) -> int:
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


def verify_bundle_structure(app_dir: Path) -> None:
    required = [
        app_dir / "Contents" / "Info.plist",
        app_dir / "Contents" / "MacOS" / "Scholium",
        app_dir / "Contents" / "Resources" / "Scholium.icns",
        app_dir / "Contents" / "Resources" / "runtime" / "python" / "bin" / "python3",
        app_dir / "Contents" / "Resources" / "runtime" / "launch.py",
        app_dir / "Contents" / "Resources" / "runtime" / "SCHOLIUM-MACOS-APP.txt",
        app_dir / "Contents" / "Resources" / "runtime" / "dist" / "index.html",
    ]
    for path in required:
        if not path.exists():
            raise FileNotFoundError(f"Missing required bundle file: {path}")
    icns = app_dir / "Contents" / "Resources" / "Scholium.icns"
    if icns.stat().st_size == 0:
        raise ValueError("Scholium.icns is empty")


def run_smoke(app_dir: Path, work_dir: Path) -> dict[str, object]:
    verify_bundle_structure(app_dir)
    launcher = app_dir / "Contents" / "MacOS" / "Scholium"
    data_dir = (work_dir / "DATA_DIR").resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    pid_file = (work_dir / "scholium.pid").resolve()
    log_path = work_dir / "launch.log"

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
    env["SCHOLIUM_UPDATE_CHECK_ENABLED"] = "false"

    cmd = [
        str(launcher),
        "--no-browser",
        "--port",
        "0",
        "--pid-file",
        str(pid_file),
    ]
    marker = data_dir / ".reader-port"
    started = time.monotonic()

    with log_path.open("wb") as log_file:
        proc = subprocess.Popen(
            cmd,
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
                assert b"<svg" in svg_body, f"GET {svg_path} missing <svg"

            status, wasm_body = request(port, "/pdfjs/wasm/openjpeg.wasm")
            assert status == 200, f"GET /pdfjs/wasm/openjpeg.wasm returned {status}"
            assert len(wasm_body) > 1024, f"openjpeg.wasm too small: {len(wasm_body)} bytes"

            status, health_body = request(port, "/api/v1/system/health")
            assert status == 200, f"GET /api/v1/system/health returned {status}"
            health = json.loads(health_body.decode("utf-8"))
            assert health.get("version"), "health response missing version"

            status, books_body = request(port, "/api/v1/books")
            assert status == 200, f"GET /api/v1/books returned {status}"
            books_data = json.loads(books_body.decode("utf-8"))
            assert isinstance(books_data, list), f"Expected list from /api/v1/books, got {type(books_data).__name__}"

            status, _ = request(port, "/api/v1/books", headers={"Origin": "https://other.invalid"})
            assert status == 403, f"Expected 403 for cross-origin /api/v1/books, got {status}"

            status, demo_body = request(
                port,
                "/api/v1/books/reading-sample",
                method="POST",
                headers={"Origin": f"http://127.0.0.1:{port}"},
            )
            assert status == 200, f"POST /api/v1/books/reading-sample returned {status}: {demo_body[:200]!r}"

            # Also verify --stop terminates cleanly when pointed at the same pid file
            assert pid_file.is_file(), f"Missing pid file: {pid_file}"
            stop_pid_file = data_dir / ".reader-pid"
            stop_pid_file.write_text(pid_file.read_text("ascii"), "ascii")
            subprocess.run([str(launcher), "--stop"], env=env, check=True, timeout=15)
            proc.wait(timeout=10)
            assert proc.poll() is not None, "Process did not exit after --stop"

            return {
                "ok": True,
                "port": port,
                "startup_seconds": startup_seconds,
                "version": health.get("version"),
                "stop_verified": True,
            }
        except Exception:
            if log_path.is_file():
                tail = log_path.read_text("utf-8", errors="replace")[-2000:]
                if tail:
                    print("--- launch.log tail ---\n" + tail, file=sys.stderr)
            raise
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)


def mount_dmg_and_copy(dmg_path: Path, dest_dir: Path) -> tuple[Path, str]:
    proc = subprocess.run(
        ["hdiutil", "attach", "-nobrowse", "-readonly", "-plist", str(dmg_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=True,
    )
    info = plistlib.loads(proc.stdout)
    mount_point = None
    for entity in info.get("system-entities", []):
        if entity.get("mount-point"):
            mount_point = entity["mount-point"]
            break
    if not mount_point:
        raise RuntimeError(f"Could not find mount point for {dmg_path}")
    src_app = Path(mount_point) / "Scholium.app"
    if not src_app.is_dir():
        subprocess.run(["hdiutil", "detach", mount_point, "-force"], check=False)
        raise FileNotFoundError(f"Scholium.app not found in mounted DMG: {mount_point}")
    dst_app = dest_dir / "Scholium.app"
    subprocess.run(["ditto", str(src_app), str(dst_app)], check=True)
    return dst_app, mount_point


def main() -> int:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--app", type=Path)
    group.add_argument("--dmg", type=Path)
    args = parser.parse_args()

    mount_point = None
    with tempfile.TemporaryDirectory(prefix="scholium-macos-smoke-") as tmp_raw:
        tmp = Path(tmp_raw)
        try:
            if args.dmg:
                app_dir, mount_point = mount_dmg_and_copy(args.dmg.resolve(), tmp / "installed")
            else:
                app_dir = args.app.resolve()
            result = run_smoke(app_dir, tmp / "work")
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        finally:
            if mount_point:
                subprocess.run(
                    ["hdiutil", "detach", mount_point, "-force"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )


if __name__ == "__main__":
    raise SystemExit(main())
