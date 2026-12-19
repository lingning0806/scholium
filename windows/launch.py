"""Local-only desktop entry point for the self-contained build."""
import argparse
import asyncio
import getpass
import hashlib
import tempfile
import os
from pathlib import Path
import socket
import sys
import webbrowser
from http.client import HTTPConnection, HTTPException

ROOT = Path(__file__).resolve().parent
HOST = "127.0.0.1"


def existing(port, identity):
    conn = HTTPConnection(HOST, port, timeout=1)
    try:
        conn.request("GET", "/_scholium")
        reply = conn.getresponse()
        return reply.status == 200 and reply.read(65) == identity.encode()
    except (OSError, ValueError, HTTPException):
        return False
    finally:
        conn.close()


def open_reader(port, browser):
    url = f"http://{HOST}:{port}/"
    print(f"星注已启动  {url}\n请保留此窗口。退出时按 Ctrl+C。", flush=True)
    if browser:
        try:
            webbrowser.open(url)
        except (OSError, webbrowser.Error):
            print("请复制上方地址，在 Edge 或 Chrome 中打开。")


async def main(args):
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    trial = (ROOT / "OFFLINE-TEST.txt").is_file()
    if not trial and not (ROOT / "Scholium-Gemini.cmd").is_file() and not (ROOT / "SCHOLIUM-MACOS-APP.txt").is_file():
        raise SystemExit("程序包不完整，请先完整解压。")
    if trial:
        # Each extracted test copy has its own disposable shelf, outside the synced directory.
        token = hashlib.sha256(os.fsencode(ROOT)).hexdigest()[:12]
        work = Path(tempfile.gettempdir()) / ("Scholium-test-" + token)
        if args.check:
            work = Path(args.check).resolve()
        for key in list(os.environ):
            if key.upper().startswith("SCHOLIUM_") or key.upper().endswith(("_API_KEY", "_TOKEN")):
                del os.environ[key]
        for key in ("DATA_DIR", "CLI_SANDBOX_DIR", "LIBRARY_DATA_DIR", "TERM_BANK_DIR",
                    "OBSIDIAN_VAULT_DIR", "FTS_DB_PATH"):
            os.environ["SCHOLIUM_" + key] = str(work / key)
        for role in ("LLM", "PRELUDE", "QA", "MARGINALIA"):
            os.environ["SCHOLIUM_" + role + "_PROVIDER"] = "mock"
            os.environ["SCHOLIUM_" + role + "_MODEL"] = "mock-scholar"
        os.environ["SCHOLIUM_UPDATE_CHECK_ENABLED"] = "false"
        print("离线验收版 · 临时书库 · 请勿输入密钥或导入私人材料。", flush=True)
    elif args.check:
        raise SystemExit("自测仅可用于离线验收包")
    elif args.gemini:
        if not sys.stdin.isatty():
            raise SystemExit("请在本机终端中启动")
        key = getpass.getpass("Google Gemini API Key（仅本次使用，输入时隐藏，直接回车取消） ").strip()
        if not key:
            return
        os.environ["GEMINI_API_KEY"] = key
    from app.config import Settings, get_settings
    Settings.model_config["env_file"] = None
    root = get_settings().resolved_data_dir()
    identity = hashlib.sha256(os.fsencode(root)).hexdigest()
    state = root / ".reader-port"
    import uvicorn
    from fastapi.responses import PlainTextResponse
    from fastapi.staticfiles import StaticFiles
    from app.main import app

    try:
        previous = int(state.read_text("ascii"))
        if 0 < previous < 65536 and existing(previous, identity):
            if args.gemini:
                raise SystemExit("已有星注服务运行，请先在原窗口按 Ctrl+C 退出，再启动密钥入口。")
            open_reader(previous, not args.no_browser)
            return
    except (OSError, ValueError):
        pass
    with socket.socket() as sock:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind((HOST, args.port))
        except OSError:
            sock.bind((HOST, 0))
        port = sock.getsockname()[1]
        origin = f"http://{HOST}:{port}"

        @app.middleware("http")
        async def guard(req, call_next):
            if (req.headers.get("host") != f"{HOST}:{port}"
                    or req.headers.get("origin", origin) != origin
                    or req.headers.get("sec-fetch-site") == "cross-site" and req.url.path.startswith("/api/")):
                return PlainTextResponse("Local requests only", status_code=403)
            if trial and req.method not in {"GET", "HEAD"} and req.url.path.rstrip("/").endswith(
                ("/ai/test", "/ai/config", "/export/obsidian", "/companion", "/relink/preview")
            ):
                from fastapi.responses import JSONResponse
                return JSONResponse({"detail": "离线验收版仅模拟问答，无法连接或保存外部服务。"}, status_code=403)
            response = await call_next(req)
            if trial:
                response.headers["Content-Security-Policy"] = (
                    "default-src 'self'; img-src 'self' data: blob:; worker-src 'self' blob:; "
                    "style-src 'self' 'unsafe-inline'; font-src 'self' data: blob:; "
                    "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
                )
                response.headers["Referrer-Policy"] = "no-referrer"
                if req.url.path.startswith("/api/"):
                    response.headers["Cache-Control"] = "no-store"
            return response

        @app.get("/_scholium")
        def ready():
            return PlainTextResponse(identity)

        app.mount("/", StaticFiles(directory=ROOT / "dist", html=True))
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning", proxy_headers=False))

        async def announce():
            while not server.started:
                await asyncio.sleep(.05)
            if not hasattr(app.state, "ocr_jobs"):
                print("书库被占用或不可写，请先退出已有服务并检查权限。")
                server.should_exit = True
                return
            try:
                state.write_text(str(port), "ascii")
            except OSError:
                print("无法记录端口，请检查书库权限。")
            if args.pid_file:
                try:
                    pid_path = Path(args.pid_file)
                    pid_path.parent.mkdir(parents=True, exist_ok=True)
                    pid_path.write_text(str(os.getpid()), "ascii")
                except OSError:
                    print("无法记录进程编号，请检查写入权限。")
            open_reader(port, not args.no_browser)

        notifier = asyncio.create_task(announce())
        try:
            await server.serve(sockets=[sock])
            if not server.started or not hasattr(app.state, "ocr_jobs"):
                raise SystemExit(1)
        finally:
            notifier.cancel()
            if args.pid_file:
                try:
                    Path(args.pid_file).unlink(missing_ok=True)
                except OSError:
                    pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--gemini", action="store_true")
    parser.add_argument("--check")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--port", type=int, default=18420)
    parser.add_argument("--pid-file")
    try:
        asyncio.run(main(parser.parse_args()))
    except KeyboardInterrupt:
        pass
    except OSError as exc:
        print("无法启动，请检查书库写入权限、解压路径和本机端口。", exc)
        sys.exit(1)
