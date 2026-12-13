"""On-demand local OCR. Only a raster of the requested page reaches the engine."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

import pymupdf
from pydantic import BaseModel, Field, computed_field, model_validator

from app.schemas.bookpack import OcrSource

Engine = Literal["vision", "tesseract"]


class OcrError(Exception):
    pass


class OcrWord(BaseModel):
    text: str = Field(min_length=1)
    bbox: tuple[float, float, float, float]
    confidence: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def validate_box(self):
        x, y, right, bottom = self.bbox
        if not (0 <= x < right <= 1 and 0 <= y < bottom <= 1):
            raise ValueError("识别行坐标无效")
        return self


class OcrLine(OcrWord):
    # Older sidecars and Vision report only line boundaries.
    words: list[OcrWord] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_words(self):
        if self.words and self.text != _join_words(self.words):
            raise ValueError("识别行与词不一致")
        return self


def _join_words(words: list[OcrWord]) -> str:
    return re.sub(r"(?<=[一-鿿]) (?=[一-鿿])", "", " ".join(w.text for w in words))


class OcrRefinement(BaseModel):
    refiner: str = Field(min_length=1, max_length=64)
    mode: Literal["line", "block", "region"]
    base_revision: str = Field(min_length=1, max_length=128)
    line_indices: list[int] = Field(default_factory=list)
    region_bbox: tuple[float, float, float, float] | None = None


class PageOcr(BaseModel):
    version: Literal[1]
    source_sha256: str
    page_num: int
    engine: Engine
    language: str
    created_at: str
    lines: list[OcrLine] = Field(min_length=1)
    corrected: bool = False
    parent_revision: str | None = None
    refinement: OcrRefinement | None = None

    @computed_field
    @property
    def confidence(self) -> float:
        return round(sum(line.confidence for line in self.lines) / len(self.lines), 3)

    @computed_field
    @property
    def quality(self) -> Literal["reviewed", "low", "machine"]:
        if self.corrected:
            return "reviewed"
        # Conservative gate, not a calibrated accuracy estimate.
        if self.confidence < .80 or any(
            line.confidence < .6 or any(w.confidence < .35 for w in line.words)
            or re.search(r"[\ufffd\ue000-\uf8ff]", line.text) for line in self.lines
        ):
            return "low"
        return "machine"

    @computed_field
    @property
    def revision(self) -> str:
        # A repeat run with identical text and geometry keeps old selections valid.
        payload = [self.source_sha256, self.page_num,
                   [(line.text, line.bbox, [(w.text, w.bbox) for w in line.words]) for line in self.lines]]
        if self.corrected:
            payload.append(("reviewed", self.parent_revision))
        return sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


def source(record: PageOcr) -> OcrSource:
    return OcrSource.model_validate(record, from_attributes=True)


def read_cached(root: Path, sha: str, page: int) -> PageOcr | None:
    path = root / "ocr" / "pages" / f"{page}.json"
    try:
        if getattr(path.stat(), "st_flags", 0) & 0x40000000:
            return None
        record = PageOcr.model_validate_json(path.read_bytes())
        if record.source_sha256 == sha and record.page_num == page and sha:
            return record
    except (OSError, ValueError):
        pass
    return None


def tesseract_path(configured: str) -> Path | None:
    if configured:
        candidates = [Path(configured.strip('"')).expanduser()]
    else:
        candidates = []
        if sys.platform == "win32":
            for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
                if root := os.environ.get(key):
                    candidates.append(Path(root) / "Tesseract-OCR" / "tesseract.exe")
                    if key == "LOCALAPPDATA":
                        candidates.append(Path(root) / "Programs" / "Tesseract-OCR" / "tesseract.exe")
            # Only absolute PATH entries. Never search a PDF's working directory.
            for entry in os.environ.get("PATH", "").split(";"):
                directory = Path(entry.strip('"'))
                if directory.is_absolute():
                    candidates.append(directory / "tesseract.exe")
        elif found := shutil.which("tesseract"):
            candidates.append(Path(found))
    for path in candidates:
        if sys.platform == "win32" and path.suffix.lower() != ".exe":
            continue
        if path.is_absolute() and path.is_file() and os.access(path, os.X_OK):
            return path
    return None


def _run(args: list[str], *, data: bytes = b"", timeout: int = 75) -> str:
    # Never use a shell or pass provider credentials on to an OCR executable.
    env = {k: v for k, v in os.environ.items() if not k.upper().endswith(("_API_KEY", "_TOKEN"))}
    env["OMP_THREAD_LIMIT"] = "1"
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if sys.platform == "win32" and data:
            # Keep Tesseract below the interactive reader on small Windows PCs.
            flags |= getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        result = subprocess.run(args, input=data, capture_output=True, check=True,
                                timeout=timeout, env=env,
                                creationflags=flags)
        # Some Windows builds print the data folder in the local code page.
        # The language IDs themselves are ASCII. Never guess an OCR transcript.
        return result.stdout.decode("utf-8-sig", errors="replace" if "--list-langs" in args else "strict")
    except subprocess.TimeoutExpired as exc:
        raise OcrError("本页识别超时，请重试或换用其他本地引擎。") from exc
    except (OSError, subprocess.CalledProcessError, UnicodeError) as exc:
        raise OcrError("无法运行本地识别引擎，请检查安装、权限和语言包。") from exc


def engines(configured: str) -> dict[str, list[str]]:
    available = {}
    if sys.platform == "darwin" and Path("/usr/bin/osascript").is_file():
        available["vision"] = ["auto"]
    if binary := tesseract_path(configured):
        try:
            output = _run([str(binary), "--list-langs"], timeout=6)
        except OcrError:
            return available
        langs = sorted({s.strip() for s in output.splitlines()
                        if re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{1,39}", s.strip())
                        and s.strip() not in ("osd", "equ")})
        if langs:
            bilingual = [s + "+eng" for s in ("chi_sim", "chi_tra", "deu", "fra")
                         if s in langs and "eng" in langs]
            # Preserve the existing default and expose only installed combinations.
            mixed = [s + "+eng+deu" for s in ("chi_sim", "chi_tra")
                     if {s, "eng", "deu"}.issubset(langs)]
            available["tesseract"] = bilingual + langs + mixed
    return available


def raster(pdf: Path, page_num: int) -> tuple[bytes, int, int]:
    with pymupdf.open(pdf) as doc:
        page = doc.load_page(page_num - 1)
        w, h = page.rect.width, page.rect.height
        scale = min(3.0, 4000 / max(w, h), (9_000_000 / (w * h)) ** 0.5)
        image = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False, annots=False)
        result = image.tobytes("png"), image.width, image.height
    # Each OCR page uses a fresh document. Its decoded images will never be
    # reused by the next page. Drop unreferenced MuPDF resources before OCR.
    del image
    pymupdf.TOOLS.store_shrink(100)
    return result


def parse_tsv(output: str, width: int, height: int) -> list[OcrLine]:
    groups: dict[tuple[str, ...], list] = {}
    for row in output.splitlines():
        cols = row.split("\t", 11)
        if len(cols) != 12 or cols[0] != "5" or not cols[11].strip():
            continue
        x, y, w, h = map(int, cols[6:10])
        if w <= 0 or h <= 0:
            continue
        groups.setdefault(tuple(cols[1:5]), []).append((x, y, x + w, y + h, float(cols[10]), cols[11].strip()))
    lines = []
    for words in groups.values():
        left, top, right, bottom, scores, _ = zip(*words)
        tokens = [OcrWord(text=t, bbox=(x/width, y/height, r/width, b/height), confidence=c/100)
                  for x, y, r, b, c, t in words]
        text = _join_words(tokens)
        lines.append(OcrLine(text=text, words=tokens, bbox=(min(left)/width, min(top)/height,
                                              max(right)/width, max(bottom)/height),
                             confidence=sum(scores)/len(scores)/100))
    return lines


# Fixed JavaScript for Automation program using the macOS Vision framework.
# No Apple events, app control, user-supplied source code or Xcode required.
_VISION = r"""
ObjC.import("Vision");
function run(argv) {
    const req = $.VNRecognizeTextRequest.alloc.init;
    req.recognitionLevel = 0;
    if (req.respondsToSelector("setAutomaticallyDetectsLanguage:")) req.automaticallyDetectsLanguage = true;
    const handler = $.VNImageRequestHandler.alloc.initWithURLOptions($.NSURL.fileURLWithPath(argv[0]), $({}));
    if (!handler.performRequestsError($([req]), Ref())) throw Error("Vision failed");
    const rows = [];
    for (let i = 0; i < req.results.count; i++) {
        const obs = req.results.objectAtIndex(i);
        const t = obs.topCandidates(1).firstObject;
        const r = obs.boundingBox;
        rows.push({text: ObjC.unwrap(t.string), confidence: t.confidence,
          bbox: [r.origin.x, 1-r.origin.y-r.size.height, r.origin.x+r.size.width, 1-r.origin.y]
            .map(n => Math.max(0, Math.min(1,n)))});
    }
    return JSON.stringify(rows);
}
"""


def recognize(pdf: Path, page_num: int, engine: Engine, language: str, configured: str) -> list[OcrLine]:
    if language not in engines(configured).get(engine, []):
        raise OcrError("当前设备没有对应的识别引擎或语言包，请刷新检测。")
    png, width, height = raster(pdf, page_num)
    if engine == "vision":
        with TemporaryDirectory(prefix="scholium-ocr-") as folder:
            path = Path(folder) / "page.png"
            path.write_bytes(png)
            raw = _run(["/usr/bin/osascript", "-l", "JavaScript", "-e", _VISION, str(path)])
            return [OcrLine.model_validate(row) for row in json.loads(raw) if row["text"].strip()]
    binary = tesseract_path(configured)
    if not binary:
        raise OcrError("未找到 Tesseract。")
    # Pipe binary data so Windows paths and non-ASCII filenames never enter the CLI.
    output = _run([str(binary), "stdin", "stdout", "-l", language, "tsv"], data=png)
    return parse_tsv(output, width, height)
