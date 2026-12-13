"""Optional end-to-end replay for the unpacked offline Windows trial."""
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def require(condition, why):
    if not condition:
        raise RuntimeError(why)


def fingerprint(files):
    result = []
    for p in files:
        with p.open("rb") as f:
            result.append((hashlib.file_digest(f, "sha256").hexdigest(), p.stat().st_mtime_ns))
    return result


def launch(work, env, mode, stage, shots, log):
    marker = work / "DATA_DIR" / ".reader-port"
    marker.unlink(missing_ok=True)
    proc = subprocess.Popen([sys.executable, "-I", "-B", "-X", "utf8", ROOT/"launch.py",
                             "--port", "0", "--no-browser", "--check", work], cwd=ROOT, env=env)
    try:
        for _ in range(1200):
            require(proc.poll() is None, "server stopped before readiness")
            if marker.is_file() and marker.stat().st_size:
                break
            time.sleep(.1)
        else:
            raise TimeoutError("server did not start")
        port = int(marker.read_text("ascii"))
        conn = HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request("GET", "/api/v1/system/health")
            health = json.loads(conn.getresponse().read())
        finally:
            conn.close()
        require(Path(health["data_dir"]).resolve() == work/"DATA_DIR", "unexpected library")
        require(all(health["defaults"][role]["provider"] == "mock" for role in ("prelude","qa")),
                "unexpected provider")
        print(mode, stage, proc.pid, flush=True)
        print(mode, stage, proc.pid, file=log, flush=True)
        result = subprocess.run(["node", HERE/"resume.cjs", f"http://127.0.0.1:{port}/", mode, stage, shots],
                                env=env, cwd=work.parent, timeout=200, stdout=log)
        result.check_returncode()
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=20)


def run(scratch, evidence, log):
    require((ROOT/"OFFLINE-TEST.txt").is_file(), "use only in an extracted trial")
    env = {k:v for k,v in os.environ.items() if not k.upper().startswith("SCHOLIUM_")
           and not k.upper().endswith(("_API_KEY", "_TOKEN"))}
    require(shutil.which("node"), "Node is not available; use manual checks")
    subprocess.run(["node","-e","require('playwright')"], cwd=HERE, env=env, check=True)
    welcome = evidence/"welcome"
    welcome.mkdir()
    (scratch/"welcome").mkdir()
    launch(scratch/"welcome"/"original", env, "scrollbar", "welcome", welcome, log)
    print("PASS welcome: three viewports, no scroll, citation on page 2", file=log, flush=True)
    # Give the disposable welcome sample one Stage-1 record without installing OCR.
    work = scratch/"welcome"/"original"
    pack, = (work/"DATA_DIR").glob("*.bookpack")
    sha = json.loads((pack/"manifest.json").read_bytes())["primary_doc"]["sha256"]
    cached = pack/"ocr/pages/2.json"
    cached.parent.mkdir(parents=True,exist_ok=True)
    cached.write_text(json.dumps(dict(version=1, source_sha256=sha, page_num=2,
        engine="tesseract", language="chi_sim", created_at="2026-12-13T00:00:00Z",
        lines=[dict(text="两只钟合成转写", bbox=[.08,.26,.68,.31], confidence=.88)])),encoding="utf8")
    launch(work, env, "scrollbar", "missing-plugin", welcome, log)
    require(json.loads(cached.read_bytes())["lines"][0]["text"] == "两只钟合成转写", "rollback failed")
    print("PASS no refiner: real empty plugin list, manual correction and rollback",file=log,flush=True)
    for mode in ("scrollbar","default"):
        shots = evidence/mode
        shots.mkdir()
        folder = scratch/mode
        source = folder/"original"
        source.mkdir(parents=True)
        for stage in ("initial","restart","migrated"):
            work = source
            if stage == "migrated":
                work = folder/"relocated"
                target = work/"DATA_DIR"
                target.mkdir(parents=True)
                # Only accept the archive just exported from this one synthetic book.
                with ZipFile(folder/"backup.zip") as archive:
                    expected = {f.relative_to(source/"DATA_DIR").as_posix() for f in pack.rglob("*") if f.is_file()}
                    require(set(archive.namelist()) == expected and archive.testzip() is None, "ZIP mismatch")
                    require(not any(n.lower().endswith(".pdf") for n in expected), "PDF in bookpack")
                    require(all("独立迁移的词义".encode() not in archive.read(n) for n in expected), "personal terms in ZIP")
                    archive.extractall(target)
                pdf.rename(folder/"same-edition.pdf")
            launch(work, env, mode, stage, shots, log)
            library = work/"DATA_DIR"
            pack, = library.glob("*.bookpack")
            pdf, = (library/"pdfs").glob("*/source.pdf")
            stats = fingerprint([pdf, pack/"workspace/highlights.json", pack/"prelude/reading_map.md",
                                 pack/"primary/pages.json"])
            if stage == "initial":
                baseline = stats
            elif stage == "restart":
                require(baseline == stats, "files changed after restart")
            else:
                require([h for h,_ in baseline] == [h for h,_ in stats], "migration mismatch")
        print("PASS", mode, "cold restart and migration", file=log, flush=True)


if __name__ == "__main__":
    evidence = Path(tempfile.mkdtemp(prefix="Scholium-evidence-")).resolve()
    print("Evidence:", evidence, flush=True)
    with (evidence/"replay.log").open("w",encoding="utf8") as log:
        with tempfile.TemporaryDirectory(prefix="Scholium test ") as work:
            run(Path(work).resolve(), evidence, log)
    print("PASS: welcome at three sizes, both scrollbars, cold restart, backup and dictionary migration")

