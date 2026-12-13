import hashlib
from pathlib import Path

import pymupdf
from test_file_import import send
from test_page_ocr import local  # noqa: F401

from app.config import get_settings
from app.ingest.reflow import build_reflow_page
from app.pipelines.page_ocr import PageOcr
from app.schemas.bookpack import PageBlock, PageData
from app.storage.pack_store import PackStore, atomic_write_json


def test_build_reflow_page_semantics():
    p1 = PageData(
        page_num=1,
        page_label="1",
        width_pt=419.53,
        height_pt=595.28,
        text="",
        blocks=[
            PageBlock(block_id="b0", text="A. 先验背景", bbox=[0.115, 0.041, 0.21, 0.052]),
            PageBlock(block_id="b1", text="A. 先验背景（A189/B234）", bbox=[0.129, 0.098, 0.645, 0.119]),
            PageBlock(block_id="b2", text="虽然康德在第一版中提出了类比的一般原则，并为之提供了简短", bbox=[0.174, 0.141, 0.868, 0.157]),
            PageBlock(block_id="b3", text="论证。这里还涉及到英文 transcen-", bbox=[0.129, 0.168, 0.868, 0.184]),
            PageBlock(block_id="b4", text="dental condition 的问题。", bbox=[0.129, 0.195, 0.45, 0.211]),
            PageBlock(block_id="b5", text="他这样说：", bbox=[0.129, 0.238, 0.28, 0.254]),
            PageBlock(block_id="b6", text="对显象杂多的领会总是相继的。诸部分的表象彼此相继。", bbox=[0.176, 0.275, 0.84, 0.290]),
            PageBlock(block_id="b7", text="它们是否在对象中相继，是另一个反思点。〔", bbox=[0.176, 0.301, 0.81, 0.316]),
            PageBlock(block_id="b8", text="A189/B234〕", bbox=[0.176, 0.327, 0.31, 0.342]),
            PageBlock(block_id="b9", text="这暗示，问题在于：表象在意识中出现的秩序如何能够支撑客", bbox=[0.174, 0.365, 0.868, 0.381]),
            PageBlock(block_id="b10", text="1 这是第 1 页底部的原书脚注说明。", bbox=[0.129, 0.84, 0.72, 0.852]),
            PageBlock(block_id="b11", text="279", bbox=[0.487, 0.946, 0.513, 0.959]),
        ],
    )
    ref1, ends_mid = build_reflow_page(p1, chapter_title="A. 先验背景", toc_titles_on_page={"A. 先验背景（A189/B234）"})
    assert ends_mid is True
    texts = [b.text for b in ref1.blocks]
    assert "279" not in texts
    assert ref1.blocks[0].kind == "heading" and "A. 先验背景（A189/B234）" in ref1.blocks[0].text
    assert ref1.blocks[1].kind == "paragraph"
    assert "简短论证。" in ref1.blocks[1].text
    assert "transcendental condition" in ref1.blocks[1].text
    quotes = [b for b in ref1.blocks if b.kind == "quote"]
    assert len(quotes) == 1
    assert "〔A189/B234〕" in quotes[0].text
    foots = [b for b in ref1.blocks if b.kind == "footnote"]
    assert len(foots) == 1 and "原书脚注" in foots[0].text

    p2 = PageData(
        page_num=2,
        page_label="2",
        width_pt=419.53,
        height_pt=595.28,
        text="",
        blocks=[
            PageBlock(block_id="b0", text="观时间秩序的合法判断。", bbox=[0.129, 0.10, 0.55, 0.116]),
            PageBlock(block_id="b1", text="另一段从这里缩进重新开始。", bbox=[0.174, 0.14, 0.70, 0.156]),
        ],
    )
    ref2, ends_mid2 = build_reflow_page(p2, prev_ended_mid_sentence=ends_mid)
    assert ends_mid2 is False
    assert ref2.blocks[0].continued_from_prev is True
    assert ref2.blocks[1].continued_from_prev is False


def test_reflow_api_and_ocr_fallback(local):  # noqa: F811
    with pymupdf.open() as doc:
        p1 = doc.new_page(width=420, height=595)
        p1.insert_text((72, 80), "Chapter One", fontsize=16)
        p1.insert_text((72, 120), "Line one connects cleanly across wraps", fontsize=11)
        p1.insert_text((72, 136), "into a single paragraph.", fontsize=11)
        doc.new_page(width=420, height=595)  # blank / textless scan-like page
        doc.set_toc([[1, "Chapter One", 1]])
        bid = send(local, doc.tobytes()).raise_for_status().json()["book_id"]

    res = local.get(f"/api/v1/books/{bid}/reflow?start=1&end=5").raise_for_status().json()
    assert [p["page_num"] for p in res] == [1, 2]
    assert res[0]["source"] == "native"
    assert res[0]["blocks"][0]["kind"] == "heading"
    assert "wraps into a single paragraph." in res[0]["blocks"][1]["text"]
    assert res[1]["source"] == "scan_only" and res[1]["blocks"] == []

    # Save OCR record on page 2 -> reflow reads it without altering pages.json
    store = PackStore(get_settings())
    manifest = store.get_manifest(bid)
    rec = PageOcr(
        version=1,
        source_sha256=manifest.primary_doc.sha256,
        page_num=2,
        engine="tesseract",
        language="chi_sim",
        created_at="2026-12-14T00:00:00Z",
        corrected=True,
        lines=[{"text": "人工校订的扫描页正文。", "bbox": [0.12, 0.14, 0.85, 0.17], "confidence": 0.99}],
    )
    atomic_write_json(store.pack_dir(bid) / "ocr" / "pages" / "2.json", rec)
    res2 = local.get(f"/api/v1/books/{bid}/reflow?start=2&end=2").raise_for_status().json()
    assert res2[0]["source"] == "ocr_reviewed"
    assert res2[0]["blocks"][0]["text"] == "人工校订的扫描页正文。"
