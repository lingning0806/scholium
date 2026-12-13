from __future__ import annotations

import asyncio
import json
import re
from typing import AsyncIterator, TypeVar

from pydantic import BaseModel

from app.citation_text import fold_text, split_quote
from app.llm.base import LLMProvider, LLMUsage, StreamChunk

T = TypeVar("T", bound=BaseModel)

_PAGE_TAG_RE = re.compile(r"\[PAGE\s+(\d+)\]")
_WORD_TERM_RE = re.compile(r"\b([A-Z][a-zäöüß]{4,})\b")
_ZH_QUOTE_TERM_RE = re.compile(r"「([^」]{2,12})」")


def _extract_pages_and_snippets(text: str) -> list[tuple[int, str]]:
    matches = list(_PAGE_TAG_RE.finditer(text))
    if not matches:
        return []
    out: list[tuple[int, str]] = []
    for idx, m in enumerate(matches):
        pnum = int(m.group(1))
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        body = " ".join(text[start:end].strip().split())
        out.append((pnum, body[:180]))
    return out


class MockLLMProvider(LLMProvider):
    """无 API Key 离线可用的真实上下文响应 Mock 后端（供离线调试与自动化测试）。"""

    provider_name = "mock"

    def __init__(self, model: str = "mock-scholar"):
        super().__init__(model=model)

    async def stream_chat(
        self,
        system_prompt: str,
        messages: list[dict[str, str]],
        temperature: float = 0.2,
    ) -> AsyncIterator[StreamChunk]:
        _ = temperature
        user_msg = messages[-1]["content"] if messages else ""
        # L0 is in the user turn. L4 retrieval in the system prompt may
        # start with an unrelated page.
        combined = f"{user_msg}\n{system_prompt}"
        pages = _extract_pages_and_snippets(combined)
        first_p = pages[0][0] if pages else 1

        sel_match = re.search(r"划选原文[：:]\s*([^\n]+)", user_msg)
        sel_text = sel_match.group(1).strip() if sel_match else ""
        scan = re.search(r"划选转写：(.+?)\n本轮写作约束", user_msg, re.S)
        if scan:
            sel_text = fold_text(scan.group(1))
        q_match = re.search(r"用户问题[：:]\s*([^\n]+)", user_msg)
        question = q_match.group(1).strip() if q_match else user_msg.strip()[:120]

        # Echo a requested quotation only if present in the supplied focus text.
        requested = [sel_text] if sel_text else re.findall(r"「([^」]{2,120})」", question)
        focus = _PAGE_TAG_RE.split(user_msg.partition("用户问题：")[0], maxsplit=2)
        body = fold_text(focus[2]) if len(focus) >= 3 else ""
        next_page = re.search(
            rf"\[PAGE {first_p + 1}\] 后页衔接首段：(.*?)(?=\n(?:划选原文|用户问题)：|$)",
            user_msg, re.S,
        )
        continuation = next_page.group(1) if next_page else ""
        quotes = [
            f"「{term}」[[p:{first_p}]]" for term in dict.fromkeys(requested)
            if 2 <= len(term) <= 120 and (fold_text(term) in body or split_quote(body, continuation, term))
        ]
        anchors = "、".join(quotes) or f"[[p:{first_p}]]"
        # Deterministic smoke-test text. Do not invent a term-bank hit or a historical claim.
        match = re.search(r"本轮阅读模式：(导读|精读|研究讨论)", system_prompt)
        mode = match.group(1) if match else "精读"
        if not body or (requested and not quotes):
            reply = "【解释】待核实。当前页摘录未能核对所引原句，请补充原文或核对版本和页码。"
        else:
            lead = {
                "导读": "从这里起读，最容易把举例当作证明。回读前后两句，作者在哪一步还需要理由？",
                "精读": "先把指代词换回候选对象，核对限定语是否仍能支持后一句。缺少的前提不能算作原文明说。",
                "研究讨论": "先区分两种读法各自承诺了什么。哪一句若成立，会迫使我们放弃其中一种？",
            }[mode]
            reply = (
                f"【解释】{lead}\n\n[原书页码实证] 【原文】回读 {anchors}。"
                "\n\n【推断】以上是离线 Mock 的阅读提示，实质判断待核实。"
            )

        # 模拟流式分片输出
        step = 18
        for i in range(0, len(reply), step):
            await asyncio.sleep(0.01)
            yield StreamChunk(delta=reply[i : i + step], done=False)

        usage = LLMUsage(
            input_tokens=max(80, len(combined) // 4),
            output_tokens=max(40, len(reply) // 3),
            total_tokens=max(120, len(combined) // 4 + len(reply) // 3),
        )
        yield StreamChunk(delta="", done=True, usage=usage)

    async def complete_text(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
    ) -> tuple[str, LLMUsage]:
        _ = temperature
        pages = _extract_pages_and_snippets(user_prompt)
        p1 = pages[0][0] if pages else 1
        p2 = pages[min(1, len(pages) - 1)][0] if pages else 1
        p_last = pages[-1][0] if pages else p1

        if "context_memo" in system_prompt or "语境与研究备忘" in user_prompt:
            md = (
                "# 语境与研究备忘（Mock 离线预研）\n\n"
                "## 1. 学术谱系与问题意识\n"
                f"- [原书页码实证] 文本开篇 [[p:{p1}]] 即确立核心方法论前提，与全书后续展开 [[p:{p2}]] 构成连续问题链。\n"
                "- [外部背景/模型解释] 本模块在接入真实模型后，将自动补充作者学术谱系、版本流变与学界阐释分歧。\n\n"
                "## 2. 阐释争议落点与修辞锋芒提示\n"
                f"- [原书页码实证] 注意文本在 [[p:{p2}]] 至 [[p:{p_last}]] 之间对既有立场的批判性推进，阅读时可配合问答台逐句核查。\n"
            )
        else:
            bullets = "\n".join(
                f"- **第 {idx + 1} 段 / 页 [[p:{pg}]]**：{snip}…"
                for idx, (pg, snip) in enumerate(pages[:6])
            )
            md = (
                "# 通读脉络（Mock 离线预研）\n\n"
                "## 1. 全书论证弧线总览\n"
                f"[原书页码实证] 本书从 [[p:{p1}]] 起笔立论，经由 [[p:{p2}]] 展开核心概念辨析，最终收束于 [[p:{p_last}]]。\n\n"
                "## 2. 逐页/逐章结构要点\n"
                f"{bullets or f'- [[p:{p1}]] 正文开篇'}\n\n"
                "## 3. 阅读建议\n"
                "- [外部背景/模型解释] 点击上方任意页码徽章即可直接跳转至 PDF 对应页面并触发高亮定位。\n"
            )

        usage = LLMUsage(input_tokens=400, output_tokens=220, total_tokens=620)
        return md, usage

    async def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        schema_cls: type[T],
        temperature: float = 0.1,
    ) -> tuple[T, LLMUsage]:
        _ = (system_prompt, temperature)
        pages = _extract_pages_and_snippets(user_prompt)
        p1 = pages[0][0] if pages else 1
        p_end = pages[-1][0] if pages else p1
        schema_name = schema_cls.__name__

        # 从真实正文里抓取若干可见词作为术语候选，以便通过 verifier 的页码原文核查
        sample_body = " ".join(snip for _, snip in pages)
        cand_terms = _WORD_TERM_RE.findall(sample_body)[:3] + _ZH_QUOTE_TERM_RE.findall(sample_body)[:2]
        dedup_terms: list[str] = []
        for t in cand_terms:
            if t not in dedup_terms and len(t) >= 3:
                dedup_terms.append(t)

        if schema_name == "ChapterBatchBriefOutput":
            chap_headers = list(
                re.finditer(
                    r"===\s*CHAPTER\s+\[([^\]]+)\]\s+(.+?)\s*\(p\.(\d+)-(\d+)\)\s*===",
                    user_prompt,
                )
            )
            briefs_out = []
            if chap_headers:
                for idx_h, hm in enumerate(chap_headers):
                    nid = hm.group(1).strip()
                    ctitle = hm.group(2).strip()
                    sp = int(hm.group(3))
                    ep = int(hm.group(4))
                    seg_start = hm.end()
                    seg_end = (
                        chap_headers[idx_h + 1].start()
                        if idx_h + 1 < len(chap_headers)
                        else len(user_prompt)
                    )
                    seg_pages = _extract_pages_and_snippets(user_prompt[seg_start:seg_end])
                    seg_body = " ".join(s for _, s in seg_pages)
                    seg_terms = (
                        _WORD_TERM_RE.findall(seg_body)[:3]
                        + _ZH_QUOTE_TERM_RE.findall(seg_body)[:2]
                    )
                    briefs_out.append(
                        {
                            "node_id": nid,
                            "title": ctitle,
                            "start_page": sp,
                            "end_page": ep,
                            "core_thesis": f"[原书页码实证] 本节自 p.{sp} 起界定问题，并于 p.{ep} 推进阶段结论。",
                            "argument_steps": [
                                f"p.{sp} 提出本节核心命题",
                                f"p.{ep} 完成论证展开",
                            ],
                            "polemical_targets": ["既有成说（Mock 模式占位）"],
                            "key_terms": seg_terms[:4] or dedup_terms[:3],
                            "key_pages": sorted({sp, ep}),
                        }
                    )
            else:
                briefs_out.append(
                    {
                        "node_id": "ch-01",
                        "title": "正文章节",
                        "start_page": p1,
                        "end_page": p_end,
                        "core_thesis": f"[原书页码实证] 本章自 p.{p1} 起展开核心论证，至 p.{p_end} 收束。",
                        "argument_steps": [f"p.{p1} 立论", f"p.{p_end} 收束"],
                        "polemical_targets": [],
                        "key_terms": dedup_terms[:4],
                        "key_pages": sorted({p1, p_end}),
                    }
                )
            payload = {"briefs": briefs_out}
        elif schema_name == "ChapterBriefDraft":
            node_m = re.search(r"章节ID[：:]\s*(\S+)", user_prompt)
            title_m = re.search(r"章节标题[：:]\s*([^\n]+)", user_prompt)
            payload = {
                "node_id": node_m.group(1) if node_m else "ch-01",
                "title": title_m.group(1).strip() if title_m else "正文章节",
                "start_page": p1,
                "end_page": p_end,
                "core_thesis": f"[原书页码实证] 本章自 p.{p1} 起展开核心问题界定，并在 p.{p_end} 完成阶段性推进。",
                "argument_steps": [
                    f"p.{p1} 提出问题起点与概念边界",
                    f"p.{p_end} 完成核心论证与小结",
                ],
                "polemical_targets": ["既有成说（Mock 模式占位，需由真实模型细化）"],
                "key_terms": dedup_terms[:4],
                "key_pages": sorted({p1, p_end}),
            }
        elif schema_name == "ReduceGlobalOutput":
            payload = {
                "book_summary": f"本书（p.{p1}–p.{p_end}）围绕核心哲学/学术命题展开递进式论证（Mock 离线骨架）。",
                "reading_map_md": (
                    "# 通读脉络（Mock 离线预研）\n\n"
                    f"[原书页码实证] 全书自 [[p:{p1}]] 起逐步展开，并在 [[p:{p_end}]] 处汇聚核心结论。\n"
                ),
                "context_memo_md": (
                    "# 语境与研究备忘（Mock 离线预研）\n\n"
                    f"[原书页码实证] 导读提示与关键转折集中于 [[p:{p1}]] 与 [[p:{p_end}]]。\n"
                    "[外部背景/模型解释] 【解释】离线示例未核验学术谱系和阐释争议。\n"
                ),
                "glossary": [
                    {
                        "id": f"term-{idx + 1:02d}",
                        "original_term": term,
                        "language": "zh" if re.search(r"[\u4e00-\u9fff]", term) else "de",
                        "standard_zh": term,
                        "book_specific_sense": f"在 [[p:{p1}]] 处首次出现的关键概念（Mock 自动提取）。",
                        "first_page": p1,
                        "key_pages": [p1],
                        "evidence_tier": "book_text",
                    }
                    for idx, term in enumerate(dedup_terms[:4])
                ],
                "citations": [],
            }
        elif schema_name in ("ArticleStructuredOutput", "ArticleFullOutput"):
            payload = {
                "book_summary": f"本文（p.{p1}–p.{p_end}）围绕核心论题展开紧密论证（Mock 离线骨架）。",
                "chapter_briefs": [
                    {
                        "node_id": "ch-01",
                        "title": "全文导读骨架",
                        "start_page": p1,
                        "end_page": p_end,
                        "core_thesis": f"[原书页码实证] 文本从 p.{p1} 立论并在 p.{p_end} 收束结论。",
                        "argument_steps": [f"p.{p1} 立论", f"p.{p_end} 收束"],
                        "polemical_targets": [],
                        "key_terms": dedup_terms[:4],
                        "key_pages": sorted({p1, p_end}),
                    }
                ],
                "glossary": [
                    {
                        "id": f"term-{idx + 1:02d}",
                        "original_term": term,
                        "language": "zh" if re.search(r"[\u4e00-\u9fff]", term) else "en",
                        "standard_zh": term,
                        "book_specific_sense": f"正文 [[p:{p1}]] 出现的核心术语（Mock 自动提取）。",
                        "first_page": p1,
                        "key_pages": [p1],
                        "evidence_tier": "book_text",
                    }
                    for idx, term in enumerate(dedup_terms[:4])
                ],
                "citations": [],
                "reading_map_md": (
                    "# 通读脉络（Mock 离线预研）\n\n"
                    f"[原书页码实证] 全文从 [[p:{p1}]] 起笔立论，至 [[p:{p_end}]] 收束。\n"
                ),
                "context_memo_md": (
                    "# 语境与研究备忘（Mock 离线预研）\n\n"
                    f"[原书页码实证] 核心转折见 [[p:{p1}]]。\n"
                ),
            }
        else:
            payload = {}

        usage = LLMUsage(input_tokens=300, output_tokens=180, total_tokens=480)
        return schema_cls.model_validate_json(json.dumps(payload, ensure_ascii=False)), usage
