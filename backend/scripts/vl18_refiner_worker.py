"""Standalone external PaddleOCR-VL 1.8 crop-refiner sidecar (stdin/stdout JSONL).

Run inside the isolated Paddle/VL-1.8 virtual environment; never imported by core Scholium.
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import signal
import sys
from tempfile import TemporaryDirectory
from pathlib import Path

os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")
os.environ.setdefault("PADDLE_PDX_DISABLE_AUTO_LOGGING_CONFIG", "True")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")


def _cap_and_write(png_bytes: bytes, dest: Path, *, max_side: int = 1280,
                   max_pixels: int = 900_000) -> None:
    from PIL import Image

    with Image.open(io.BytesIO(png_bytes)) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        scale = min(1.0, max_side / max(1, max(w, h)), (max_pixels / max(1, w * h)) ** 0.5)
        if scale < 1.0:
            rgb = rgb.resize(
                (max(1, int(round(w * scale))), max(1, int(round(h * scale)))),
                Image.Resampling.LANCZOS,
            )
        rgb.save(dest, format="PNG")


def _extract_lines(result) -> list[str]:
    lines: list[str] = []
    for item in result:
        for blk in item.get("parsing_res_list", []):
            if hasattr(blk, "content"):
                lines.extend(ln.strip() for ln in str(blk.content).splitlines() if ln.strip())
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", required=True)
    parser.add_argument("--cpu-threads", type=int, default=2)
    args = parser.parse_args()

    model_dir = Path(args.model_dir).expanduser().resolve()
    if not model_dir.is_dir():
        sys.stderr.write(f"Model directory not found: {model_dir}\n")
        return 2

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    import paddleocr

    # Redirect model logs away from stdout so the JSONL protocol stays clean.
    orig_stdout = sys.stdout
    sys.stdout = sys.stderr
    try:
        pipeline = paddleocr.PaddleOCRVL(
            vl_rec_model_dir=str(model_dir),
            use_layout_detection=False,
            cpu_threads=max(1, args.cpu_threads),
            enable_mkldnn=False,
        )
    finally:
        sys.stdout = orig_stdout

    orig_stdout.write(json.dumps({"ready": True, "refiner": "paddle_vl18"}) + "\n")
    orig_stdout.flush()

    with TemporaryDirectory(prefix="scholium-vl18-") as tmpdir:
        crop_path = Path(tmpdir) / "crop.png"
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            req = json.loads(line)
            if req.get("cmd") == "quit":
                break
            req_id = req.get("id", "")
            try:
                png_bytes = base64.b64decode(req["png_b64"])
                _cap_and_write(png_bytes, crop_path)
                sys.stdout = sys.stderr
                try:
                    res = pipeline.predict(
                        str(crop_path),
                        use_layout_detection=False,
                        prompt_label=str(req.get("prompt") or "ocr"),
                    )
                finally:
                    sys.stdout = orig_stdout
                lines = _extract_lines(res)
                resp = {"id": req_id, "ok": True, "lines": lines, "raw_text": "\n".join(lines)}
            except Exception as exc:
                sys.stdout = orig_stdout
                resp = {"id": req_id, "ok": False, "error": str(exc)}
            orig_stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            orig_stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
