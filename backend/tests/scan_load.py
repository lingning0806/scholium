"""Opt-in offline benchmark. Use a new empty scratch directory, never a real pack."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import socket
import sys
import threading
import time

import pymupdf

ROOT = Path(__file__).resolve().parents[2]


def make_book(path: Path, count: int):
    sentences = [
        "A reader comparing two judgments must first ask what makes each claim possible.",
        "The difference between a sign and a reason becomes clear in the next example.",
        "Every observed change invites a question about the order of our experience.",
        "One can remember a succession of events without knowing how they are related.",
        "Consider the conditions under which a rule applies to a particular object.",
        "These distinctions return in the discussion of knowledge and its limits.",
        "A historical account may supply evidence while leaving the inference open.",
        "The second argument requires a separate premise about the use of concepts.",
        "At this point the question turns to the relation between thought and action.",
        "The same sentence can perform a different function in another passage.",
        "This example therefore deserves closer attention before we draw a conclusion.",
    ]
    with pymupdf.open() as doc:
        for i in range(1, count+1):
            with pymupdf.open() as src:
                page = src.new_page(width=504, height=720)
                page.insert_text((44,50),f"Chapter {(i-1)//20+1}     On experience and judgment     {i}",fontsize=13,fontname="tiro")
                for n in range(28):
                    page.insert_text((44,92+n*20),sentences[(n*3+i)%len(sentences)],fontsize=11,fontname="tiro")
                page.insert_text((44,682),f"Reading sample   {i:04d}",fontsize=10)
                bitmap = page.get_pixmap(matrix=pymupdf.Matrix(2.5,2.5), colorspace=pymupdf.csGRAY)
                data = bitmap.tobytes("jpeg",jpg_quality=82)
            out = doc.new_page(width=504,height=720)
            out.insert_image(out.rect,stream=data)
        doc.set_toc([[1, f"Chapter {n//20+1}",n+1] for n in range(0,count,20)])
        doc.save(path)


def prepare(root: Path):
    sys.path.insert(0,str(ROOT/"backend"))
    work = root/"work"
    work.mkdir(exist_ok=True)
    os.chdir(work)
    for key in list(os.environ):
        if (key.startswith("SCHOLIUM_") and key != "SCHOLIUM_TESSERACT_BIN") or key.upper().endswith(("_API_KEY","_TOKEN")):
            del os.environ[key]
    for key in ("DATA_DIR","CLI_SANDBOX_DIR","LIBRARY_DATA_DIR","TERM_BANK_DIR","OBSIDIAN_VAULT_DIR","FTS_DB_PATH"):
        os.environ["SCHOLIUM_"+key] = str(root/key)
    os.environ["SCHOLIUM_LLM_PROVIDER"] = "mock"


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def run(root, count, port, reuse, number, hold):
    root.mkdir(parents=True, exist_ok=True)
    if any(p.name != "dist" for p in root.iterdir()):
        raise ValueError("Use a new benchmark directory containing only the Vite dist folder")
    if not (root/"dist/index.html").is_file():
        raise ValueError("Build the frontend into <scratch>/dist before running")
    if reuse:
        original = json.loads((reuse/"run.json").read_text())
        if not 0 < number < count or original["pages"] != count:
            raise ValueError("Specify a valid --reuse-pages count")
        src = reuse/"扫描专著 benchmark.pdf"
        if digest(src) != original["sha"]:
            raise ValueError("Synthetic benchmark PDF has changed")
        shutil.copyfile(src, root/src.name)
    elif number:
        raise ValueError("--reuse-pages requires --reuse")
    prepare(root)
    import uvicorn
    import httpx
    import psutil
    from app.main import create_app
    from app.pipelines import page_ocr
    from app.config import get_settings
    from fastapi.staticfiles import StaticFiles
    pdf = root/"扫描专著 benchmark.pdf"
    if not pdf.exists():
        make_book(pdf,count)
    before = digest(pdf)
    app = create_app()
    app.mount("/",StaticFiles(directory=root/"dist",html=True))
    assert "eng" in page_ocr.engines(get_settings().tesseract_bin).get("tesseract",[])
    server = uvicorn.Server(uvicorn.Config(app,log_level="warning"))
    proc = psutil.Process()
    peak = {"api_MiB":0, "engine_MiB":0, "combined_MiB":0}
    stop = threading.Event()
    def monitor():
        while not stop.wait(.25):
            child = 0
            for p in proc.children():
                try:
                    if "tesseract" in p.name().lower():
                        child += p.memory_info().rss
                except psutil.Error:
                    pass
            api = proc.memory_info().rss
            for k,v in zip(peak,(api,child,api+child)):
                peak[k] = max(peak[k],round(v/1048576,1))

    with socket.socket() as sock:
        sock.bind(("127.0.0.1",port))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        thread = threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
        thread.start()
        try:
            for _ in range(500):
                if server.started: break
                time.sleep(.02)
            assert server.started
            threading.Thread(target=monitor,daemon=True).start()
            with httpx.Client(base_url=url+"/api/v1/",trust_env=False,timeout=120) as client:
                start = time.perf_counter()
                imp = client.post("books/import",json={"abs_path":f'"{pdf}"'}).raise_for_status().json()
                book = imp["book_id"]
                assert imp["manifest"]["primary_doc"]["page_count"] == count
                assert not imp["manifest"]["primary_doc"]["has_text_layer"]
                base = f"books/{book}"
                job_url = base+"/ocr-job"
                info = dict(url=url,book=book,pages=count,size=pdf.stat().st_size,sha=before,
                            import_s=round(time.perf_counter()-start,3),platform=platform.system(),pid=os.getpid())
                print(json.dumps(info),flush=True)
                (root/"run.json").write_text(json.dumps(info))
                pack = root/"DATA_DIR"/(book+".bookpack")
                protected = [pdf,pack/"primary/pages.json",pack/"manifest.json"]
                if reuse:
                    for n in range(1,number+1):
                        rel = Path("ocr/pages")/f"{n}.json"
                        (pack/rel).parent.mkdir(parents=True,exist_ok=True)
                        shutil.copyfile(reuse/"DATA_DIR"/pack.name/rel,pack/rel)
                        protected.append(pack/rel)
                original = [(p.stat().st_mtime_ns,digest(p)) for p in protected]
                def job():
                    return client.get(job_url).raise_for_status().json()
                assert not job()
                start = time.perf_counter()
                client.post(job_url,json={"action":"start","engine":"tesseract","language":"eng"}).raise_for_status()
                prev = -1
                while True:
                    status = job()
                    if prev != status["cursor"]//10 or status["state"]=="finished":
                        print(round(time.perf_counter()-start,2),status["state"],status["cursor"],"errors",len(status["failed"]),peak,flush=True)
                        prev = status["cursor"]//10
                    if status["state"]=="finished": break
                    if (root/"stop").exists(): raise RuntimeError("benchmark stopped")
                    time.sleep(.25)
                elapsed = round(time.perf_counter()-start,2)
                assert status["cursor"]==count and not status["failed"] and status["skipped"] == number,status
                assert original == [(p.stat().st_mtime_ns,digest(p)) for p in protected]
                print("OCR complete",elapsed,peak,"protected files OK",flush=True)
                (root/"completed.json").write_text(json.dumps(dict(seconds=elapsed,peak=peak,job=status)))
                if hold:
                    until = time.monotonic()+1800
                    while time.monotonic()<until and not (root/"stop").exists():
                        time.sleep(.5)
        finally:
            stop.set()
            server.should_exit=True
            thread.join(timeout=100)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scratch",type=Path)
    parser.add_argument("--pages",type=int,default=300)
    parser.add_argument("--hold",action="store_true",help="Serve the completed sample for up to 30 minutes or until <scratch>/stop exists")
    parser.add_argument("--reuse",type=Path,help="Previous synthetic benchmark directory")
    parser.add_argument("--reuse-pages",type=int,default=0)
    parser.add_argument("--port",type=int,default=0)
    args = parser.parse_args()
    run(args.scratch.resolve(),args.pages,args.port,args.reuse.resolve() if args.reuse else None,args.reuse_pages,args.hold)
