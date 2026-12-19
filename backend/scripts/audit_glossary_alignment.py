#!/usr/bin/env python3
"""Zero-AI CLI audit checking Chinese-to-glossary alignment across a Scholium book."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.pipelines.term_audit import (  # noqa: E402
    ExtraTermInput,
    audit_book_alignment,
    format_book_audit_markdown,
)
from app.storage.pack_store import PackStore  # noqa: E402

_MD_KV_RE = re.compile(r"^\s*[-*]\s*`?([^:`：]+)`?\s*[:：]\s*(.+?)\s*$")


def load_extra_terms(path: Path) -> list[ExtraTermInput]:
    """Load personal/custom term pairs from JSON ([{original, preferred}]) or Markdown."""
    raw = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        data = json.loads(raw)
        return [ExtraTermInput.model_validate(item) for item in data]

    terms: list[ExtraTermInput] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [c.strip(" `") for c in stripped.strip("|").split("|")]
            if len(cells) >= 2 and cells[0] and not cells[0].startswith("-") and cells[0] not in ("原文", "原名", "术语"):
                terms.append(ExtraTermInput(original=cells[0], preferred=cells[1]))
            continue
        m = _MD_KV_RE.match(stripped)
        if m:
            terms.append(ExtraTermInput(original=m.group(1).strip(), preferred=m.group(2).strip()))
    return terms


def main() -> int:
    parser = argparse.ArgumentParser(description="Scholium 零 AI 术语一致性批量核查脚本")
    parser.add_argument("--list-books", action="store_true", help="列出书库中的书目及可选版本")
    parser.add_argument("--book-id", help="目标书包 ID")
    parser.add_argument("--edition", help="平行版本 ID（缺省时自动选用首个已对齐版本）")
    parser.add_argument("--start-page", type=int, default=None, help="主读起始物理页码")
    parser.add_argument("--end-page", type=int, default=None, help="主读结束物理页码")
    parser.add_argument("--only-mismatches", action="store_true", help="仅输出存在未对齐术语的段落")
    parser.add_argument("--extra-terms", type=Path, default=None, help="附加词表（.json 或 .md 表格/- 列表）")
    parser.add_argument("--format", choices=["md", "json"], default="md", help="输出格式")
    parser.add_argument("--out", type=Path, default=None, help="将报告写入指定文件")
    args = parser.parse_args()

    settings = get_settings()
    store = PackStore(settings)

    if args.list_books:
        for item in store.list_books():
            manifest = store.get_manifest(item.book_id)
            eds = [f"{ed.edition_id}({ed.language},{ed.alignment.status})" for ed in manifest.editions]
            print(f"{item.book_id}\t{item.title}\tpages={item.page_count}\teditions={','.join(eds) or 'none'}")
        return 0

    if not args.book_id:
        parser.error("请传入 --book-id，或先用 --list-books 查看可用书目。")

    manifest = store.get_manifest(args.book_id)
    edition_id = args.edition
    if not edition_id:
        ready = next((ed.edition_id for ed in manifest.editions if ed.alignment.status == "ready"), None)
        if not ready:
            raise SystemExit(f"书目 {args.book_id} 暂无已对齐的平行版本，请先对齐或传入 --edition。")
        edition_id = ready

    extra = load_extra_terms(args.extra_terms) if args.extra_terms else None
    report = audit_book_alignment(
        store,
        settings,
        args.book_id,
        edition_id,
        only_mismatches=args.only_mismatches,
        start_page=args.start_page,
        end_page=args.end_page,
        extra_terms=extra,
    )
    rendered = (
        report.model_dump_json(indent=2)
        if args.format == "json"
        else format_book_audit_markdown(report)
    )
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered, encoding="utf-8")
        print(f"已写入报告: {args.out}")
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
