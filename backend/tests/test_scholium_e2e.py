from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app
from app.pipelines.context_assembler import assemble_qa_context, tokenize_multilingual
from app.pipelines.verifier import verify_qa_citations
from app.storage.pack_store import PackStore


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _create_scholarly_pdf(path: Path, page_count: int = 12) -> Path:
    """用 PyMuPDF 生成含目录、英文/德文哲学文本、连字符断行、页眉脚注与原典引文的测试 PDF。"""
    doc = pymupdf.open()
    for idx in range(1, page_count + 1):
        page = doc.new_page(width=595, height=842)
        # 页眉
        page.insert_text((240, 36), f"SCHOLIUM TEST · {idx}", fontsize=9)
        if idx <= 4:
            heading = "Introduction: Epistemological Critique" if idx == 1 else ""
            body = (
                "It is a natural assumption that philosophy begins with Werkzeug "
                "and Kritik of cognition. Cf. Kant KrV B139 and AA 5, 237. "
                "The consciousness examines its own Begriff in phenomenological-"
                "\nmethodical movement across appearances."
            )
        elif idx <= 8:
            heading = "Chapter I: Consciousness and Erscheinung" if idx == 5 else ""
            body = (
                "Here Hegel turns against Kantian formalism and discusses Erscheinung "
                "alongside Wahrnehmung. Notice the dialectical shift from immediacy "
                "toward mediated conceptual necessity in GW 9."
            )
        else:
            heading = "Chapter II: Self-Consciousness and Anerkennung" if idx == 9 else ""
            body = (
                "Self-consciousness achieves truth through Anerkennung and mutual "
                "recognition, answering the earlier epistemological question raised "
                "in the Introduction regarding Werkzeug and cognition."
            )

        if heading:
            page.insert_text((72, 92), heading, fontsize=15)
        page.insert_textbox(
            pymupdf.Rect(72, 128, 520, 620),
            f"Page {idx}. {body}\n\n" + ("Additional scholarly exposition on cognition and Begriff. " * 6),
            fontsize=11,
        )
        page.insert_text(
            (72, 730),
            f"1. Standard critical reference on page {idx}: AA 5, 237.",
            fontsize=8.5,
        )

    doc.set_toc(
        [
            [1, "Introduction", 1],
            [1, "Chapter I: Consciousness", 5],
            [1, "Chapter II: Self-Consciousness", 9],
        ]
    )
    # 罗马页码 + 阿拉伯页码标签测试
    doc.set_page_labels(
        [
            {"startpage": 0, "prefix": "", "style": "r", "firstpagenum": 1},
            {"startpage": 4, "prefix": "", "style": "D", "firstpagenum": 1},
        ]
    )
    doc.save(str(path))
    doc.close()
    return path


def _create_scanned_pdf(path: Path) -> Path:
    """生成无文本层的纯矢量/空白扫描件 PDF。"""
    doc = pymupdf.open()
    for _ in range(3):
        p = doc.new_page(width=595, height=842)
        p.draw_rect(pymupdf.Rect(100, 100, 400, 500), color=(0.2, 0.2, 0.2))
    doc.save(str(path))
    doc.close()
    return path


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    data_dir = tmp_path / "bookpacks"
    sandbox_dir = tmp_path / "cli_sandbox"
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(data_dir))
    monkeypatch.setenv("SCHOLIUM_CLI_SANDBOX_DIR", str(sandbox_dir))
    monkeypatch.setenv("SCHOLIUM_LLM_PROVIDER", "mock")
    get_settings.cache_clear()
    app = create_app()
    with TestClient(app) as tc:
        yield tc
    get_settings.cache_clear()


def test_import_readonly_range_and_scan_support(client: TestClient, tmp_path: Path):
    pdf_path = _create_scholarly_pdf(tmp_path / "hegel_sample.pdf", page_count=12)
    orig_sha = _sha256(pdf_path)
    orig_mtime = pdf_path.stat().st_mtime_ns

    # 1. 无文本层仍可原图阅读，空白页不是数据损坏。
    scan_pdf = _create_scanned_pdf(tmp_path / "scanned.pdf")
    scan_resp = client.post(
        "/api/v1/books/import", json={"abs_path": str(scan_pdf), "profile": "auto"}
    )
    assert scan_resp.status_code == 200
    assert not scan_resp.json()["manifest"]["primary_doc"]["has_text_layer"]
    base = "/api/v1/books/" + scan_resp.json()["book_id"]
    assert client.get(base + "/text-health").json()["status"] == "ok"
    assert client.get(base + "/reading-state").json()["view_mode"] == "reader"
    assert client.post(base + "/prelude/generate", json={}).status_code == 409
    assert client.post(base + "/qa/stream", json={"question": "why?"}).status_code == 409
    client.delete(base).raise_for_status()

    # 2. 正常文本层 PDF 导入与幂等复用
    imp1 = client.post(
        "/api/v1/books/import", json={"abs_path": str(pdf_path), "profile": "auto"}
    )
    assert imp1.status_code == 200
    d1 = imp1.json()
    assert d1["already_exists"] is False
    book_id = d1["book_id"]
    assert d1["manifest"]["primary_doc"]["page_count"] == 12
    assert d1["manifest"]["companion_doc"] is None
    assert d1["manifest"]["alignment"]["status"] == "none"

    imp2 = client.post(
        "/api/v1/books/import", json={"abs_path": str(pdf_path), "profile": "auto"}
    )
    assert imp2.status_code == 200
    assert imp2.json()["already_exists"] is True

    # 3. 归一化 bbox 范围 0..1 与双轨页码校验
    page5 = client.get(f"/api/v1/books/{book_id}/pages/5").json()
    assert page5["page_label"] == "1"  # 第5物理页对应正文阿拉伯页 1
    assert page5["chapter_node_id"] == "ch-02"
    for blk in page5["blocks"]:
        assert len(blk["bbox"]) == 4
        assert all(0.0 <= v <= 1.0 for v in blk["bbox"])

    # 4. HTTP Range 206 流式 PDF 分片传输
    range_resp = client.get(
        f"/api/v1/books/{book_id}/pdf", headers={"Range": "bytes=0-1023"}
    )
    assert range_resp.status_code == 206
    assert range_resp.headers["accept-ranges"] == "bytes"
    assert range_resp.headers["content-range"].startswith("bytes 0-1023/")
    assert len(range_resp.content) == 1024

    # 5. 全文搜索命中
    hits = client.get(f"/api/v1/books/{book_id}/search", params={"q": "Anerkennung"}).json()
    assert len(hits) >= 1
    assert hits[0]["page_num"] >= 9

    # 6. 删除伴生包后，原始 PDF 完好无损
    del_resp = client.delete(f"/api/v1/books/{book_id}")
    assert del_resp.status_code == 200
    assert pdf_path.is_file()
    assert _sha256(pdf_path) == orig_sha
    assert pdf_path.stat().st_mtime_ns == orig_mtime


def test_prelude_monograph_qa_and_budget_assembler(client: TestClient, tmp_path: Path):
    pdf_path = _create_scholarly_pdf(tmp_path / "kant_hegel_study.pdf", page_count=12)
    imp = client.post(
        "/api/v1/books/import",
        json={"abs_path": str(pdf_path), "profile": "monograph"},
    ).json()
    book_id = imp["book_id"]

    # 生成专著完整版导读（Map-Reduce + Verifier + 原典正则抽提）
    gen = client.post(
        f"/api/v1/books/{book_id}/prelude/generate",
        json={"profile": "monograph"},
    )
    assert gen.status_code == 200
    assert gen.json()["started"] is True

    # 读取导读流直到完成
    with client.stream("GET", f"/api/v1/books/{book_id}/prelude/stream") as s:
        lines = [ln for ln in s.iter_lines() if ln]
    assert any("done" in ln for ln in lines)

    prelude = client.get(f"/api/v1/books/{book_id}/prelude").json()
    assert prelude["status"] == "ready"
    assert prelude["profile_used"] == "monograph"
    assert len(prelude["chapter_briefs"]) == 3
    assert "通读脉络" in prelude["reading_map_md"]
    # 验证正文中 KrV B139 / AA 5, 237 / GW 9 已被自动盘点
    cit_refs = {c["raw_ref"] for c in prelude["citations"]}
    assert any("KrV B139" in r for r in cit_refs)
    assert any("AA 5, 237" in r for r in cit_refs)

    # 再次调用 generate(force=False) 应走缓存不重复运行
    gen_cached = client.post(
        f"/api/v1/books/{book_id}/prelude/generate", json={"force": False}
    ).json()
    assert gen_cached["started"] is False
    assert gen_cached["already_ready"] is True

    # 校验 ContextAssembler 绝不硬塞整篇 reading_map_md，且按预算装配 L0-L4
    store = PackStore(get_settings())
    pages_doc = store.get_pages(book_id)
    # 同一原典在多页出现时，每个跳转都应指向当页的引文块。
    gw = next(c for c in prelude["citations"] if c["raw_ref"] == "GW 9")
    assert gw["mentioned_pages"] == [5, 6, 7, 8]
    assert gw["page_bboxes"] == {
        str(page.page_num): next(b.bbox for b in page.blocks if "GW 9" in b.text)
        for page in pages_doc.pages if 5 <= page.page_num <= 8
    }
    # AA 在第 1 页正文和脚注都有，到了第 6 页只在页底脚注出现。
    aa = next(c for c in prelude["citations"] if c["raw_ref"] == "AA 5, 237")
    assert aa["page_bboxes"]["1"][1] < 0.5
    assert aa["page_bboxes"]["6"][1] > 0.8

    smap = store.get_structure_map(book_id)
    briefs = store.get_chapter_briefs(book_id)
    glossary = store.get_glossary(book_id)

    assembled = assemble_qa_context(
        book_title="Kant Hegel Study",
        pages_doc=pages_doc,
        structure_map=smap,
        chapter_briefs=briefs,
        glossary=glossary,
        question="这里的 Anerkennung 如何回应前面导言里的 Werkzeug 问题？",
        page_num=10,
        budget_tokens=7000,
    )
    assert assembled.manifest.estimated_input_tokens <= 7000
    assert "L1 全书压缩骨架" in assembled.manifest.layers_summary
    assert any("L2" in s for s in assembled.manifest.layers_summary)
    assert len(assembled.manifest.recalled_pages) >= 1
    assert "通读脉络（Mock 离线预研）" not in assembled.system_prompt

    # 验证 verifier 拦截越界页码
    cleaned, refs = verify_qa_citations(
        "见 [[p:10]] 与不存在的 [[p:999]]。", pages_doc, allowed_pages=assembled.allowed_pages
    )
    assert "[[p:10]]" in cleaned
    assert "[[p:999]]" not in cleaned
    assert "越界" in cleaned
    assert refs[0].page_num == 10 and refs[0].verified is True

    # 流式问答端到端测试 & 持久化
    with client.stream(
        "POST",
        f"/api/v1/books/{book_id}/qa/stream",
        json={
            "question": "Anerkennung 和导言中的 Werkzeug 有何呼应？",
            "page_num": 10,
            "selection": {
                "doc_slot": "primary",
                "page_num": 10,
                "selected_text": "Self-consciousness achieves truth through Anerkennung",
                "rects": [[0.1, 0.2, 0.8, 0.24]],
            },
        },
    ) as qa_stream:
        body_text = "\n".join(qa_stream.iter_lines())
    assert "event: context_manifest" in body_text
    assert "event: delta" in body_text
    assert "event: citations_verified" in body_text
    assert "event: done" in body_text

    threads = client.get(f"/api/v1/books/{book_id}/threads").json()
    assert len(threads) == 1
    assert len(threads[0]["messages"]) == 2
    assert threads[0]["messages"][1]["context_manifest"]["has_selection"] is True
    focus = threads[0]["messages"][1]["citations"][0]
    assert focus["page_num"] == 10
    assert focus["phrase"] == "Self-consciousness achieves truth through Anerkennung"


def test_qa_quotes_require_page_evidence(client: TestClient, tmp_path: Path):
    path = _create_scholarly_pdf(tmp_path / "qa_quotes.pdf")
    result = client.post("/api/v1/books/import", json={"abs_path": str(path)})
    pages_doc = PackStore(get_settings()).get_pages(result.json()["book_id"])
    _, quoted = verify_qa_citations(
        '「KrV B139」[[p:1]] “AA 5, 237”[[p:1]] "GW 9"[[p:1]] 「GW 9」[[p:7]]',
        pages_doc, allowed_pages={1},
    )
    assert [ref.phrase for ref in quoted] == ["KrV B139", "AA 5, 237", None, None]
    assert all(not ref.verified and not ref.bbox for ref in quoted[2:])


def test_multilingual_tokenizer_cjk_and_latin():
    tokens = tokenize_multilingual("黑格尔现象学中的 Anerkennung 与自我意识")
    assert "anerkennung" in tokens
    assert "现象" in tokens
    assert "自我" in tokens


def test_chinese_filename_pdf_stream_200_and_206(client: TestClient, tmp_path: Path):
    pdf_path = _create_scholarly_pdf(tmp_path / "纯粹理性批判_测试样本.pdf", page_count=12)
    imp = client.post(
        "/api/v1/books/import", json={"abs_path": str(pdf_path), "profile": "article"}
    )
    assert imp.status_code == 200
    book_id = imp.json()["book_id"]

    # 无 Range 头：返回 200 且 Content-Disposition 为纯 ASCII（RFC 5987）
    resp_full = client.get(f"/api/v1/books/{book_id}/pdf")
    assert resp_full.status_code == 200
    cd = resp_full.headers["content-disposition"]
    assert "filename*=UTF-8''" in cd
    cd.encode("latin-1")

    # 带 Range 头：返回 206 Partial Content
    resp_range = client.get(
        f"/api/v1/books/{book_id}/pdf", headers={"Range": "bytes=0-511"}
    )
    assert resp_range.status_code == 206
    assert len(resp_range.content) == 512


def test_monograph_batching_and_readonly_assets_integration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from app.ingest.chunker import build_monograph_batches
    from app.schemas.bookpack import EvidenceTier, PageData, PagesDocument, TocDocument, TocNode
    from app.schemas.prelude import GlossaryEntry
    from app.storage.assets_readonly import ReadonlyAssetsGateway

    # 1. 短小多章节（12 节，每节 1 页）应被合批成 <= 3 批
    toc_nodes = [
        TocNode(node_id=f"ch-{i:02d}", title=f"短节 {i}", level=1, start_page=i, end_page=i)
        for i in range(1, 13)
    ]
    pages = [
        PageData(
            page_num=i,
            page_label=str(i),
            width_pt=595.0,
            height_pt=842.0,
            text=f"第 {i} 页探讨先验统觉（transzendentale Apperzeption）与 AA 3, 108。",
            blocks=[],
        )
        for i in range(1, 13)
    ]
    batches = build_monograph_batches(
        TocDocument(nodes=toc_nodes),
        PagesDocument(page_count=12, pages=pages),
        max_chapters_per_batch=6,
    )
    assert len(batches) <= 3
    covered_ids = [n.node_id for b in batches for n in b.chapter_nodes]
    assert len(covered_ids) == 12

    # 2. 构造只读外部工具书 fixtures（术语记忆 + 批判版 + 词典）
    term_dir = tmp_path / "terms"
    term_dir.mkdir()
    (term_dir / "德语术语长期翻译记忆.md").write_text(
        "- `Erscheinung`：显象；区别于物自体。\n"
        "- `transzendentale Apperzeption`：先验统觉；意识的本源综合统一。\n",
        encoding="utf-8",
    )

    lib_root = tmp_path / "lib"
    data_dir = lib_root / "00_检索数据"
    (data_dir / "critical_editions").mkdir(parents=True)
    (data_dir / "lexicons").mkdir(parents=True)
    aa3_rel = "AA_03.md"
    aa3_txt = "B139 Der oberste Grundsatz der Möglichkeit aller Anschauung in Beziehung auf den Verstand..."
    (lib_root / aa3_rel).write_text(aa3_txt, encoding="utf-8")
    (data_dir / "critical_editions" / "kant_aa.json").write_text(
        json.dumps(
            {
                "edition_id": "kant_aa",
                "sigla": "AA",
                "title": "Kant AA",
                "volumes": [
                    {
                        "volume_key": "AA 3",
                        "rel_path": aa3_rel,
                        "pages": {"108": [0, len(aa3_txt.encode("utf-8"))]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (data_dir / "lexicons" / "kant_lex.json").write_text(
        json.dumps(
            {
                "lexicon_id": "kant_lex",
                "title": "Kant-Lexikon",
                "book_id": "999",
                "entries": [
                    {"headword": "Apperzeption", "norm": "apperzeption", "start_page": 12, "end_page": 13}
                ],
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setenv("SCHOLIUM_LIBRARY_DATA_DIR", str(data_dir))
    monkeypatch.setenv("SCHOLIUM_TERM_BANK_DIR", str(term_dir))
    monkeypatch.setenv("SCHOLIUM_FTS_DB_PATH", str(tmp_path / "missing_fts.sqlite3"))
    get_settings.cache_clear()
    assets = ReadonlyAssetsGateway(get_settings())

    term_hits = assets.lookup_term_bank("Erscheinung 和先验统觉")
    assert any(h["standard_zh"] == "显象" for h in term_hits)
    crit = assets.lookup_critical_edition("AA III, 108")
    assert crit is not None and "Der oberste Grundsatz" in crit["excerpt"]
    lex = assets.lookup_lexicon(["apperzeption"])
    assert lex and lex[0]["headword"] == "Apperzeption"

    # 3. 校验 L3.5 本地工具书注入 ContextAssembler
    from app.schemas.bookpack import StructureMap

    assembled = assemble_qa_context(
        book_title="测试",
        pages_doc=PagesDocument(page_count=12, pages=pages),
        structure_map=StructureMap(book_id="test", book_summary="测试"),
        chapter_briefs=[],
        glossary=[
            GlossaryEntry(
                id="t1",
                original_term="Erscheinung",
                standard_zh="显象",
                book_specific_sense="显象",
                first_page=1,
                evidence_tier=EvidenceTier.TERM_BANK,
            )
        ],
        question="如何理解 AA 3, 108 处的 transzendentale Apperzeption？",
        page_num=1,
        assets=assets,
    )
    assert any("L3.5 本地工具书实查" in s for s in assembled.manifest.layers_summary)
    assert "L3.5 本地馆藏术语与工具书实查" in assembled.system_prompt
    get_settings.cache_clear()


def test_heuristic_chinese_toc_and_reparse_preserves_workspace(
    client: TestClient, tmp_path: Path
):
    from app.ingest.pdf_extractor import _decode_pdf_font_name

    # 验证 CNKI GBK 乱码字体名还原
    assert _decode_pdf_font_name("ABCDEF+ºÚÌå") == "黑体"
    assert _decode_pdf_font_name("ËÎÌå") == "宋体"

    # 构造无内置书签、11pt 正文 + 12pt 粗体（1.09 倍）中文大节标题的论文 PDF
    pdf_path = tmp_path / "cn_paper_no_outline.pdf"
    doc = pymupdf.open()
    sections = [
        (1, "一  诸能力还原为灵魂的基本力"),
        (3, "二  统觉的统一性及内在于主体中的目的论"),
        (5, "三  心理学诸基本概念的论证问题"),
        (7, "四  绝对自我的建构"),
        (9, "五  实存的诸种同等源初的要素的整体性"),
    ]
    sec_by_page = {pg: title for pg, title in sections}
    for idx in range(1, 11):
        page = doc.new_page(width=595, height=842)
        if idx == 1:
            page.insert_text((72, 90), "论主体性的统一", fontsize=18, fontname="china-ss")
        if idx in sec_by_page:
            page.insert_text(
                (72, 130), sec_by_page[idx], fontsize=12, fontname="china-s"
            )
        page.insert_textbox(
            pymupdf.Rect(72, 165, 520, 700),
            "康德与先验统觉的论证讨论。" * 24,
            fontsize=11,
            fontname="china-ss",
        )
    doc.save(str(pdf_path))
    doc.close()

    orig_sha = _sha256(pdf_path)
    orig_mtime = pdf_path.stat().st_mtime_ns

    imp = client.post(
        "/api/v1/books/import", json={"abs_path": str(pdf_path), "profile": "article"}
    )
    assert imp.status_code == 200
    book_id = imp.json()["book_id"]

    # 先写入一条高亮和线程，验证 reparse-toc 绝不会抹掉工作区状态
    hl = client.post(
        f"/api/v1/books/{book_id}/highlights",
        json={"page_num": 3, "text": "统觉的统一性", "rects": [], "note": "重要"},
    )
    assert hl.status_code == 200
    th = client.post(f"/api/v1/books/{book_id}/threads", json={"title": "保留测试"})
    assert th.status_code == 200

    # 执行重解析目录
    reparse = client.post(f"/api/v1/books/{book_id}/reparse-toc")
    assert reparse.status_code == 200
    toc_nodes = reparse.json()["nodes"]
    titles = [n["title"] for n in toc_nodes]
    for _, sec_title in sections:
        expected_norm = " ".join(sec_title.split())
        assert expected_norm in titles

    # 验证原 PDF、高亮与线程完好无损
    assert _sha256(pdf_path) == orig_sha
    assert pdf_path.stat().st_mtime_ns == orig_mtime
    assert len(client.get(f"/api/v1/books/{book_id}/highlights").json()) == 1
    assert client.get(f"/api/v1/books/{book_id}/threads").json()[0]["title"] == "保留测试"


def test_ai_config_masking_test_endpoint_and_schema(client: TestClient):
    # 1. 保存带真实 API Key 的配置 -> 返回脱敏串
    save_resp = client.post(
        "/api/v1/ai/config",
        json={
            "qa_provider": "deepseek",
            "qa_model": "deepseek-chat",
            "deepseek_api_key": "sk-secret-1234567890",
            "allow_bookpack_tools": True,
            "allow_library_mcp": False,
        },
    )
    assert save_resp.status_code == 200
    cfg_masked = save_resp.json()["config"]
    assert "••••" in cfg_masked["deepseek_api_key"]
    assert cfg_masked["deepseek_api_key"] != "sk-secret-1234567890"
    assert cfg_masked["allow_library_mcp"] is False

    # 2. 用脱敏占位串再次保存 -> 底层真实 Key 不被覆盖
    from app.storage.runtime_config import RuntimeConfigStore

    save_again = client.post(
        "/api/v1/ai/config",
        json={"deepseek_api_key": cfg_masked["deepseek_api_key"], "qa_mode": "agent"},
    )
    assert save_again.status_code == 200
    unmasked = RuntimeConfigStore(get_settings()).load()
    assert unmasked.deepseek_api_key == "sk-secret-1234567890"
    assert unmasked.qa_mode == "agent"

    # 3. GET /ai/config 与 /schema
    get_cfg = client.get("/api/v1/ai/config").json()
    assert len(get_cfg["cloud_presets"]) >= 5
    schema = client.get("/api/v1/schema").json()
    paths = {ep["path"] for ep in schema["endpoints"]}
    assert "/api/v1/books/{book_id}/reparse-toc" in paths
    assert "/api/v1/ai/test" in paths

    # 4. POST /ai/test (在 mock 测试环境下应返回 ok=True)
    test_resp = client.post(
        "/api/v1/ai/test", json={"provider": "mock", "model": "mock-scholar"}
    )
    assert test_resp.status_code == 200
    assert test_resp.json()["ok"] is True


def test_agy_stream_event_parser_and_mcp_stdio_handshake():
    import subprocess
    import sys

    from app.llm.agy_cli import parse_agy_stream_event

    emitted: list[str] = []
    ev_init = {
        "event": "init",
        "conversation_id": "conv-1234",
        "init": {"model": "gemini-4-hydrogen-medium"},
    }
    ev_tool_start = {
        "event": "step_update",
        "step_update": {
            "step_index": 5,
            "state": "ACTIVE",
            "step_type": "tool",
            "tool_name": "call_mcp_tool",
            "tool_info": {
                "name": "call_mcp_tool",
                "parameters": {
                    "ServerName": "xingcong_library",
                    "ToolName": "library_stats",
                    "Arguments": {},
                },
            },
        },
    }
    ev_tool_done = {
        "event": "step_update",
        "step_update": {
            "step_index": 5,
            "state": "DONE",
            "step_type": "tool",
            "tool_name": "call_mcp_tool",
            "duration_seconds": 0.49,
            "tool_info": {"name": "call_mcp_tool", "parameters": {}, "output": "{\"total\":2051}"},
        },
    }
    ev_resp = {
        "event": "step_update",
        "step_update": {
            "step_index": 6,
            "state": "ACTIVE",
            "step_type": "agent_response",
            "text_delta": "共计 2051 份。",
        },
    }
    ev_res = {
        "event": "result",
        "result": {
            "conversation_id": "conv-1234",
            "status": "SUCCESS",
            "response": "共计 2051 份。",
            "usage": {
                "input_tokens": 1000,
                "output_tokens": 20,
                "total_tokens": 1020,
                "thinking_tokens": 88,
                "cache_read_tokens": 600,
            },
        },
    }

    c_init = parse_agy_stream_event(ev_init, emitted)
    assert c_init[0].event_type == "session" and c_init[0].conversation_id == "conv-1234"
    c_ts = parse_agy_stream_event(ev_tool_start, emitted)
    assert c_ts[0].event_type == "tool_start" and c_ts[0].tool_name == "xingcong_library.library_stats"
    c_td = parse_agy_stream_event(ev_tool_done, emitted)
    assert c_td[0].event_type == "tool_done" and c_td[0].duration_seconds == 0.49
    c_resp = parse_agy_stream_event(ev_resp, emitted)
    assert c_resp[0].event_type == "delta" and c_resp[0].delta == "共计 2051 份。"
    c_res = parse_agy_stream_event(ev_res, emitted)
    assert len(c_res) == 1 and c_res[0].done is True and c_res[0].thinking_tokens == 88

    # 测试 scholium_mcp.py JSON-RPC initialize & tools/list
    mcp_script = Path(__file__).resolve().parents[2] / "scholium_mcp.py"
    req_lines = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
        ]
    ) + "\n"
    proc = subprocess.run(
        [sys.executable, str(mcp_script)],
        input=req_lines,
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert proc.returncode == 0
    out_lines = [json.loads(line) for line in proc.stdout.strip().splitlines() if line.strip()]
    assert len(out_lines) == 2
    assert out_lines[0]["result"]["serverInfo"]["name"] == "scholium"
    tool_names = {t["name"] for t in out_lines[1]["result"]["tools"]}
    assert {"scholium_health", "scholium_list_books", "scholium_reparse_toc", "scholium_query_local_assets"} <= tool_names


def test_harness_model_catalog_and_effort_mapping(client: TestClient):
    from app.storage.runtime_config import resolve_cli_model_and_effort

    # Retired providers cannot be re-enabled through the settings endpoint.
    assert client.post("/api/v1/ai/config", json={"qa_provider": "agy_cli"}).status_code == 422
    assert client.post("/api/v1/ai/config", json={"prelude_provider": "agy_cli"}).status_code == 422
    assert resolve_cli_model_and_effort("claude_cli", "sonnet", "max") == ("sonnet", "max")
    assert resolve_cli_model_and_effort("codex_cli", "gpt-6.1-sol", "xhigh") == (
        "gpt-6.1-sol",
        "xhigh",
    )

    # GET /ai/config 返回 harness_catalog 且 POST /ai/config 持久化 qa_effort
    save_resp = client.post(
        "/api/v1/ai/config",
        json={"qa_provider": "claude_cli", "qa_model": "sonnet", "qa_effort": "high"},
    )
    assert save_resp.status_code == 200
    assert save_resp.json()["config"]["qa_effort"] == "high"

    get_cfg = client.get("/api/v1/ai/config").json()
    assert get_cfg["config"]["qa_effort"] == "high"
    assert "agy_cli" not in json.dumps(get_cfg)
    assert "claude_cli" in get_cfg["harness_catalog"]
    assert "codex_cli" in get_cfg["harness_catalog"]

    # POST /ai/test 接受 effort 字段
    t_resp = client.post(
        "/api/v1/ai/test",
        json={"provider": "mock", "model": "mock-scholar", "effort": "high"},
    )
    assert t_resp.status_code == 200
    assert t_resp.json()["ok"] is True


def test_quote_matching_keeps_source_boundaries():
    from app.citation_text import fold_text, locate_quote
    from app.schemas.bookpack import PageBlock, PageData, PagesDocument

    assert fold_text("of\u00adﬁce ﬂow ﬃ ﬄ ﬀ ﬅ ﬆ") == "office flow ffi ffl ff st st"
    assert fold_text("self-consciousness 12-\n13") == "self-consciousness 12- 13"

    blocks = [
        PageBlock(block_id=str(i), text=text, bbox=box)
        for i, (text, box) in enumerate([
            ("self-consciousness and trans-", [0.1, 0.1, 0.4, 0.2]),
            ("cendental oﬃce", [0.1, 0.21, 0.4, 0.3]),
            ("ﬁle GW 90", [0.1, 0.31, 0.4, 0.4]),
            ("right column", [0.6, 0.1, 0.9, 0.2]),
        ])
    ]
    page = PageData(page_num=1, page_label="1", width_pt=595, height_pt=842,
                    text="\n\n".join(b.text for b in blocks), blocks=blocks)
    assert locate_quote(page, "selfconsciousness") is None
    assert locate_quote(page, "GW 9") is None
    assert locate_quote(page, "90 right") is None
    _, refs = verify_qa_citations(
        "「transcendental office file」[[p:1]]「office file」[[p:1]]「office file」[[p:1]]",
        PagesDocument(page_count=1, pages=[page]),
    )
    assert [r.bbox for r in refs] == [blocks[0].bbox, blocks[1].bbox]
    assert blocks[1].text == "cendental oﬃce"


def test_cross_page_citations_require_continuity_and_both_pages():
    from app.citation_text import fold_text, split_quote
    from app.pipelines.verifier import extract_and_merge_citations
    from app.schemas.bookpack import PageBlock, PageData, PagesDocument
    from app.schemas.prelude import CitationEntry

    def make_page(n, text):
        blocks = [
            PageBlock(block_id=f"{n}-{i}", kind=kind, text=content, bbox=[0, 0, 1, 1])
            for i, (kind, content) in enumerate([
                ("header_footer", "页眉"), ("paragraph", text),
                ("footnote", "脚注"), ("header_footer", "页脚"),
            ])
        ]
        return PageData(page_num=n, page_label=str(n), width_pt=595, height_pt=842,
                        text=text, blocks=blocks)

    assert fold_text("知 性\n与 pure reason 的关系") == "知性与pure reason的关系"
    assert split_quote("transcen-", "dental idealism", "transcendental idealism") == (
        "transcen-", "dental idealism")
    assert split_quote("GW", "90", "GW 9") is None
    assert split_quote("前段还有正文", "后段", "前段后段") is None
    doc = PagesDocument(page_count=3, pages=[
        make_page(1, "知性与 Reason"), make_page(2, "的关系，见 KrV"), make_page(3, "B139。")])
    term = "知性与Reason的关系"
    answer = f"「{term}」[[p:1]]"
    for allowed in ({1}, {2}, {1, 3}):
        _, refs = verify_qa_citations(answer, doc, allowed)
        assert not refs[0].verified and refs[0].segments is None
    _, refs = verify_qa_citations(answer, doc, {1, 2})
    assert refs[0].verified and refs[0].segments == ("知性与Reason", "的关系")
    entries = extract_and_merge_citations([
        CitationEntry(raw_ref=term, mentioned_pages=[1, 2]),
        CitationEntry(raw_ref="未找到有效页码", mentioned_pages=[0, 999]),
    ], doc)
    by_name = {c.raw_ref: c for c in entries}
    assert by_name["未找到有效页码"].mentioned_pages == []
    assert by_name[term].mentioned_pages == [1]
    assert by_name[term].page_segments[1] == refs[0].segments
    assert by_name["KrV B139"].page_segments[2] == ("KrV", "B139")


def test_history_index_reuse_recovery_and_scope(client, tmp_path, monkeypatch):
    from app.pipelines import citation_index
    from app.storage.pack_store import atomic_write_json

    pdf = _create_scholarly_pdf(tmp_path / "archive.pdf")
    book_id = client.post("/api/v1/books/import", json={"abs_path": str(pdf)}).json()["book_id"]
    base = f"/api/v1/books/{book_id}"
    store = PackStore(get_settings())
    root = store.pack_dir(book_id)
    source = root / "workspace/threads.json"
    citations = root / "prelude/citations.json"
    stamp = "2025-01-01T00:00:00Z"
    old = {"message_id": "a", "role": "assistant", "created_at": stamp,
           "content": "「GW 9」[页 7]，另见「KrV B139」[[p:1]]。",
           "citations": [{"page_num": 7, "verified": True}, {"page_num": 1, "verified": False}]}
    messages = [old, {**old, "message_id": "b", "citation_pages": [1]},
                {**old, "message_id": "c", "content": "仅有下方页码",
                 "citations": [{"page_num": 7, "verified": True, "snippet": "invented"}]}]
    threads = [{"thread_id": "t", "title": "历史", "created_at": stamp,
                "updated_at": stamp, "messages": messages}]
    atomic_write_json(source, threads)
    atomic_write_json(citations, [{"id": "c0", "raw_ref": "GW 9", "mentioned_pages": [7],
                                  "local_status": "matched_local", "local_locator": {"key": "old"},
                                  "evidence_tier": "local_library"}])
    original = (_sha256(source), _sha256(citations))
    endpoint = base + "/citations/reverify"
    checked = client.post(endpoint).json()
    assert checked == {"prelude": 1, "qa": 5, "unverified": 2}
    assert original == (_sha256(source), _sha256(citations))
    cache = root / "workspace/qa_locations.json"
    mtime = cache.stat().st_mtime_ns
    # A warm read must neither parse pages.json nor rewrite the cache.
    with monkeypatch.context() as patch:
        patch.setattr(PackStore, "get_pages", lambda *_: pytest.fail("cold read"))
        entry = client.get(base + "/prelude").json()["citations"][0]
        assert entry["local_locator"] == {"key": "old"} and entry["page_bboxes"]["7"]
        saved = client.get(base + "/threads").json()[0]["messages"]
        assert saved[0]["content"] == old["content"]
        assert [c["verified"] for c in saved[0]["citations"]] == [True, False]
        assert [c["verified"] for c in saved[1]["citations"]] == [False, True]
        assert saved[2]["citations"][0]["phrase"] is None
    assert cache.stat().st_mtime_ns == mtime
    cache.write_text("{broken", encoding="utf-8")
    assert client.get(base + "/threads").json()[0]["messages"] == saved
    assert json.loads(cache.read_text())["version"] == citation_index.VERSION
    monkeypatch.setattr(citation_index, "VERSION", citation_index.VERSION + 1)
    client.get(base + "/threads").raise_for_status()
    assert json.loads(cache.read_text())["version"] == citation_index.VERSION
    messages[0]["content"] = "「GW 90」[[p:7]]"
    atomic_write_json(source, threads)
    changed = client.get(base + "/threads").json()[0]["messages"]
    assert not changed[0]["citations"][0]["verified"]
    assert changed[1:] == saved[1:]
    pages = store.get_pages(book_id)
    pages.pages[6].text = pages.pages[6].text.replace("GW 9", "GW 90")
    for block in pages.pages[6].blocks:
        block.text = block.text.replace("GW 9", "GW 90")
    store.save_pages(book_id, pages)
    assert client.get(base + "/threads").json()[0]["messages"][0]["citations"][0]["verified"]
    assert not client.get(base + "/prelude").json()["citations"][0]["page_bboxes"]
    client.delete(base + "/threads/t").raise_for_status()
    assert not cache.exists()
    assert client.get(base + "/threads").json() == []


def test_page_health_detects_damage_and_version_drift(client, tmp_path):
    from app.storage.pack_store import atomic_write_json

    path = _create_scholarly_pdf(tmp_path / "versions.pdf")
    bid = client.post("/api/v1/books/import", json={"abs_path": str(path)}).json()["book_id"]
    base = f"/api/v1/books/{bid}"
    store = PackStore(get_settings())
    page_file = store.pack_dir(bid) / "primary/pages.json"
    pristine = json.loads(page_file.read_bytes())

    def health():
        result = client.get(base + "/text-health")
        result.raise_for_status()
        return result.json()

    assert health()["status"] == "ok"
    for field, value, status in [
        ("source_sha256", "0" * 64, "stale"),
        ("extractor_version", 0, "stale"),
        ("payload_sha256", "0" * 64, "corrupt"),
        ("pages", pristine["pages"][:-1], "corrupt"),
    ]:
        atomic_write_json(page_file, {**pristine, field: value})
        assert health()["status"] == status
        assert client.get(base + "/pages/1").status_code == 409
    legacy = {k: pristine[k] for k in ("doc_slot", "page_count", "pages")}
    atomic_write_json(page_file, legacy)
    assert health()["status"] == "legacy"
    assert client.get(base + "/pages/1").status_code == 200
    legacy["pages"][0]["blocks"][0]["bbox"] = [0.9, 0, 0.3, 0.8]
    atomic_write_json(page_file, legacy)
    assert health()["status"] == "corrupt"
    assert client.post(base + "/repair-text").json()["pages"] == 12
    assert health()["status"] == "ok"
    assert json.loads(page_file.read_bytes())["payload_sha256"] == pristine["payload_sha256"]


def test_page_repair_rejects_wrong_pdf_and_staging_failure(client, tmp_path, monkeypatch):
    from app.pipelines.citation_index import CitationIndex

    path = _create_scholarly_pdf(tmp_path / "identity.pdf")
    bid = client.post("/api/v1/books/import", json={"abs_path": str(path)}).json()["book_id"]
    base = f"/api/v1/books/{bid}"
    store = PackStore(get_settings())
    root = store.pack_dir(bid)
    pages = root / "primary/pages.json"
    client.post(base + "/citations/reverify").raise_for_status()
    pages.write_text("broken page file", encoding="utf-8")
    watched = [pages, root / "manifest.json", root / "workspace/prelude_locations.json",
               root / "workspace/qa_locations.json", root / "primary/toc.json"]
    before = [_sha256(p) for p in watched]
    original = path.read_bytes()
    path.rename(tmp_path / "detached.pdf")
    assert not client.get(base + "/text-health").json()["can_repair"]
    assert client.post(base + "/repair-text").status_code == 409
    path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
    state = client.get(base + "/text-health").json()
    assert not state["can_repair"] and "指纹" in state["source_error"]
    assert client.post(base + "/repair-text").status_code == 409
    assert client.post(base + "/reparse-toc").status_code == 409
    assert [_sha256(p) for p in watched] == before
    path.write_bytes(original)

    def interrupt(*args):
        raise OSError("simulated storage failure")

    with monkeypatch.context() as patch:
        patch.setattr(CitationIndex, "history", interrupt)
        assert client.post(base + "/repair-text").status_code == 500
    assert [_sha256(p) for p in watched] == before
    assert not list(root.glob(".repair-*"))
    client.post(base + "/repair-text").raise_for_status()
    assert path.read_bytes() == original
    assert client.get(base + "/text-health").json()["status"] == "ok"


def test_library_health_batch_guards_and_retry(client, tmp_path, monkeypatch):
    from app.routers import library_health

    url = "/api/v1/library/health"
    store = PackStore(get_settings())

    def run(action, run_id="", ids=None):
        response = client.post(url, json={"action": action, "run_id": run_id, "book_ids": ids or []})
        assert response.status_code == 202
        # TestClient waits for the response background task to finish.
        final = client.get(url).json()
        assert not final["running"] and final["done"] == final["total"]
        return final

    assert run("scan")["total"] == 0
    files = {}
    for name in ("first", "second", "third", "healthy", "detached"):
        pdf = _create_scholarly_pdf(tmp_path / f"{name}.pdf")
        result = client.post("/api/v1/books/import", json={"abs_path": str(pdf), "title_override": name})
        bid = result.json()["book_id"]
        pages = store.pack_dir(bid) / "primary/pages.json"
        files[name] = (bid, pdf, pages)
        if name == "detached":
            pdf.rename(tmp_path / "elsewhere.pdf")
        elif name != "healthy":
            pages.write_text("bad", encoding="utf-8")
    watched = [p for _, _, p in files.values()]
    before = [_sha256(p) for p in watched]
    snapshot = run("scan")
    assert snapshot["total"] == 5
    assert before == [_sha256(p) for p in watched]
    rows = {r["title"]: r for r in snapshot["rows"]}
    assert rows["detached"]["issue"] == "pdf_missing" and rows["detached"]["state"] == "blocked"
    assert rows["healthy"]["issue"] == "ok" and not rows["healthy"]["eligible"]
    assert sum(r["eligible"] for r in rows.values()) == 3
    key = snapshot["run_id"]
    first, second, third = [files[n][0] for n in ("first", "second", "third")]
    for ids in ([], [files["healthy"][0]], [first, files["detached"][0]], ["invalid"]):
        assert client.post(url, json={"action": "repair", "book_ids": ids, "run_id": key}).status_code == 409
    assert before == [_sha256(p) for p in watched]
    original = library_health.repair_pages
    calls = []

    def repair(store, book_id):
        calls.append(book_id)
        if book_id == first and calls.count(first) == 1:
            raise OSError("busy")
        return original(store, book_id)

    monkeypatch.setattr(library_health, "repair_pages", repair)
    result = run("repair", key, [first, second, first])
    assert result["total"] == 2 and sorted(calls) == sorted([first, second])
    indexed = {r["book_id"]: r for r in result["rows"]}
    assert indexed[first]["state"] == "failed"
    assert indexed[second]["state"] == "repaired" and indexed[second]["report"]["pages"] == 12
    assert files["third"][2].read_text() == "bad"
    assert client.post(url, json={"action": "retry", "run_id": key}).status_code == 409
    assert client.post(url, json={"action": "retry", "run_id": result["run_id"],
                                  "book_ids": [second]}).status_code == 409
    retry = run("retry", result["run_id"])
    assert retry["total"] == 1 and calls.count(first) == 2 and calls.count(second) == 1
    # Change the PDF after scanning. A fresh preflight must block the write.
    path = files["third"][1]
    path.write_bytes(path.read_bytes() + b"\n")
    final = run("repair", retry["run_id"], [third])
    assert next(r for r in final["rows"] if r["book_id"] == third)["issue"] == "pdf_changed"
    assert third not in calls and files["third"][2].read_text() == "bad"


def test_library_scan_failure_isolation_and_concurrency(client, tmp_path):
    from fastapi import BackgroundTasks, HTTPException
    from app.routers.library_health import Command, LibraryHealth

    store = PackStore(get_settings())
    broken = store.pack_dir("bad-manifest")
    broken.mkdir()
    (broken / "manifest.json").write_text("{")
    pdf = _create_scholarly_pdf(tmp_path / "ok.pdf")
    book_id = client.post("/api/v1/books/import", json={"abs_path": str(pdf)}).json()["book_id"]
    url = "/api/v1/library/health"
    client.post(url, json={"action": "scan"}).raise_for_status()
    result = client.get(url).json()
    states = {row["book_id"]: row["state"] for row in result["rows"]}
    assert states == {"bad-manifest": "failed", book_id: "checked"}
    pending = BackgroundTasks()
    queue = LibraryHealth()
    assert queue.start(store, Command(action="scan"), pending).running
    with pytest.raises(HTTPException) as error:
        queue.start(store, Command(action="scan"), pending)
    assert error.value.status_code == 409


def test_durable_pause_request_and_restart(client, tmp_path):
    import asyncio
    from fastapi import BackgroundTasks, HTTPException
    from app.routers.library_health import Command, LibraryHealth

    pdf = _create_scholarly_pdf(tmp_path / "pause.pdf")
    client.post("/api/v1/books/import", json={"abs_path": str(pdf)}).raise_for_status()
    store = PackStore(get_settings())
    original = LibraryHealth()
    tasks = BackgroundTasks()
    scan = original.start(store, Command(action="scan"), tasks)
    original.start(store, Command(action="pause", run_id=scan.run_id), tasks)
    # Process lost immediately after the pause response, before its worker ran.
    queue = LibraryHealth()
    assert not queue.restore(store)
    snapshot = queue.read(store)
    assert snapshot.paused and not snapshot.running and snapshot.done == 0
    assert snapshot.run_id == scan.run_id
    for command in [Command(action="scan"), Command(action="resume", run_id="stale")]:
        with pytest.raises(HTTPException) as conflict:
            queue.start(store, command, BackgroundTasks())
        assert conflict.value.status_code == 409
    work = BackgroundTasks()
    queue.start(store, Command(action="resume", run_id=scan.run_id), work)
    asyncio.run(work())
    restarted = LibraryHealth()
    assert not restarted.restore(store)
    final = restarted.read(store)
    assert final.done == final.total == 1 and final.run_id == scan.run_id
    assert not final.paused and not final.running


def test_health_report_escaping_and_ownership(client, tmp_path):
    import csv
    import io
    from app.storage.health_journal import maintenance_owner

    url = "/api/v1/library/health"
    with maintenance_owner(PackStore(get_settings()).root) as owner:
        assert not owner
    pdf = _create_scholarly_pdf(tmp_path / "report.pdf")
    title = '=1+2, "中文"'
    client.post("/api/v1/books/import", json={"abs_path": str(pdf), "title_override": title}).raise_for_status()
    run_id = client.post(url, json={"action": "scan"}).json()["run_id"]
    assert client.get(url + "/report?run_id=stale").status_code == 409
    csv_report = client.get(url + "/report", params={"run_id": run_id})
    assert csv_report.content.startswith(b"\xef\xbb\xbf")
    data = list(csv.DictReader(io.StringIO(csv_report.content.decode("utf-8-sig"))))
    assert data[0]["书名"] == "'" + title
    assert data[0]["最初检查结果"] == data[0]["当前结果"] == "正常"
    report = client.get(url + "/report", params={"format": "json", "run_id": run_id})
    assert report.json()["rows"][0]["title"] == title
    assert "source_sha256" not in report.text and str(tmp_path) not in report.text
    assert "attachment" in report.headers["content-disposition"]


def test_journal_commit_error_stops_next_book(client, tmp_path, monkeypatch):
    from app.storage.health_journal import HealthJournal
    from app.routers import library_health

    url = "/api/v1/library/health"
    for i in range(2):
        pdf = _create_scholarly_pdf(tmp_path / f"checkpoint{i}.pdf", 12 + i)
        client.post("/api/v1/books/import", json={"abs_path": str(pdf)}).raise_for_status()
    save = HealthJournal.save
    visited = []
    process = library_health._process

    def fail_commit(self, metadata, **kw):
        if json.loads(metadata)["done"] == 1:
            raise OSError("disk full")
        save(self, metadata, **kw)

    def record(store, row):
        visited.append(row.book_id)
        process(store, row)

    monkeypatch.setattr(library_health, "_process", record)
    with monkeypatch.context() as patch:
        patch.setattr(HealthJournal, "save", fail_commit)
        run = client.post(url, json={"action": "scan"}).json()
    suspended = client.get(url).json()
    assert suspended["paused"] and suspended["error"] and len(visited) == 1
    client.post(url, json={"action": "resume", "run_id": run["run_id"]}).raise_for_status()
    assert client.get(url).json()["done"] == 2
    assert len(set(visited)) == 2


def test_health_history_trends_alerts_and_export(client, tmp_path):
    from app.routers.library_health import LibraryHealth

    store = PackStore(get_settings())
    url = "/api/v1/library/health"
    def add(title, count):
        pdf = _create_scholarly_pdf(tmp_path / f"{title}.pdf", count)
        bid = client.post("/api/v1/books/import", json={"abs_path": str(pdf)}).json()["book_id"]
        return store.pack_dir(bid)
    def scan():
        response = client.post(url, json={"action": "scan"})
        response.raise_for_status()
        return response.json()["run_id"]
    def dashboard():
        return client.get(url + "/history").json()

    a, b = add("alpha", 12), add("beta", 13)
    before = _sha256(a / "workspace/reading_state.json")
    first = scan()
    assert dashboard()["unread"] == 0
    pages = a / "primary/pages.json"
    original = pages.read_bytes()
    pages.write_text("{broken")
    b.rename(tmp_path / "outside")
    add("gamma", 14)
    second = scan()
    current = dashboard()
    assert current["unread"] == 1
    assert current["scans"][0]["comparison"] == {
        "baseline": first, "added": 1, "removed": 1, "new_issues": 1, "resolved": 0, "changed": 0,
    }
    assert client.get(f"{url}/history/{second}").json()["alert_ids"] == [a.stem]
    assert client.get(f"{url}/history/{first}/report?format=json").json()["run_id"] == first
    assert client.get(f"{url}/history/{first}/report?format=csv").content.startswith(b"\xef\xbb\xbf")
    client.post(f"{url}/history/{second}/acknowledge").raise_for_status()
    scan()
    assert dashboard()["unread"] == 0
    pages.write_bytes(original)
    scan()
    assert dashboard()["scans"][0]["comparison"]["resolved"] == 1
    assert dashboard()["total"] == 4
    assert client.get(url + "/history?offset=3&limit=1").json()["history"][0]["run_id"] == first
    assert client.get(url + "/history/unknown").status_code == 404
    assert not LibraryHealth().restore(store)
    assert dashboard()["total"] == 4
    assert not client.get(f"{url}/history/{second}").json()["unread"]
    assert _sha256(a / "workspace/reading_state.json") == before


def test_schedule_catchup_and_pause(client, tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from fastapi import BackgroundTasks
    from app.routers import library_health as h

    now = datetime(2026, 12, 14, 8, 0, tzinfo=h.SHANGHAI)
    monkeypatch.setattr(h, "schedule_time", lambda: now)
    store = PackStore(get_settings())
    url = "/api/v1/library/health"
    assert client.get(url + "/history").json()["plan"]["frequency"] == "off"
    assert client.put(url + "/schedule", json={"at": "26:00"}).status_code == 422
    weekly = {"frequency": "weekly", "weekday": 0, "at": "09:30"}
    assert client.put(url + "/schedule", json=weekly).json()["next_at"] == "2026-12-14T09:30:00+08:00"
    path = _create_scholarly_pdf(tmp_path / "scheduled.pdf")
    bid = client.post("/api/v1/books/import", json={"abs_path": str(path)}).json()["book_id"]
    pages = store.pack_dir(bid) / "primary/pages.json"
    pages.write_text("bad")
    queue = h.LibraryHealth()
    assert not queue.restore(store)
    queue.run_due(store)
    assert not queue.read(store).run_id
    now += timedelta(days=22)
    queue.run_due(store)
    snap = queue.read(store)
    assert snap.scheduled and snap.done == 1 and snap.rows[0].issue == "corrupt"
    assert queue.plan.next_at.isoformat() == "2027-01-11T09:30:00+08:00"
    assert pages.read_text() == "bad"
    restart = h.LibraryHealth()
    assert not restart.restore(store)
    restart.run_due(store)
    assert restart.read(store).run_id == snap.run_id
    assert client.get(url + "/history").json()["total"] == 1
    tasks = BackgroundTasks()
    scan = restart.start(store, h.Command(action="scan"), tasks)
    restart.start(store, h.Command(action="pause", run_id=scan.run_id), tasks)
    paused = h.LibraryHealth()
    assert not paused.restore(store)
    now += timedelta(days=14)
    paused.run_due(store)
    assert paused.read(store).paused and paused.read(store).run_id == scan.run_id
    paused.configure(store, h.Schedule(frequency="off"))
    assert paused.plan.next_at is None


def test_archive_migration_and_rollback(client, tmp_path, monkeypatch):
    import sqlite3
    from app.routers.library_health import LibraryHealth
    from app.storage import health_journal

    store = PackStore(get_settings())
    pdf = _create_scholarly_pdf(tmp_path / "snapshot.pdf")
    client.post("/api/v1/books/import", json={"abs_path": str(pdf)}).raise_for_status()
    url = "/api/v1/library/health"
    run_id = client.post(url, json={"action": "scan"}).json()["run_id"]
    journal = health_journal.HealthJournal(store.root)
    # Recreate the previous schema in this disposable fixture.
    with sqlite3.connect(journal.path) as db:
        db.execute("DROP TABLE history")
        db.execute("DROP TABLE schedule")
    for _ in range(2):
        assert not LibraryHealth().restore(store)
        assert journal.archive.dashboard(0, 10)["total"] == 1
        assert journal.archive.detail(run_id)["rows"][0]["issue"] == "ok"

    save = health_journal.archive

    def interrupt(db, meta):
        save(db, meta)
        if meta["done"] == 1:
            raise sqlite3.OperationalError("simulated failure before commit")

    with monkeypatch.context() as patch:
        patch.setattr(health_journal, "archive", interrupt)
        next_id = client.post(url, json={"action": "scan"}).json()["run_id"]
    assert journal.archive.detail(next_id) is None
    assert client.get(url).json()["paused"]
    client.post(url, json={"action": "resume", "run_id": next_id}).raise_for_status()
    assert journal.archive.dashboard(0, 10)["total"] == 2


def test_alert_lifecycle_scope_and_recurrence(client, tmp_path):
    import sqlite3
    from app.storage.health_journal import HealthJournal

    store = PackStore(get_settings())
    url = "/api/v1/library/health"
    def current():
        return client.get(url).json()
    def dashboard():
        return client.get(url + "/history").json()
    def run(action, ids=(), alert="", code=202):
        response = client.post(url, json={"action": action, "run_id": current()["run_id"],
                                          "alert_run_id": alert, "book_ids": ids})
        assert response.status_code == code, response.text
        return current()
    def notice(alert):
        return client.get(f"{url}/history/{alert}").json()

    ids = []
    for n in range(4):
        path = _create_scholarly_pdf(tmp_path / f"alert-{n}.pdf", 12 + n)
        ids.append(client.post("/api/v1/books/import", json={"abs_path": str(path)}).json()["book_id"])
    a, b, c, d = ids
    def pages(book):
        return store.pack_dir(book) / "primary/pages.json"
    original = pages(b).read_bytes()
    for bid in (a, b, c):
        pages(bid).write_text("broken")
    alert = run("scan")["run_id"]
    initial = notice(alert)
    assert set(initial["alert_ids"]) == {a, b, c}
    client.post(f"{url}/history/{alert}/acknowledge").raise_for_status()
    assert dashboard()["unread"] == 0 and dashboard()["pending_books"] == 3
    pages(d).write_text("another issue")
    run("scan")
    run("repair", [a, d], alert, 409)  # a valid book from another alert invalidates the request
    run("repair", [], alert, 409)
    run("repair", [a], "unknown", 404)
    assert pages(a).read_text() == "broken"
    fixed = run("repair", [a], alert)
    assert fixed["alert_run_id"] == alert and fixed["total"] == 1
    assert pages(b).read_text() == "broken" and pages(d).read_text() == "another issue"
    states = notice(alert)["alert_status"]
    assert states[a]["status"] == "resolved" and states[a]["last_run_id"] == fixed["run_id"]
    assert states[b]["status"] == "open"
    run("repair", [a], alert, 409)
    pages(b).write_bytes(original)
    before = pages(b).stat().st_mtime_ns
    store.pack_dir(c).rename(tmp_path / "removed")
    run("recheck", [b, c], alert)
    assert pages(b).stat().st_mtime_ns == before
    assert notice(alert)["alert_status"][c]["status"] == "removed"
    assert notice(alert)["alert_status"][b]["status"] == "resolved"
    assert notice(alert)["rows"] == initial["rows"]
    assert dashboard()["pending_books"] == 1
    pages(a).write_text("broken again")
    again = run("scan")["run_id"]
    assert notice(alert)["alert_status"][a]["status"] == "resolved"
    assert notice(again)["alert_status"][a]["status"] == "open"
    assert dashboard()["pending_books"] == 2
    # A pre-upgrade journal has only immutable snapshots and read receipts.
    journal = HealthJournal(store.root)
    with sqlite3.connect(journal.path) as db:
        db.execute("DROP TABLE alert_items")
    journal.archive.setup(None)
    assert notice(alert)["alert_status"][a]["status"] == "resolved"
    assert notice(again)["alert_status"][a]["status"] == "open"
    assert not notice(alert)["unread"] and dashboard()["pending_books"] == 2


def test_single_repair_resolves_notice_and_same_fault_can_recur(client, tmp_path):
    path = _create_scholarly_pdf(tmp_path / "reader-repair.pdf")
    bid = client.post("/api/v1/books/import", json={"abs_path": str(path)}).json()["book_id"]
    store = PackStore(get_settings())
    pages = store.pack_dir(bid) / "primary/pages.json"
    url = "/api/v1/library/health"
    pages.write_text("bad")
    first = client.post(url, json={"action": "scan"}).json()["run_id"]
    client.post(f"/api/v1/books/{bid}/repair-text").raise_for_status()
    assert client.get(url + "/history").json()["pending_books"] == 0
    assert client.get(f"{url}/history/{first}").json()["alert_status"][bid]["status"] == "resolved"
    pages.write_text("bad again")
    second = client.post(url, json={"action": "scan"}).json()["run_id"]
    assert client.get(f"{url}/history/{second}").json()["alert_ids"] == [bid]
    assert client.get(f"{url}/history/{first}").json()["alert_status"][bid]["status"] == "resolved"


def test_source_relink_exact_candidates_and_revalidation(client, tmp_path):
    url = "/api/v1/library/health"
    path = _create_scholarly_pdf(tmp_path / "original.pdf")
    bid = client.post("/api/v1/books/import", json={"abs_path": str(path)}).json()["book_id"]
    store = PackStore(get_settings())
    root = store.pack_dir(bid)
    manifest = root / "manifest.json"
    raw = json.loads(manifest.read_bytes())
    raw["custom_metadata"] = {"old": True}
    manifest.write_text(json.dumps(raw))
    folder = tmp_path / "新目录"
    nested = folder / "子目录"
    nested.mkdir(parents=True)
    moved = path.rename(nested / "改名 文件.PDF")
    source = moved.read_bytes()
    duplicate = folder / "copy.pdf"
    duplicate.write_bytes(source)
    (folder / "symlink.pdf").symlink_to(moved)
    path.write_bytes(source[:-1] + bytes([source[-1] ^ 1]))
    assert client.get(f"/api/v1/books/{bid}/pdf").status_code == 409
    checked = client.post(url, json={"action": "scan"}).json()["run_id"]
    target = {"run_id": checked, "alert_run_id": checked, "book_ids": [bid]}
    preview = url + "/relink/preview"
    wrong = client.post(preview, json={**target, "paths": [str(path)]}).json()
    assert wrong["hashed"] == 1 and wrong["results"][0]["same_name"]
    assert not wrong["results"][0]["options"]
    results = client.post(preview, json={**target, "paths": [str(folder)]}).json()
    assert len(results["results"][0]["options"]) == 1
    search = {**target, "paths": [str(folder), str(moved)], "recursive": True}
    match = client.post(preview, json=search).json()
    options = match["results"][0]["options"]
    assert {o["path"] for o in options} == {str(duplicate.resolve()), str(moved.resolve())}
    assert match["hashed"] == 2 and match["skipped"] == 1
    chosen = next(o for o in options if o["path"] == str(moved.resolve()))
    assert json.loads(manifest.read_bytes()) == raw
    forged = {**chosen, "path": str(path)}
    assert client.post(url, json={**target, "action": "relink", "links": {bid: forged}}).status_code == 409
    # A replacement after preview must be rejected even if file sizes match.
    moved.write_bytes(path.read_bytes())
    client.post(url, json={**target, "action": "relink", "links": {bid: chosen}}).raise_for_status()
    blocked = client.get(url).json()
    assert blocked["rows"][0]["state"] == "blocked"
    assert "错版" in blocked["rows"][0]["detail"]
    assert json.loads(manifest.read_bytes()) == raw
    moved.write_bytes(source)
    target["run_id"] = blocked["run_id"]
    assert client.post(url, json={**target, "action": "relink", "links": {bid: chosen}}).status_code == 409
    found = client.post(preview, json={**target, "paths": [str(moved)]}).json()
    approved = found["results"][0]["options"][0]
    client.post(url, json={**target, "action": "relink", "links": {bid: approved}}).raise_for_status()
    status = client.get(url).json()
    assert status["rows"][0]["issue"] == "ok"
    assert client.get(url + "/history").json()["pending_books"] == 0
    raw["primary_doc"]["abs_path"] = str(moved.resolve())
    assert json.loads(manifest.read_bytes()) == raw
    assert client.get(f"/api/v1/books/{bid}/pdf").content == source
    assert client.get("/api/v1/books").json()[0]["source_abs_path"] == str(moved.resolve())
    for suffix in ("", "/report?format=json", "/report?format=csv"):
        report = client.get(url + "/history/" + status["run_id"] + suffix)
        report.raise_for_status()
        assert str(folder) not in report.text and approved["token"] not in report.text


@pytest.mark.parametrize("question,expected", [
    ("这一章为何突然谈几何学？", "guide"),
    ("请梳理全书的论证路径。", "guide"),
    ("这篇论文从哪里读起？", "guide"),
    ("这里的‘它’指什么？", "close"),
    ("“研究讨论”这个译词准确吗？", "close"),
    ("请解释「比较两种解释」在原文中的指代。", "close"),
    ("从这个前提如何推出结论？", "close"),
    ("换一种指代会推翻我的解释吗？", "research"),
    ("解释能否成立？", "research"),
    ("比较两个学派的观点，哪些材料能裁决？", "research"),
    ("检验我的假说，指出最强反例。", "research"),
    ("这是一个假说。", "close"),
    ("请用精读模式检验这个假说", "close"),
    ("【模式：研究讨论】这里的它指什么？", "research"),
    ("导读：这里的它指谁？", "guide"),
    ("【导读】这句的原词是什么？", "guide"),
    ("切换为研究讨论，先看指代。", "research"),
    ("这个句子能支持我的理解吗？", "research"),
])
def test_reading_intent(question, expected):
    from app.pipelines.reading_modes import choose_mode
    assert choose_mode(question)[0] == expected
    assert choose_mode("继续展开", previous="research") == ("research", "followup")
    assert choose_mode("这个解释能成立吗", "guide") == ("guide", "manual")


def test_reading_requests_across_pipeline_and_harness(client, tmp_path, monkeypatch):
    from app.llm.mock_provider import MockLLMProvider
    from app.llm.base import StreamChunk
    from app.pipelines.reading_modes import prompt_text

    doi = "https://doi.org/10.1000/example"
    http = "http://example.org/Users/public"
    fixture = {"doi": doi, "path": "/Users/demo/Private File/book.pdf",
               "next": "保留后文 [[p:3]]", "windows": r"C:\Users\demo\book.pdf", "public": http}
    raw = json.dumps(fixture, ensure_ascii=False)
    redacted = json.loads(prompt_text(raw))
    assert redacted == {**fixture, "path": "〔本地路径已省略〕", "windows": "〔本地路径已省略〕"}
    assert prompt_text(f"{doi} /tmp/demo.pdf [[p:3]] 后文") == f"{doi} 〔本地路径已省略〕 [[p:3]] 后文"

    pdf = _create_scholarly_pdf(tmp_path / "modes.pdf")
    payload = {"abs_path": str(pdf), "title_override": raw}
    bid = client.post("/api/v1/books/import", json=payload).json()["book_id"]
    base = f"/api/v1/books/{bid}"
    complete = MockLLMProvider.complete_json
    chat = MockLLMProvider.stream_chat
    guides, calls, native = [], [], []
    from app.storage.assets_readonly import ReadonlyAssetsGateway
    monkeypatch.setattr(ReadonlyAssetsGateway, "lookup_term_bank", lambda *a, **kw: [{
        "original_terms": ["Werkzeug"], "standard_zh": "工具",
        "source_file": "/Users/demo/AGENTS.md", "notes": "私人阅读档案",
    }])

    async def capture_json(self, system_prompt, user_prompt, schema_cls, **kw):
        guides.append((schema_cls.__name__, system_prompt, user_prompt))
        return await complete(self, system_prompt, user_prompt, schema_cls, **kw)

    async def capture_chat(self, system_prompt, messages, **kw):
        calls.append((system_prompt, messages))
        async for part in chat(self, system_prompt, messages, **kw):
            yield part

    async def capture_native(self, **kw):
        native.append(kw)
        yield StreamChunk(event_type="session", conversation_id="mock-native")
        yield StreamChunk(delta="【模")
        yield StreamChunk(delta="式：导读】")
        yield StreamChunk(delta="【原文】「KrV B139」[[p:3]]")
        yield StreamChunk(done=True, event_type="done")

    monkeypatch.setattr(MockLLMProvider, "complete_json", capture_json)
    monkeypatch.setattr(MockLLMProvider, "stream_chat", capture_chat)
    for profile in ("article", "monograph"):
        client.post(base + "/prelude/generate", json={"profile": profile, "force": True}).raise_for_status()
        assert "done" in client.get(base + "/prelude/stream").text
        assert client.get(base + "/prelude").json()["status"] == "ready"
    assert {g[0] for g in guides} == {"ArticleFullOutput", "ChapterBatchBriefOutput", "ReduceGlobalOutput"}

    def privacy(text):
        assert str(tmp_path) not in text and "/Users/demo" not in text and "AGENTS.md" not in text
        assert "私人阅读档案" not in text and "Private File" not in text
        assert doi in text and http in text and "保留后文 [[p:3]]" in text
        embedded, _ = json.JSONDecoder().raw_decode(text[text.index('{"doi"'):])
        assert embedded == redacted

    for schema, system, body in guides:
        assert all(w in system for w in ("本轮阅读模式：导读", "误读", "走不通", "引文", "回读",
                                          "【原文】", "【解释】", "【推断】", "待核实"))
        assert schema in body and "[PAGE " in body
        if schema == "ReduceGlobalOutput":
            assert "[PAGE 12]" in body
        privacy(system + body)
    assert not client.post(base + "/prelude/generate", json={}).json()["started"]

    selection = {"page_num": 3, "selected_text": "KrV B139"}
    def ask(question, **kw):
        response = client.post(base + "/qa/stream", json={
            "question": question, "thread_id": "reading", "page_num": 8,
            "selection": selection, **kw,
        })
        response.raise_for_status()
        assert "event: done" in response.text, response.text
        streamed = "".join(json.loads(part.splitlines()[0])["delta"]
                           for part in response.text.split("event: delta\ndata: ")[1:])
        message = json.loads(response.text.split("event: done\ndata: ")[1])["message"]
        assert streamed == message["content"]
        assert streamed.count("【模式") == 1
        return message

    first = ask("这一章为何突然谈几何学？")
    second = ask("这里的它指谁？")
    third = ask("换一种指代会推翻我的解释吗？")
    assert first["content"].startswith("【模式：导读】")
    assert second["content"].startswith("【模式切换：导读 → 精读】")
    assert third["content"].startswith("【模式切换：精读 → 研究讨论】")
    for (system, messages), key in zip(calls, ["思想困境", "前提、结论和缺口", "最强反例"]):
        assert key in system and "待核实" in system
        assert all(t in system for t in ("【原文】", "【解释】", "【推断】"))
        assert "划选原文：KrV B139" in messages[-1]["content"]
        assert "[PAGE 3]" in messages[-1]["content"]
        privacy(system)
    close_prompt = calls[1][1][-1]["content"]
    assert "先行项" in close_prompt and "剩余的动词和语气" in close_prompt
    assert "删词本身不能推出必然性" in close_prompt and "删去它会多承诺什么" not in close_prompt
    assert any(first["content"] in m["content"] for m in calls[2][1])
    assert third["context_manifest"]["focus_page"] == 3
    assert third["citations"][0]["verified"] and third["citations"][0]["phrase"] == "KrV B139"
    override = ask("我的解释能否成立？", reading_mode="guide")
    assert override["context_manifest"]["mode_source"] == "manual"
    assert "本轮阅读模式：导读" in calls[-1][0]
    missing = ask("核对「该段不存在的引文」", selection=None, page_num=3)
    assert "待核实" in missing["content"] and not missing["citations"]
    assert client.post(base + "/qa/stream", json={"question": "?", "reading_mode": "bad"}).status_code == 422

    monkeypatch.setattr(MockLLMProvider, "supports_native_harness", True)
    monkeypatch.setattr(MockLLMProvider, "stream_harness", capture_native)
    ask("逐句核实这段", mode="agent")
    ask("请检验我的假说", mode="agent")
    assert native[0]["resume_conversation_id"] is None
    assert native[1]["resume_conversation_id"] == "mock-native"
    for req, mode in zip(native, ["精读", "研究讨论"]):
        for prompt in (req["initial_prompt"], req["turn_prompt"]):
            privacy(prompt)
            assert f"本轮阅读模式：{mode}" in prompt and "[PAGE 3]" in prompt and "KrV B139" in prompt
        assert [p.name for p in req["add_dirs"]] == ["primary"]
    assert "最强反例" in native[-1]["turn_prompt"]
    assert "前提、结论和缺口" in native[0]["initial_prompt"]
    assert "这里的它指谁" in native[0]["initial_prompt"]


def test_real_reading_prompt_boundaries():
    from app.pipelines.reading_modes import choose_mode, guide_instruction, source_rules, turn_focus

    assert choose_mode("第一次读这一段。休谟为什么要谈面包？请带我读进去。")[0] == "guide"
    assert choose_mode("请细读 may justly be inferred 和 always is inferred。这两处有什么差别？")[0] == "close"
    assert choose_mode("我的解释是，从过去推向未来的推断全都不合理。这个解释成立吗？")[0] == "research"
    for terms, library in [(False, False), (False, True), (True, False), (True, True)]:
        rules = source_rules(terms=terms, library=library)
        assert ("[术语库命中]" in rules) == terms
        assert ("[本地库原典实查]" in rules) == library
        assert "「原文短语」[[p:N]]" in rules
    for stage in ("article", "chapter", "reduce"):
        prompt = guide_instruction(stage)
        assert "自然的误读" in prompt and "回读问题" in prompt
        assert "条件" in prompt and "JSON" in prompt
    for mode, cue in [("guide", "让读者先答"), ("close", "让步的宾语"), ("research", "偷换争点")]:
        prompt = turn_focus(mode)
        assert cue in prompt
        assert "休谟" not in prompt and "面包" not in prompt


def test_real_output_anchor_variants():
    from app.schemas.bookpack import PageBlock, PageData, PagesDocument
    text = "A diagram shows the order of cases. " * 6 + "It does not justify the rule."
    page = PageData(page_num=1, page_label="1", width_pt=600, height_pt=800, text=text,
                    blocks=[PageBlock(block_id="b1", text=text, bbox=[0.1, 0.1, 0.8, 0.5])])
    doc = PagesDocument(page_count=1, pages=[page])
    raw = f'"the rule"（[p:1]） "It...rule"（[p:1]） 「{text}」[[p:1]] 「no」[p:2] [p:1](https://example.com)'
    normalized, refs = verify_qa_citations(raw, doc, {1})
    assert "[p:1](https://example.com)" in normalized and "页码越界" in normalized
    assert [(ref.phrase, ref.verified) for ref in refs] == [("the rule", True), (None, False), (text, True)]
    _, denied = verify_qa_citations('"the rule" ([p:1])', doc, set())
    assert not denied[0].verified and denied[0].requested_quote == "the rule"


def test_retired_provider_is_inert(client, tmp_path, monkeypatch):
    import asyncio
    import httpx
    from app.llm.router import resolve_provider
    from app.storage.runtime_config import RuntimeConfigStore
    from pydantic import SecretStr

    def forbidden(*args, **kwargs):
        pytest.fail("A disabled provider tried to start a CLI or HTTP request")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", forbidden)
    monkeypatch.setattr(httpx.AsyncClient, "send", forbidden)
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_provider_override", None)
    monkeypatch.setattr(settings, "gemini_api_key", SecretStr("test-never-bill"))
    monkeypatch.setattr(settings, "qa_provider", "agy_cli")
    store = RuntimeConfigStore(settings)
    assert store.load().qa_provider == "disabled"
    old = json.dumps(dict(qa_provider="agy_cli", qa_model="gemini-4-hydrogen-medium",
                          prelude_provider="agy_cli", prelude_model="gemini-4-neon-high", qa_mode="agent"))
    store.path.write_text(old)
    cfg = client.get("/api/v1/ai/config").json()
    assert cfg["config"]["qa_provider"] == cfg["config"]["prelude_provider"] == "disabled"
    assert cfg["config"]["qa_mode"] == "agent"
    pdf = _create_scholarly_pdf(tmp_path / "legacy.pdf")
    bid = client.post("/api/v1/books/import", json={"abs_path": str(pdf)}).json()["book_id"]
    base = f"/api/v1/books/{bid}"
    for override in ({}, {"provider": "agy_cli"}):
        assert not client.post("/api/v1/ai/test", json=override).json()["ok"]
        for path, payload in [("/qa/stream", {"question": "why?", "mode": "agent"}),
                              ("/prelude/generate", {"force": True})]:
            result = client.post(base + path, json={**payload, **override})
            assert result.status_code == 422 and "已停用" in result.text
    assert client.get(base + "/threads").json() == []
    assert store.path.read_text() == old
    monkeypatch.setattr(settings, "llm_provider_override", "agy_cli")
    with pytest.raises(ValueError, match="已停用"):
        resolve_provider(settings, "qa", "gemini")


def test_gemini_official_flow_and_secret_isolation(client, tmp_path, monkeypatch):
    import httpx
    from pydantic import SecretStr
    from app.storage.runtime_config import RuntimeConfigStore
    from app.llm.router import resolve_provider

    settings = get_settings()
    monkeypatch.setattr(settings, "llm_provider_override", None)
    monkeypatch.setattr(settings, "gemini_api_key", SecretStr(""))
    secret = "gemini-only-test-credential"
    url = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    requests = []
    status = 200

    async def capture(self, request, **kwargs):
        assert str(request.url) == url
        assert request.headers["Authorization"] == "Bearer " + secret
        assert secret.encode() not in request.content
        assert not self.follow_redirects
        payload = json.loads(request.content)
        requests.append(payload)
        assert payload["stream"]
        if status != 200:
            return httpx.Response(status, text=secret, headers={"Location": "https://example.invalid/"})
        if payload["model"] == "gemini-4-neon":
            text = json.dumps({"book_summary": "overview", "reading_map_md": "map [[p:1]]",
                               "context_memo_md": "memo"})
        else:
            text = "OK" if len(requests) == 1 else "「Werkzeug」[[p:1]]"
        data = "\n\n".join("data: " + json.dumps({"choices": [{"delta": {"content": chunk}}]})
                           for chunk in (text[:1], text[1:]))
        return httpx.Response(200, text=data + "\n\ndata: [DONE]\n\n")

    monkeypatch.setattr(httpx.AsyncClient, "send", capture)
    test = "/api/v1/ai/test"
    ai = "/api/v1/ai/config"
    assert not client.get(ai).json()["gemini_configured"]
    assert "GEMINI_API_KEY" in client.post(test, json={"provider": "gemini"}).json()["error"]
    monkeypatch.setattr(settings, "gemini_api_key", SecretStr(secret))
    assert secret not in repr(settings) + settings.model_dump_json()
    for payload in ({"base_url": "https://example.invalid"}, {"api_key": "browser-key"}):
        assert not client.post(test, json={"provider": "gemini", **payload}).json()["ok"]
    assert not requests
    config = client.post(ai, json={"qa_provider": "gemini", "prelude_provider": "gemini",
                                   "qa_model": "gemini-4-hydrogen", "prelude_model": "gemini-4-neon",
                                   "openai_base_url": "https://example.invalid", "openai_api_key": "different"})
    assert config.status_code == 200
    assert client.get(ai).json()["gemini_configured"]
    assert secret not in config.text + client.get(ai).text + RuntimeConfigStore(settings).path.read_text()
    assert resolve_provider(settings, "qa", "openai_compat").api_key == "different"
    assert client.post(test, json={"provider": "gemini"}).json()["reply"] == "OK"

    pdf = _create_scholarly_pdf(tmp_path / "official.pdf")
    bid = client.post("/api/v1/books/import", json={"abs_path": str(pdf)}).json()["book_id"]
    base = f"/api/v1/books/{bid}"
    assert client.post(base + "/prelude/generate", json={"profile": "article"}).json()["started"]
    assert '"done"' in client.get(base + "/prelude/stream").text
    assert client.get(base + "/prelude").json()["status"] == "ready"
    for mode in ("guide", "close", "research"):
        resp = client.post(base + "/qa/stream", json={"question": "why?", "reading_mode": mode,
                                                      "page_num": 1, "mode": "agent"})
        msg = json.loads(resp.text.split("event: done\ndata: ")[1])["message"]
        assert msg["provider"] == "gemini" and msg["context_manifest"]["reading_mode"] == mode
        assert msg["citations"][0]["verified"]
    assert [r["model"] for r in requests] == ["gemini-4-hydrogen", "gemini-4-neon"] + ["gemini-4-hydrogen"] * 3
    for status in (307, 401, 429):
        fail = client.post(test, json={"provider": "gemini"})
        assert not fail.json()["ok"] and secret not in fail.text and str(status) in fail.json()["error"]
    assert len(requests) == 8
    assert all(secret.encode() not in p.read_bytes() for p in settings.resolved_data_dir().rglob("*") if p.is_file())


def test_legacy_api_keys_stay_bound_to_address(client, monkeypatch):
    from app.storage.runtime_config import RuntimeConfigStore
    settings = get_settings()
    monkeypatch.setattr(settings, "llm_provider_override", None)
    monkeypatch.setattr(settings, "openai_api_key", "legacy-env-only")
    monkeypatch.setattr(settings, "openai_base_url", "https://generativelanguage.googleapis.com/v1beta/openai")
    store = RuntimeConfigStore(settings)
    endpoint = "/api/v1/ai/config"
    masked = client.get(endpoint).json()["config"]
    client.post(endpoint, json=masked).raise_for_status()
    assert "legacy-env-only" not in store.path.read_text()
    assert store.load().openai_api_key == "legacy-env-only"
    other = "https://example.invalid/v1"
    result = client.post("/api/v1/ai/test", json={"provider": "openai_compat", "base_url": other,
                                                 "api_key": masked["openai_api_key"]})
    assert not result.json()["ok"] and "服务地址" in result.json()["error"]
    client.post(endpoint, json={"openai_api_key": "legacy-saved"}).raise_for_status()
    masked = client.get(endpoint).json()["config"]
    client.post(endpoint, json={**masked, "openai_base_url": other}).raise_for_status()
    assert store.load().openai_api_key == ""
    store.path.write_text('{"qa_provider": "agy_cli",')
    assert store.load().qa_provider == "disabled"


@pytest.mark.parametrize("provider", ["claude_cli", "codex_cli"])
def test_gemini_env_not_inherited_by_cli(client, monkeypatch, provider):
    import asyncio
    from app.llm.router import resolve_provider
    settings = get_settings()
    monkeypatch.setenv("GEMINI_API_KEY", "test-only")
    monkeypatch.setattr(settings, "llm_provider_override", None)

    async def fake_exec(*cmd, **kwargs):
        assert "GEMINI_API_KEY" not in kwargs["env"] and "test-only" not in repr(cmd)
        raise RuntimeError("offline subprocess check")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    with pytest.raises(RuntimeError, match="offline subprocess check"):
        asyncio.run(resolve_provider(settings, "qa", provider).complete_text("test", "test"))


def test_reading_model_choices_and_guard(client, tmp_path, monkeypatch):
    from app.llm.mock_provider import MockLLMProvider
    from app.storage.runtime_config import RuntimeConfigStore
    settings = get_settings()
    url = "/api/v1/ai/config"
    model = lambda name: {"provider": "mock", "model": name}
    mapping = {mode: model(f"per-{mode}") for mode in ("guide", "close", "research")}
    assert client.get(url).json()["config"]["reading_models"] == {}
    for bad in ({"auto": model("invalid")}, {"guide": model(" ")},
                {"research": {**model("x"), "api_key": "forbidden"}},
                {"close": {"provider": "agy_cli", "model": "x"}}):
        assert client.post(url, json={"reading_models": bad}).status_code == 422
    client.post(url, json={"reading_models": mapping, "qa_provider": "mock", "qa_model": "ordinary",
                            "prelude_provider": "mock", "prelude_model": "before"}).raise_for_status()
    client.post(url, json={"qa_mode": "agent"}).raise_for_status()
    assert RuntimeConfigStore(settings).load().model_dump()["reading_models"] == mapping
    pdf = _create_scholarly_pdf(tmp_path / "models.pdf")
    book = client.post("/api/v1/books/import", json={"abs_path": str(pdf)}).json()["book_id"]
    base = f"/api/v1/books/{book}"
    client.post(base + "/prelude/generate", json={"profile": "article"}).raise_for_status()
    assert '"done"' in client.get(base + "/prelude/stream").text
    assert client.get(base).json()["prelude_state"]["model"] == "before"

    calls = []
    original = MockLLMProvider.stream_chat

    async def record(self, *args, **kwargs):
        calls.append(self.model)
        async for chunk in original(self, *args, **kwargs):
            yield chunk

    monkeypatch.setattr(MockLLMProvider, "stream_chat", record)

    def ask(question, **kw):
        return client.post(base + "/qa/stream", json={
            "question": question, "page_num": 3, "thread_id": "same", **kw,
        })

    def answer(question, **kw):
        res = ask(question, **kw)
        res.raise_for_status()
        return json.loads(res.text.split("event: done\ndata: ")[1])["message"]

    for stale in (None, model("ordinary")):
        response = ask("本章主线是什么？", expected_model=stale)
        assert response.status_code == 409
        assert response.json()["detail"] == {"code": "model_changed", "reading_mode": "guide", **mapping["guide"]}
    assert calls == [] and client.get(base + "/threads").json() == []
    assert answer("本章主线是什么？", expected_model=mapping["guide"])["model"] == "per-guide"
    assert answer("继续展开")["model"] == "per-guide"
    assert answer("这里指谁？")["model"] == "per-close"
    assert answer("研究讨论：这个主张是否成立？", reading_mode="close")["model"] == "per-research"
    assert answer("这一句", reading_mode="research", **model("once"))["model"] == "once"
    assert answer("这一句", reading_mode="research")["model"] == "per-research"
    client.post(url, json={"reading_models": {}}).raise_for_status()
    assert answer("这一句")["model"] == "ordinary"
    assert len(calls) == 7
    saved = client.get(base + "/threads").json()[0]["messages"]
    assert [m["model"] for m in saved if m["role"] == "assistant"] == calls
    assert client.get(base).json()["prelude_state"]["model"] == "before"


def test_auto_mode_cloud_switch_waits_for_confirmed_target(client, tmp_path, monkeypatch):
    import httpx
    from pydantic import SecretStr

    monkeypatch.setattr(get_settings(), "llm_provider_override", None)
    monkeypatch.setattr(get_settings(), "gemini_api_key", SecretStr("offline-only"))
    calls = []

    async def capture(self, request, **kwargs):
        calls.append((request.url.host, json.loads(request.content)["model"]))
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"OK"}}]}\n\ndata: [DONE]\n\n')

    monkeypatch.setattr(httpx.AsyncClient, "send", capture)
    local = {"provider": "ollama", "model": "qwen3:8b"}
    first = {"provider": "gemini", "model": "gemini-4-hydrogen"}
    other = {"provider": "gemini", "model": "gemini-4-neon"}
    url = "/api/v1/ai/config"
    client.post(url, json={"qa_provider": local["provider"], "qa_model": local["model"],
                           "reading_models": {"research": first}}).raise_for_status()
    pdf = _create_scholarly_pdf(tmp_path / "switch.pdf")
    bid = client.post("/api/v1/books/import", json={"abs_path": str(pdf)}).json()["book_id"]
    endpoint = f"/api/v1/books/{bid}/qa/stream"

    def send(expected):
        return client.post(endpoint, json={"question": "我的解释能否成立？", "expected_model": expected})

    assert send(local).status_code == 409
    client.post(url, json={"reading_models": {"research": other}}).raise_for_status()
    stale = send(first)
    assert stale.status_code == 409 and stale.json()["detail"]["model"] == other["model"]
    assert calls == []
    assert "event: done" in send(other).text
    assert calls == [("generativelanguage.googleapis.com", other["model"])]
