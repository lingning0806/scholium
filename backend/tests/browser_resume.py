"""Cold PDF resume in fresh processes and browsers, with and without a scrollbar."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from zipfile import ZipFile

from browser_book_ocr import ROOT, protect, wait


def run(root):
    ui = ROOT / "frontend"
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith("SCHOLIUM_") and not k.upper().endswith(("_API_KEY", "_TOKEN"))}
    env.update(SCHOLIUM_LLM_PROVIDER="mock", SCHOLIUM_PRELUDE_PROVIDER="mock", SCHOLIUM_QA_PROVIDER="mock")
    subprocess.run(["node", "node_modules/vite/bin/vite.js", "build", "--outDir", root/"dist"],
                   check=True, cwd=ui, env=env)
    index = root/"dist/index.html"
    html = index.read_bytes()
    for mode in ("welcome", "scrollbar", "default"):
        # Account for the real trial banner even in the source-only regression.
        if mode == "welcome":
            index.write_bytes(html.replace(b"</head>", b'<meta name="scholium-trial" content="offline"></head>'))
        out = Path(os.environ.get("RESUME_SHOTS", root/"shots")).resolve()/mode
        out.mkdir(parents=True, exist_ok=True)
        for key in ("DATA_DIR", "CLI_SANDBOX_DIR", "LIBRARY_DATA_DIR", "TERM_BANK_DIR",
                    "OBSIDIAN_VAULT_DIR", "FTS_DB_PATH"):
            env["SCHOLIUM_" + key] = str(root/mode/key)
        library = root/mode/"DATA_DIR"
        library.mkdir(parents=True)
        endpoint = root/"endpoint"
        stages = ("welcome",) if mode == "welcome" else ("initial", "restart", "migrated")
        for stage in stages:
            if stage == "migrated":
                # Only the archive just emitted by this test in its own scratch directory.
                library = root/mode/"migrated"
                library.mkdir()
                env["SCHOLIUM_DATA_DIR"] = str(library)
                with ZipFile(root/mode/"backup.zip") as zf:
                    assert zf.testzip() is None
                    assert not any(name.lower().endswith(".pdf") for name in zf.namelist())
                    assert set(zf.namelist()) == {
                        f.relative_to(pack.parent).as_posix() for f in pack.rglob("*") if f.is_file()
                    }
                    assert all("独立迁移的词义".encode() not in zf.read(name) for name in zf.namelist())
                    zf.extractall(library)
                pdf.rename(root/mode/"same-edition.pdf")
            endpoint.unlink(missing_ok=True)
            child = subprocess.Popen([sys.executable, Path(__file__).with_name("browser_journey.py").resolve(),
                                      "serve"], cwd=root, env=env)
            try:
                wait(endpoint, child)
                print(mode, stage, child.pid, flush=True)
                subprocess.run(["node", ui/"tests/resume.cjs", endpoint.read_text(), mode, stage, out],
                               env=env, cwd=root/mode, check=True, timeout=150)
            finally:
                child.terminate()
                child.wait(timeout=12)
            if mode == "welcome":
                index.write_bytes(html)
                print("Welcome at 100%, 125% and 150% viewport equivalents OK", flush=True)
                break
            pack, = library.glob("*.bookpack")
            pdf, = (library/"pdfs").glob("*/source.pdf")
            check = protect([pdf, pack/"workspace/highlights.json", pack/"prelude/reading_map.md",
                             pack/"primary/pages.json"])
            if stage == "initial":
                saved = check
            elif stage == "restart":
                assert saved == check
            else:
                assert saved[0][0] == check[0][0]
                assert [x[0] for x in saved[1:]] == [x[0] for x in check[1:]]
                print(mode, "ZIP migration and PDF reassociation verified", flush=True)
        if mode != "welcome":
            print(mode, "cold restart: source, notes, extraction and guide unchanged", flush=True)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="sch-resume-") as tmp:
        run(Path(tmp).resolve())
