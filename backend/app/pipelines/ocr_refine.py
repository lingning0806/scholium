"""Pluggable Stage-2 local crop OCR refinement (zero heavy dependencies in core)."""
from __future__ import annotations

import base64
import json
import logging
import os
import shlex
import subprocess
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import urlparse

import httpx
import pymupdf
from pydantic import BaseModel, Field

from app.config import Settings
from app.pipelines.ocr_archive import now
from app.pipelines.page_ocr import OcrError, OcrLine, OcrRefinement, PageOcr

MAX_LINES_PER_REQUEST = 25
BLOCK_MAX_SIDE = 1280
BLOCK_MAX_PIXELS = 900_000
LINE_MAX_WIDTH = 1280
LINE_MAX_HEIGHT = 192
SKEW_OVERLAP_THRESHOLD = 0.25


class RefinerStatus(BaseModel):
    id: str
    label: str
    kind: Literal["http", "subprocess", "mock"]
    available: bool
    detail: str = ""


class CropDiff(BaseModel):
    line_index: int
    bbox: tuple[float, float, float, float]
    crop_bbox: tuple[float, float, float, float]
    old_text: str
    new_text: str
    changed: bool
    crop_png_b64: str


class LineRefineResult(BaseModel):
    refiner: str
    candidate_key: str | None = None
    record: PageOcr | None = None
    actual_mode: Literal["line", "block"]
    fallback_used: bool = False
    skew_overlap: bool = False
    alignment_mismatch: bool = False
    warning: str = ""
    diffs: list[CropDiff] = Field(default_factory=list)
    raw_block_lines: list[str] = Field(default_factory=list)
    block_crop_png_b64: str | None = None


class RegionRefineResult(BaseModel):
    refiner: str
    region_bbox: tuple[float, float, float, float]
    crop_png_b64: str
    lines: list[str]
    raw_text: str


@dataclass(frozen=True)
class CropTextOutput:
    lines: list[str]
    raw_text: str


class CropRefiner(Protocol):
    id: str
    label: str
    kind: Literal["http", "subprocess", "mock"]

    def status(self) -> RefinerStatus: ...

    def refine_crop(
        self,
        png_bytes: bytes,
        *,
        hint_lines: list[str] | None = None,
    ) -> CropTextOutput: ...


def _is_loopback_url(url: str) -> bool:
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    return parsed.hostname.lower() in ("127.0.0.1", "localhost", "::1")


class HttpCropRefiner:
    id = "local_http"
    label = "本地 HTTP 精读侧车"
    kind: Literal["http", "subprocess", "mock"] = "http"

    def __init__(self, base_url: str, *, timeout: float = 90.0):
        self.base_url = base_url.strip().rstrip("/")
        self.timeout = timeout

    def status(self) -> RefinerStatus:
        if not self.base_url:
            return RefinerStatus(id=self.id, label=self.label, kind=self.kind, available=False, detail="未配置地址")
        if not _is_loopback_url(self.base_url):
            return RefinerStatus(
                id=self.id, label=self.label, kind=self.kind, available=False,
                detail="仅允许本机回环地址（127.0.0.1 / localhost）",
            )
        return RefinerStatus(id=self.id, label=self.label, kind=self.kind, available=True, detail=self.base_url)

    def refine_crop(self, png_bytes: bytes, *, hint_lines: list[str] | None = None) -> CropTextOutput:
        if not _is_loopback_url(self.base_url):
            raise OcrError("精读服务仅允许连接本机回环地址。")
        endpoint = self.base_url if self.base_url.endswith("/refine") else f"{self.base_url}/refine"
        payload = {"png_b64": base64.b64encode(png_bytes).decode("ascii"), "prompt": "ocr"}
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(endpoint, json=payload)
        except httpx.HTTPError as exc:
            raise OcrError(f"无法连接本地精读侧车：{exc}") from exc
        if resp.status_code != 200:
            raise OcrError(f"本地精读侧车返回错误（HTTP {resp.status_code}）。")
        try:
            data = resp.json()
        except ValueError as exc:
            raise OcrError("本地精读侧车响应非合法 JSON。") from exc
        raw_lines = data.get("lines")
        if isinstance(raw_lines, list):
            lines = [str(x).strip() for x in raw_lines if str(x).strip()]
        else:
            raw = str(data.get("raw_text") or "")
            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        return CropTextOutput(lines=lines, raw_text=str(data.get("raw_text") or "\n".join(lines)))


class ManagedSubprocessRefiner:
    id = "paddle_vl18"
    label = "本地侧车插件（PaddleOCR-VL / 命令行）"
    kind: Literal["http", "subprocess", "mock"] = "subprocess"

    def __init__(self, command: str, *, idle_seconds: int = 180):
        self.command = command.strip()
        self.idle_seconds = max(5, int(idle_seconds))
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._timer: threading.Timer | None = None
        self._closed = False

    def status(self) -> RefinerStatus:
        if not self.command:
            return RefinerStatus(id=self.id, label=self.label, kind=self.kind, available=False, detail="未配置启动命令")
        try:
            parts = shlex.split(self.command)
        except ValueError:
            return RefinerStatus(id=self.id, label=self.label, kind=self.kind, available=False, detail="命令语法无效")
        if not parts:
            return RefinerStatus(id=self.id, label=self.label, kind=self.kind, available=False, detail="未配置启动命令")
        exe = Path(parts[0]).expanduser()
        if exe.is_absolute() and not (exe.is_file() and os.access(exe, os.X_OK)):
            return RefinerStatus(id=self.id, label=self.label, kind=self.kind, available=False, detail="未找到可执行程序")
        return RefinerStatus(
            id=self.id, label=self.label, kind=self.kind, available=True,
            detail=f"按需懒启动 · 空闲 {self.idle_seconds}s 自动卸载",
        )

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _schedule_idle_unload(self) -> None:
        self._cancel_timer()
        timer = threading.Timer(self.idle_seconds, self._idle_unload)
        timer.daemon = True
        timer.start()
        self._timer = timer

    def _idle_unload(self) -> None:
        with self._lock:
            self._stop_locked()

    def _stop_locked(self) -> None:
        self._cancel_timer()
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                proc.stdin.flush()
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=2)

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            self._stop_locked()

    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def _ensure_started_locked(self) -> subprocess.Popen[str]:
        if self._closed:
            raise OcrError("精读插件正在关闭。")
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        try:
            args = shlex.split(self.command)
        except ValueError as exc:
            raise OcrError("本地精读命令配置格式错误。") from exc
        if not args:
            raise OcrError("未配置本地精读命令。")
        env = {k: v for k, v in os.environ.items() if not k.upper().endswith(("_API_KEY", "_TOKEN"))}
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.Popen(
                args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                bufsize=1,
                env=env,
                creationflags=flags,
            )
        except OSError as exc:
            raise OcrError(f"无法启动本地精读侧车：{exc}") from exc
        ready_line = _readline_with_timeout(proc, 60.0)
        if not ready_line:
            stderr_tail = _drain_stderr(proc)
            proc.terminate()
            raise OcrError(f"本地精读侧车启动失败或超时。{stderr_tail}".strip())
        try:
            ready = json.loads(ready_line)
        except ValueError as exc:
            proc.terminate()
            raise OcrError("本地精读侧车握手信息非合法 JSON。") from exc
        if not ready.get("ready"):
            proc.terminate()
            raise OcrError("本地精读侧车未就绪。")
        self._proc = proc
        return proc

    def refine_crop(self, png_bytes: bytes, *, hint_lines: list[str] | None = None) -> CropTextOutput:
        with self._lock:
            self._cancel_timer()
            proc = self._ensure_started_locked()
            req_id = uuid.uuid4().hex
            req = json.dumps({"id": req_id, "png_b64": base64.b64encode(png_bytes).decode("ascii"), "prompt": "ocr"})
            try:
                assert proc.stdin is not None
                proc.stdin.write(req + "\n")
                proc.stdin.flush()
            except OSError as exc:
                self._stop_locked()
                raise OcrError(f"写入精读侧车失败：{exc}") from exc
            resp_line = _readline_with_timeout(proc, 120.0)
            if not resp_line:
                self._stop_locked()
                raise OcrError("本地精读侧车响应超时或已退出。")
            try:
                resp = json.loads(resp_line)
            except ValueError as exc:
                self._stop_locked()
                raise OcrError("本地精读侧车输出解析失败。") from exc
            if resp.get("id") != req_id or not resp.get("ok"):
                self._schedule_idle_unload()
                raise OcrError(str(resp.get("error") or "本地精读识别失败。"))
            lines = [str(x).strip() for x in resp.get("lines", []) if str(x).strip()]
            raw_text = str(resp.get("raw_text") or "\n".join(lines))
            self._schedule_idle_unload()
            return CropTextOutput(lines=lines, raw_text=raw_text)


def _readline_with_timeout(proc: subprocess.Popen[str], timeout: float) -> str:
    result: list[str] = []

    def _read():
        if proc.stdout is not None:
            result.append(proc.stdout.readline())

    reader = threading.Thread(target=_read, daemon=True)
    reader.start()
    reader.join(timeout)
    return result[0].strip() if result else ""


def _drain_stderr(proc: subprocess.Popen[str]) -> str:
    if proc.stderr is None or proc.poll() is None:
        return ""
    try:
        return proc.stderr.read().strip()[-200:]
    except OSError:
        return ""


class MockCropRefiner:
    id = "mock_refiner"
    label = "模拟精读插件（离线测试）"
    kind: Literal["http", "subprocess", "mock"] = "mock"

    def status(self) -> RefinerStatus:
        return RefinerStatus(id=self.id, label=self.label, kind=self.kind, available=True, detail="离线模拟精读")

    @staticmethod
    def _mock_improve(text: str) -> str:
        updated = (
            text.replace("ſ", "s")
            .replace("Erkenntiliss", "Erkenntniss")
            .replace("woll", "wohl")
            .replace("original", "verified")
        )
        return updated if updated != text else f"{text} [精读修正]"

    def refine_crop(self, png_bytes: bytes, *, hint_lines: list[str] | None = None) -> CropTextOutput:
        if not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            raise OcrError("传入精读裁片非 PNG 图像。")
        if hint_lines:
            out = [self._mock_improve(line) for line in hint_lines]
        else:
            out = ["Manual region mock transcript"]
        return CropTextOutput(lines=out, raw_text="\n".join(out))


_POOL_LOCK = threading.Lock()
_SUBPROCESS_POOL: dict[tuple[str, int], ManagedSubprocessRefiner] = {}


def _get_subprocess_refiner(cmd: str, idle_seconds: int) -> ManagedSubprocessRefiner:
    key = (cmd.strip(), max(5, int(idle_seconds)))
    with _POOL_LOCK:
        for existing_key in list(_SUBPROCESS_POOL):
            if existing_key != key:
                _SUBPROCESS_POOL.pop(existing_key).shutdown()
        if key not in _SUBPROCESS_POOL:
            _SUBPROCESS_POOL[key] = ManagedSubprocessRefiner(key[0], idle_seconds=key[1])
        return _SUBPROCESS_POOL[key]


def shutdown_refiners() -> None:
    with _POOL_LOCK:
        for refiner in _SUBPROCESS_POOL.values():
            refiner.shutdown()
        _SUBPROCESS_POOL.clear()


def list_refiners(settings: Settings) -> list[RefinerStatus]:
    items: list[RefinerStatus] = []
    if settings.ocr_refiner_cmd.strip():
        items.append(_get_subprocess_refiner(settings.ocr_refiner_cmd, settings.ocr_refiner_idle_seconds).status())
    if settings.ocr_refiner_url.strip():
        items.append(HttpCropRefiner(settings.ocr_refiner_url).status())
    if settings.ocr_refiner_mock:
        items.append(MockCropRefiner().status())
    return items


def get_refiner(settings: Settings, refiner_id: str | None = None) -> CropRefiner:
    candidates: list[CropRefiner] = []
    if settings.ocr_refiner_cmd.strip():
        candidates.append(_get_subprocess_refiner(settings.ocr_refiner_cmd, settings.ocr_refiner_idle_seconds))
    if settings.ocr_refiner_url.strip():
        candidates.append(HttpCropRefiner(settings.ocr_refiner_url))
    if settings.ocr_refiner_mock:
        candidates.append(MockCropRefiner())
    if not candidates:
        raise OcrError("未启用任何本地裁片精读插件。")
    if refiner_id:
        for item in candidates:
            if item.id == refiner_id:
                st = item.status()
                if not st.available:
                    raise OcrError(f"精读插件不可用：{st.detail}")
                return item
        raise OcrError(f"未找到精读插件：{refiner_id}")
    for item in candidates:
        if item.status().available:
            return item
    first = candidates[0].status()
    raise OcrError(f"精读插件当前不可用：{first.detail}")


def _vertical_overlap_ratio(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    ha = max(1e-6, a[3] - a[1])
    hb = max(1e-6, b[3] - b[1])
    ov = min(a[3], b[3]) - max(a[1], b[1])
    return ov / min(ha, hb)


def _horizontal_overlap_ratio(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    wa = max(1e-6, a[2] - a[0])
    wb = max(1e-6, b[2] - b[0])
    ov = min(a[2], b[2]) - max(a[0], b[0])
    return ov / min(wa, wb)


def safe_line_crop_box(lines: list[OcrLine], index: int) -> tuple[float, float, float, float]:
    """Compute anti-column-bleed and anti-neighbor-bleed normalized crop box for a single line."""
    x0, y0, x1, y1 = lines[index].bbox
    lh = max(1e-4, y1 - y0)
    pad_x = max(0.008, 0.45 * lh)
    pad_y = max(0.003, 0.24 * lh)

    left_limit, right_limit = 0.0, 1.0
    prev_bottom, next_top = 0.0, 1.0
    for j, other in enumerate(lines):
        if j == index:
            continue
        ox0, oy0, ox1, oy1 = other.bbox
        # Horizontal neighbor (another column on the same band)
        if _vertical_overlap_ratio((x0, y0, x1, y1), (ox0, oy0, ox1, oy1)) > 0.30:
            if ox1 <= x0:
                left_limit = max(left_limit, (ox1 + x0) * 0.5)
            elif ox0 >= x1:
                right_limit = min(right_limit, (x1 + ox0) * 0.5)
        # Vertical neighbor in the same column
        if min(x1, ox1) - max(x0, ox0) > 0:
            if oy1 <= y0:
                prev_bottom = max(prev_bottom, (oy1 + y0) * 0.5)
            elif oy0 >= y1:
                next_top = min(next_top, (y1 + oy0) * 0.5)

    cx0 = max(left_limit, min(x0, x0 - pad_x))
    cx1 = min(right_limit, max(x1, x1 + pad_x))
    cy0 = max(prev_bottom, min(y0, y0 - pad_y))
    cy1 = min(next_top, max(y1, y1 + pad_y))
    if cx1 <= cx0:
        cx0, cx1 = x0, x1
    if cy1 <= cy0:
        cy0, cy1 = y0, y1
    return (round(cx0, 6), round(cy0, 6), round(cx1, 6), round(cy1, 6))


def _same_column_neighbors(a: OcrLine, b: OcrLine) -> bool:
    return _horizontal_overlap_ratio(a.bbox, b.bbox) > 0.35


def safe_block_crop_box(lines: list[OcrLine], indices: list[int]) -> tuple[float, float, float, float]:
    boxes = [safe_line_crop_box(lines, i) for i in indices]
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def are_contiguous_same_column(lines: list[OcrLine], indices: list[int]) -> bool:
    if len(indices) < 2:
        return False
    for k in range(len(indices) - 1):
        i, j = indices[k], indices[k + 1]
        if j != i + 1 or not _same_column_neighbors(lines[i], lines[j]):
            return False
    return True


def detect_line_skew_overlap(lines: list[OcrLine], indices: list[int]) -> bool:
    """Detect axis-aligned line-box vertical overlap (> 25%) caused by page skew."""
    idx_set = set(indices)
    for idx in indices:
        box = lines[idx].bbox
        for j, other in enumerate(lines):
            if j == idx:
                continue
            if not _same_column_neighbors(lines[idx], other):
                continue
            # Check selected line against neighbors (either selected or immediately adjacent)
            if j in idx_set or abs(j - idx) == 1:
                if _vertical_overlap_ratio(box, other.bbox) > SKEW_OVERLAP_THRESHOLD:
                    return True
    return False


def _validate_norm_box(bbox: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = bbox
    if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
        raise OcrError("区域裁剪框坐标须位于 [0, 1] 且宽和高大于零。")
    if (x1 - x0) < 0.01 or (y1 - y0) < 0.01:
        raise OcrError("区域裁剪框过小，请扩大框选范围。")
    return (float(x0), float(y0), float(x1), float(y1))


def render_crop_png(
    pdf: Path,
    page_num: int,
    norm_bbox: tuple[float, float, float, float],
    *,
    max_w: int = BLOCK_MAX_SIDE,
    max_h: int = BLOCK_MAX_SIDE,
    max_pixels: int = BLOCK_MAX_PIXELS,
    target_scale: float = 4.0,
) -> bytes:
    """Render an exact PNG slice directly from PDF using PyMuPDF, strictly capped in pixel dimensions."""
    x0, y0, x1, y1 = _validate_norm_box(norm_bbox)
    with pymupdf.open(pdf) as doc:
        page = doc.load_page(page_num - 1)
        pw, ph = page.rect.width, page.rect.height
        clip = pymupdf.Rect(x0 * pw, y0 * ph, x1 * pw, y1 * ph)
        cw, ch = max(1.0, clip.width), max(1.0, clip.height)
        scale = min(
            target_scale,
            max_w / cw,
            max_h / ch,
            (max_pixels / (cw * ch)) ** 0.5,
        )
        scale = max(0.25, scale)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip, alpha=False, annots=False)
        png = pix.tobytes("png")
    del pix
    pymupdf.TOOLS.store_shrink(100)
    return png


def _build_candidate_record(
    prev: PageOcr,
    *,
    refiner_id: str,
    mode: Literal["line", "block"],
    line_indices: list[int],
    replacements: dict[int, str],
) -> tuple[PageOcr, list[CropDiff]]:
    new_lines: list[OcrLine] = []
    for i, orig in enumerate(prev.lines):
        if i in replacements:
            txt = replacements[i].strip()
            if txt and txt != orig.text and "\n" not in txt and "\r" not in txt:
                new_lines.append(orig.model_copy(update={"text": txt, "words": []}))
                continue
        new_lines.append(orig)
    candidate = PageOcr(
        version=1,
        source_sha256=prev.source_sha256,
        page_num=prev.page_num,
        engine=prev.engine,
        language=prev.language,
        created_at=now(),
        lines=new_lines,
        corrected=False,
        parent_revision=prev.revision,
        refinement=OcrRefinement(
            refiner=refiner_id,
            mode=mode,
            base_revision=prev.revision,
            line_indices=line_indices,
        ),
    )
    return candidate, []


def refine_page_lines(
    pdf: Path,
    prev: PageOcr,
    line_indices: list[int],
    refiner: CropRefiner,
    *,
    mode: Literal["auto", "line", "block"] = "auto",
) -> tuple[PageOcr | None, LineRefineResult]:
    """Run Stage-2 crop OCR on selected Stage-1 lines with strict block/skew gating."""
    if not line_indices:
        raise OcrError("请至少选择一行进行裁片精读。")
    if len(line_indices) > MAX_LINES_PER_REQUEST:
        raise OcrError(f"单次最多精读 {MAX_LINES_PER_REQUEST} 行，请分段选取。")
    ordered = sorted(set(line_indices))
    if ordered[0] < 0 or ordered[-1] >= len(prev.lines):
        raise OcrError("选定行号超出本页识别范围。")

    contiguous = are_contiguous_same_column(prev.lines, ordered)
    skew_overlap = detect_line_skew_overlap(prev.lines, ordered)
    has_hyphen_or_garbled = any(
        prev.lines[i].text.rstrip().endswith(("-", "=")) or "\ufffd" in prev.lines[i].text
        for i in ordered
    )

    if mode == "block" and not contiguous:
        raise OcrError("按块裁片仅支持同栏连续行。")

    if mode == "block":
        try_block = True
    elif mode == "line":
        try_block = False
    else:
        if skew_overlap and contiguous:
            try_block = True
        else:
            try_block = contiguous and len(ordered) >= 4 and not has_hyphen_or_garbled

    fallback_used = False
    warning = ""

    if try_block:
        block_box = safe_block_crop_box(prev.lines, ordered)
        block_png = render_crop_png(
            pdf, prev.page_num, block_box,
            max_w=BLOCK_MAX_SIDE, max_h=BLOCK_MAX_SIDE, max_pixels=BLOCK_MAX_PIXELS,
        )
        block_b64 = base64.b64encode(block_png).decode("ascii")
        out = refiner.refine_crop(block_png, hint_lines=[prev.lines[i].text for i in ordered])
        if len(out.lines) == len(ordered):
            replacements = {idx: text for idx, text in zip(ordered, out.lines)}
            candidate, _ = _build_candidate_record(
                prev, refiner_id=refiner.id, mode="block", line_indices=ordered, replacements=replacements,
            )
            diffs = [
                CropDiff(
                    line_index=idx,
                    bbox=prev.lines[idx].bbox,
                    crop_bbox=block_box,
                    old_text=prev.lines[idx].text,
                    new_text=replacements[idx],
                    changed=(replacements[idx] != prev.lines[idx].text),
                    crop_png_b64=block_b64,
                )
                for idx in ordered
            ]
            return candidate, LineRefineResult(
                refiner=refiner.id,
                actual_mode="block",
                fallback_used=False,
                skew_overlap=skew_overlap,
                alignment_mismatch=False,
                diffs=diffs,
                block_crop_png_b64=block_b64,
            )
        # Line count mismatch!
        if skew_overlap:
            return None, LineRefineResult(
                refiner=refiner.id,
                actual_mode="block",
                fallback_used=False,
                skew_overlap=True,
                alignment_mismatch=True,
                warning=(
                    f"检测到页面倾斜导致行框纵向重叠，整块精读输出（{len(out.lines)} 行）"
                    f"与原行框（{len(ordered)} 行）不一致，已禁止回退单行裁切以防邻行串读。"
                    "请对照下方整块原图与参考文本人工校订。"
                ),
                raw_block_lines=out.lines,
                block_crop_png_b64=block_b64,
            )
        if mode == "block":
            return None, LineRefineResult(
                refiner=refiner.id,
                actual_mode="block",
                fallback_used=False,
                skew_overlap=False,
                alignment_mismatch=True,
                warning=(
                    f"按块裁片输出（{len(out.lines)} 行）与选中行数（{len(ordered)} 行）不一致，"
                    "请改用「自动 / 逐行」模式或手工核对参考文本。"
                ),
                raw_block_lines=out.lines,
                block_crop_png_b64=block_b64,
            )
        fallback_used = True

    # Per-line crop path
    if skew_overlap:
        warning = "当前选区存在页面倾斜行框重叠，单行轴对齐裁片可能带入上下邻行边缘文字；请对照裁片原图核对后采纳。"

    replacements = {}
    diffs: list[CropDiff] = []
    for idx in ordered:
        cbox = safe_line_crop_box(prev.lines, idx)
        line_png = render_crop_png(
            pdf, prev.page_num, cbox,
            max_w=LINE_MAX_WIDTH, max_h=LINE_MAX_HEIGHT, max_pixels=LINE_MAX_WIDTH * LINE_MAX_HEIGHT,
        )
        out = refiner.refine_crop(line_png, hint_lines=[prev.lines[idx].text])
        joined = " ".join(out.lines).strip()
        new_text = joined if joined else prev.lines[idx].text
        replacements[idx] = new_text
        diffs.append(
            CropDiff(
                line_index=idx,
                bbox=prev.lines[idx].bbox,
                crop_bbox=cbox,
                old_text=prev.lines[idx].text,
                new_text=new_text,
                changed=(new_text != prev.lines[idx].text),
                crop_png_b64=base64.b64encode(line_png).decode("ascii"),
            )
        )

    candidate, _ = _build_candidate_record(
        prev, refiner_id=refiner.id, mode="line", line_indices=ordered, replacements=replacements,
    )
    return candidate, LineRefineResult(
        refiner=refiner.id,
        actual_mode="line",
        fallback_used=fallback_used,
        skew_overlap=skew_overlap,
        alignment_mismatch=False,
        warning=warning,
        diffs=diffs,
    )


def refine_page_region(
    pdf: Path,
    page_num: int,
    region_bbox: tuple[float, float, float, float],
    refiner: CropRefiner,
) -> RegionRefineResult:
    """Manual bounding-box crop fallback when Stage-1 misses or clips characters."""
    box = _validate_norm_box(region_bbox)
    png = render_crop_png(
        pdf, page_num, box,
        max_w=BLOCK_MAX_SIDE, max_h=BLOCK_MAX_SIDE, max_pixels=BLOCK_MAX_PIXELS,
    )
    out = refiner.refine_crop(png)
    return RegionRefineResult(
        refiner=refiner.id,
        region_bbox=box,
        crop_png_b64=base64.b64encode(png).decode("ascii"),
        lines=out.lines,
        raw_text=out.raw_text,
    )
