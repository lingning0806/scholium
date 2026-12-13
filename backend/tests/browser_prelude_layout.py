"""Isolated Playwright E2E for prelude formatting, balanced sidebar height, and full-width chapter view."""
from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[2]


def _make_pdf(path: Path, chapters: int = 12) -> Path:
    with pymupdf.open() as doc:
        toc = []
        for i in range(1, chapters + 1):
            pg = doc.new_page(width=595, height=842)
            pg.insert_text(
                (64, 140),
                f"LayoutTest Chapter {i}: epistemic conditions and transcendental synthesis.",
                fontsize=14,
            )
            toc.append([1, f"第{i}章 认识条件与论证转折", i])
        doc.set_toc(toc)
        doc.save(path)
    return path


def run(root: Path) -> None:
    work = root / "work"
    shots = Path(os.environ.get("LAYOUT_SHOTS", root / "shots")).resolve()
    work.mkdir()
    shots.mkdir(parents=True, exist_ok=True)
    os.chdir(work)
    for name in list(os.environ):
        if name.startswith("SCHOLIUM_") or name.upper().endswith(("_API_KEY", "_TOKEN")):
            del os.environ[name]
    for key in (
        "DATA_DIR",
        "CLI_SANDBOX_DIR",
        "LIBRARY_DATA_DIR",
        "TERM_BANK_DIR",
        "OBSIDIAN_VAULT_DIR",
        "FTS_DB_PATH",
    ):
        os.environ["SCHOLIUM_" + key] = str(root / key)
    os.environ["SCHOLIUM_LLM_PROVIDER"] = "mock"
    sys.path.insert(0, str(ROOT / "backend"))

    import uvicorn
    from fastapi.staticfiles import StaticFiles
    from app.config import get_settings
    from app.llm.mock_provider import MockLLMProvider
    from app.main import create_app

    get_settings.cache_clear()
    pdf_path = _make_pdf(work / "排版测试专著.pdf", 12)

    original_complete_json = MockLLMProvider.complete_json

    async def rich_complete_json(self, system, user, schema):
        out, usage = await original_complete_json(self, system, user, schema)
        if schema.__name__ == "ChapterBatchBriefOutput":
            for b in out.briefs:
                b.core_thesis = (
                    f"【原文】在本章核心转折处，「LayoutTest Chapter」[[p:{b.start_page}]]确立了人类认识需要感性直观与知性概念双重条件的论证基线[原书页码实证]。"
                    "【解释】读者初看时容易把认识条件与心理表象混为一谈，进而质疑先验观念论陷入主观主义；然而一旦追踪后续对范畴误用的批判，就会发现离开先验感性论便无法区分客观时间秩序与主观知觉序列[外部背景/模型解释]。"
                    "这段长摘要模拟真实专著每章数百字的密排微导读输出，用于在紧凑侧栏中测试三行折叠与全宽章节视图的可读性表现。"
                )
        elif schema.__name__ == "ReduceGlobalOutput":
            dense_wall = (
                "翻开这部重构阅读版，读者首先需要留意卷首划定的文本边界：【原文】编者补译归位了漏掉的原书注释，「LayoutTest Chapter 1」[[p:1]]说明版本取舍，"
                "明确交代未收录修订版序言、致谢、书目与索引，因此作者在修订版序言中的总括自述以及后文缺失章节均属待核实[原书页码实证]。"
                "带着这份审慎步入第一部分，读者立刻会亲历贯通全书的核心思想困境：顺着日常直觉与英美主流批判，先验观念论[术语库命中]似乎把认识关在心灵表象之内，"
                "又不得不在幕后假定不可知的物自身，由此把反怀疑论论证剥离出来的可分离性方案初看都颇具说服力（pp. 1-4）[原书页码实证][外部背景/模型解释]。"
                "然而【原文】第2章正是在此处制造了决定性转折：「LayoutTest Chapter 2」[[p:2]]阐明了认识条件与人类认识的推论性，揭示出有限认识者既需概念又需感性直观，一旦割掉先验感性论便无法区分客观事件秩序与主观知觉序列[原书页码实证]。"
            )
            single_nl = (
                "紧随其后的是中段方法论推进，模型此处仅用单个换行分段，界面渲染应忠实呈现为独立段落[外部背景/模型解释]。\n"
                "第二行继续追踪跨章呼应：感性条件与知性演绎在第三部分汇合于图型论，回答抽象范畴何以施用于时空经验。"
            )
            out.reading_map_md = f"## 文本边界与论证转折\n\n{dense_wall}\n\n{single_nl}"
        return out, usage

    MockLLMProvider.complete_json = rich_complete_json  # type: ignore[method-assign]

    frontend = ROOT / "frontend"
    dist = root / "dist"
    subprocess.run(
        ["node", "node_modules/vite/bin/vite.js", "build", "--outDir", str(dist)],
        cwd=frontend,
        check=True,
    )

    app = create_app()
    app.mount("/", StaticFiles(directory=dist, html=True))

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}/"
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(250):
                if server.started:
                    break
                time.sleep(0.025)
            assert server.started
            subprocess.run(
                ["node", str(frontend / "tests" / "preludeLayout.cjs"), url, str(pdf_path), str(shots)],
                check=True,
                timeout=120,
            )
        finally:
            MockLLMProvider.complete_json = original_complete_json  # type: ignore[method-assign]
            server.should_exit = True
            thread.join(timeout=5)
            get_settings.cache_clear()

    print("Prelude layout browser regression OK")


if __name__ == "__main__":
    origin = Path.cwd()
    with tempfile.TemporaryDirectory(prefix="scholium-layout-") as tmp:
        try:
            run(Path(tmp).resolve())
        finally:
            os.chdir(origin)
