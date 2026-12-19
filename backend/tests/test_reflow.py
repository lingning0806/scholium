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


def _page(*rows):
    blocks = [
        PageBlock(block_id=f"b{i}", text=text, bbox=box, kind=kind[0] if kind else "paragraph")
        for i, (text, box, *kind) in enumerate(rows)
    ]
    return PageData(page_num=1, page_label="1", width_pt=420, height_pt=595,
                    text="\n\n".join(b.text for b in blocks), blocks=blocks)


def test_margin_before_first_line_is_not_a_quote_or_part_of_the_bbox():
    page = _page(
        ("原 244", [.8992, .5457, .9395, .5554]),
        ("因此，在类比中，我们从对知觉之先验条件的考察，转向对与这些知觉", [.174, .565, .8686, .5808]),
        ("相对应的存在之客观时间秩序的认识的先验条件的考察。", [.1292, .5916, .8686, .6073]),
    )
    before = page.model_dump_json()
    result, mid = build_reflow_page(page)
    block, = result.blocks
    assert block.kind == "paragraph" and "知觉相对应" in block.text and "244" not in block.text
    assert block.bbox == [.1292, .565, .8686, .6073]
    assert block.margin_markers == ["原 244"] and not mid
    assert before == page.model_dump_json()


def test_outer_markers_order_dedup_and_footnote_zone():
    page = _page(
        ("在这里引用特拉松修道", [.129, .17, .87, .186]),
        ("Axix", [.8985, .1846, .9234, .1938]),
        ("院长说过的话。", [.129, .197, .87, .213]),
        ("Axix", [.8985, .211, .9234, .22]),
        ("原 114/115", [.03, .22, .11, .23]),
        ("原 118", [.90, .73, .94, .74], "footnote"),
        ("Axxi", [.90, .743, .94, .753], "footnote"),
        ("我希望亲自交付这样一套", [.174, .76, .87, .776]),
        ("B234", [.035, .78, .09, .79]),
    )
    result, mid = build_reflow_page(page)
    a, b = result.blocks
    assert a.text == "在这里引用特拉松修道院长说过的话。"
    assert a.margin_markers == ["Axix", "原 114/115"]
    assert b.kind == "paragraph" and b.text == "我希望亲自交付这样一套"
    assert b.margin_markers == ["原 118", "Axxi", "B234"] and mid


def test_multiline_markers_preserve_inset_and_inline_references():
    page = _page(
        ("关于时间的段落中，他这样说：", [.1292, .33, .8686, .346]),
        ("原 250\n〔步骤四。〕然而，既然时间本身不能被知觉，对象在时间中的存在", [.1765, .378, .9395, .4092]),
        ("必须通过对照来确定。", [.1765, .42, .8272, .4356]),
        ("(A189/B234)\n〔A189/B234〕\nPro 4:310", [.1292, .52, .8686, .568]),
        ("哥尼斯贝格，1787年4月23日\n原 111/112", [.1292, .64, .9395, .672]),
    )
    result, mid = build_reflow_page(page)
    _, quote, ref, date = result.blocks
    assert quote.kind == "quote" and quote.text.startswith("〔步骤四。〕")
    assert quote.bbox == [.1765, .3936, .8686, .4356] and quote.margin_markers == ["原 250"]
    assert all(t in ref.text for t in ("(A189/B234)", "〔A189/B234〕", "Pro 4:310"))
    assert date.text.endswith("23日") and date.margin_markers == ["原 111/112"] and mid


def test_same_baseline_superscript_and_columns():
    from app.ingest.pdf_extractor import _sort_blocks_reading_order

    page = _page(
        ("①——则被限于单个的论题、解释及其中的悖", [.433, .2886, .8474, .3052], "heading"),
        ("首先就是卡西尔和列维的著作", [.1528, .2891, .4332, .3041]),
    )
    right, left = [b.model_dump() for b in page.blocks]
    assert _sort_blocks_reading_order([right, left], 1) == [left, right]
    result, _ = build_reflow_page(page)
    block, = result.blocks
    assert block.text.startswith("首先就是卡西尔和列维的著作①——") and block.kind == "paragraph"
    assert block.bbox == [.1528, .2886, .8474, .3052]

    columns = _page(
        ("右一", [.52, .2, .89, .215]),
        ("左二", [.1, .23, .48, .245]),
        ("右二", [.52, .23, .89, .245]),
        ("左一", [.1, .201, .48, .216]),
    )
    ordered = _sort_blocks_reading_order([b.model_dump() for b in columns.blocks], 1)
    assert [b["text"] for b in ordered] == ["左一", "左二", "右一", "右二"]
    result, _ = build_reflow_page(columns)
    assert [b.text for b in result.blocks] == ["左一左二", "右一右二"]


def test_indented_first_line_after_quote_and_deep_fragments():
    page = _page(
        ("正文说明引文的出处如下：", [.129, .16, .869, .176]),
        ("对显象杂多的领会总是相继的，", [.176, .19, .827, .206]),
        ("这就是这里的论点。", [.176, .217, .827, .233]),
        ("因此，在类比中，我们从", [.174, .244, .869, .26]),
        ("先验条件的考察继续前进。", [.129, .271, .869, .287]),
        ("这里仍是普通的段落", [.174, .32, .869, .336]),
        ("右移的碎片", [.54, .347, .83, .363]),
    )
    result, _ = build_reflow_page(page)
    quotes = [b.text for b in result.blocks if b.kind == "quote"]
    assert quotes == ["对显象杂多的领会总是相继的，这就是这里的论点。"]
    assert result.blocks[2].text == "因此，在类比中，我们从先验条件的考察继续前进。"


def test_running_headers_prose_false_headings_and_circled_notes():
    for title, box in [
        ("论主体性的统一\n97", [.6812, .0982, .8514, .1405]),
        ("130\n清华西方哲学研究 第三卷第一期（2017 年夏季卷）", [.1528, .1089, .5492, .1509]),
    ]:
        page = _page(
            (title, box),
            ("这种意图，科恩把这些段落当作他的评注的引线。", [.1528, .2048, .5386, .2198], "heading"),
            ("①人们不应该将感性和知性作为两种不相", [.5386, .2038, .8474, .2204], "heading"),
            ("干的认识能力来加以讨论。", [.1528, .23, .8474, .245], "heading"),
            ("①注释第一条", [.1528, .45, .84, .462]),
            ("这是延续的注释。", [.1528, .468, .84, .48]),
            ("⑳另一条注释。", [.1528, .486, .84, .498]),
            ("接下来是恢复正常字号的主体。", [.1528, .505, .84, .52]),
        )
        result, _ = build_reflow_page(page)
        assert [b.kind for b in result.blocks] == ["paragraph", "footnote", "footnote", "paragraph"]
        assert result.blocks[0].text.startswith("这种意图") and "引线。①人们" in result.blocks[0].text
        assert result.blocks[1].text == "①注释第一条这是延续的注释。"


def test_heading_caps_and_toc_exceptions():
    page = _page(*[("小标题", [.15, .2 + i*.02, .32, .216 + i*.02], "heading") for i in range(4)])
    result, _ = build_reflow_page(page)
    assert result.blocks[0].kind == "paragraph" and result.blocks[0].level == 0
    page = _page(("第三章\n97", [.15, .09, .52, .135], "heading"))
    assert build_reflow_page(page)[0].blocks[0].kind == "heading"
    title = "章标题" * 32
    page = _page((title, [.1, .25, .88, .274], "heading"))
    assert build_reflow_page(page)[0].blocks[0].kind == "paragraph"
    assert build_reflow_page(page, toc_titles_on_page={title})[0].blocks[0].kind == "heading"


def test_dot_leaders_reassemble_each_entry_without_cross_page_continuation():
    page = _page(
        ("第一章", [.176, .201, .31, .216]),
        ("......", [.34, .20, .81, .216]),
        ("12", [.85, .20, .89, .216]),
        ("第二章………24", [.176, .227, .89, .243]),
        ("第三章. . . . 36\n第四章………。48", [.176, .254, .89, .286]),
    )
    result, mid = build_reflow_page(page, prev_ended_mid_sentence=True)
    assert [b.text.replace(" ", "") for b in result.blocks] == [
        "第一章......12", "第二章………24", "第三章....36", "第四章………。48",
    ]
    assert not mid and all(b.kind == "paragraph" and not b.continued_from_prev for b in result.blocks)


def test_legacy_bookpack_readonly_ranges_and_matching(local):
    from test_file_import import sample
    from app.pipelines.ocr_reading import selection_matches
    from app.schemas.bookpack import PagesDocument

    bid = send(local, sample()).raise_for_status().json()["book_id"]
    store = PackStore(get_settings())
    manifest = store.get_manifest(bid)
    manifest.primary_doc.page_count = 33
    store.save_manifest(manifest)
    page = _page(
        ("这里要提到特拉松修道", [.129, .17, .87, .186]),
        ("Axix", [.8985, .1846, .9234, .1938]),
        ("院长所说的那句话", [.129, .197, .87, .213]),
    )
    pages = [page.model_copy(update={"page_num": i}) for i in range(1, 34)]
    pages[1] = _page(("到这里结束。", [.129, .17, .87, .186])).model_copy(update={"page_num": 2})
    legacy = PagesDocument(page_count=33, pages=pages)
    store.save_pages(bid, legacy)
    path = store.pack_dir(bid) / "primary/pages.json"
    before = path.read_bytes()
    url = f"/api/v1/books/{bid}/reflow"
    response = local.get(url + "?start=1&end=100").raise_for_status()
    assert response.headers["cache-control"] == "private, no-store"
    data = response.json()
    assert len(data) == 30 and data[0]["blocks"][0]["margin_markers"] == ["Axix"]
    assert data[1]["blocks"][0]["continued_from_prev"]
    assert not data[2]["blocks"][0]["continued_from_prev"]
    assert local.get(url + "?start=2&end=1").json() == data[1:2]
    assert local.get(url + "?start=99").json()[0]["page_num"] == 33
    assert local.get(url + "?start=0").status_code == local.get(url + "?end=0").status_code == 422
    assert local.get(url + "?slot=invalid").status_code == 422
    assert path.read_bytes() == before
    assert selection_matches(legacy, "特拉松修道院长")
    assert not selection_matches(legacy, "特拉松修道院长错误文本")


def test_sort_inside_columns_no_duplicate_center_and_real_word_hyphen():
    from app.ingest.pdf_extractor import _sort_blocks_reading_order

    page = _page(
        ("全宽标题", [.1, .1, .9, .13]),
        ("conscious", [.28, .2, .46, .216]),
        ("self-", [.1, .201, .28, .216]),
        ("左下", [.1, .23, .46, .246]),
        ("右上", [.54, .2, .88, .216]),
        ("右下", [.54, .23, .88, .246]),
        ("①", [.47, .199, .485, .212]),
    )
    ordered = _sort_blocks_reading_order([b.model_dump() for b in page.blocks], 1)
    assert [b["text"] for b in ordered] == ["全宽标题", "self-", "conscious", "①", "左下", "右上", "右下"]
    result, _ = build_reflow_page(page)
    assert result.blocks[1].text.startswith("self-conscious")


def test_unknown_small_outer_marker_and_small_inline_reference():
    page = _page(
        ("这是一行足够宽的正文", [.129, .2, .87, .216]),
        ("页边注", [.02, .211, .095, .222]),
        ("(A189/B234)", [.874, .23, .97, .24]),
        ("Pro 4:310", [.875, .26, .97, .27]),
        ("〔A189/B234〕", [.875, .29, .97, .30]),
    )
    result, _ = build_reflow_page(page)
    assert result.blocks[0].margin_markers == ["页边注"]
    assert all(t in "".join(b.text for b in result.blocks) for t in ("(A189/B234)", "Pro 4:310", "〔A189/B234〕"))


def test_header_without_line_break_and_toc_roman_page_label():
    page = _page(
        ("论主体性的统一 97", [.6812, .0982, .8514, .1405]),
        ("导论………", [.17, .2, .77, .216]),
        ("iv", [.85, .201, .89, .214]),
        ("第二章......18", [.17, .23, .89, .246]),
    )
    result, _ = build_reflow_page(page)
    assert [b.text.replace(" ", "") for b in result.blocks] == ["导论………iv", "第二章......18"]
    assert not any(b.margin_markers for b in result.blocks)


def test_paired_ab_margin_markers_trimmed_footnote_body_and_inter_para_anchor():
    # Covers Allison p.279 inter-para anchor & Kant p.18/p.56 paired A/B + trimmed footnote body
    page = _page(
        ("上一自然段在此结束。", [.1292, .49, .8641, .506]),
        ("原 244", [.8992, .520, .9395, .530]),
        ("因此，在类比中，新的论证从这里展开。", [.174, .540, .8686, .556]),
        ("原 118\nAxxi\n我希望亲自交付这样一套体系，", [.174, .780, .9234, .810], "footnote"),
        ("A19/B33", [.8985, .820, .9390, .830]),
        ("无论认识同对象发生什么关系。", [.1292, .820, .8686, .836]),
    )
    result, _ = build_reflow_page(page)
    p1, p2, p3 = result.blocks
    assert p1.margin_markers == []
    assert p2.kind == "paragraph" and p2.margin_markers == ["原 244"]
    assert p3.kind == "paragraph" and "我希望亲自交付" in p3.text and "无论认识同对象" in p3.text
    assert p3.margin_markers == ["原 118", "Axxi", "A19/B33"]


def test_lower_page_circled_footnote_inflated_height_and_prose_with_period_heading():
    page = _page(
        ("注对于“预先提醒”就是“必须的”（B29）。然而很清楚可以看出的是，这", [.1528, .55, .8476, .5665], "heading"),
        ("个预先提醒仅涉及知识枝干的双重性。", [.1528, .574, .8049, .5875]),
        ("① 恩斯特·卡西尔：“康德与形而上学问题，”卷36。", [.1853, .830, .8479, .8466]),
        ("尔的康德诠释，”《逻各斯》卷21，1932 年。", [.2071, .848, .8511, .859], "footnote"),
        ("A426/B454\n原 483", [.0673, .590, .9651, .601]),
    )
    result, _ = build_reflow_page(page)
    assert [b.kind for b in result.blocks] == ["paragraph", "footnote"]
    assert "然而很清楚可以看出的是，这个预先提醒" in result.blocks[0].text
    assert result.blocks[0].margin_markers == ["A426/B454", "原 483"]
    assert result.blocks[1].text.startswith("① 恩斯特·卡西尔") and "尔的康德诠释" in result.blocks[1].text


def test_ocr_jitter_skew_hyphen_superscript_and_source_ids():
    # 1) Vision 48% height jitter on prose tail must NOT promote prose to heading,
    #    while multi-line heading with 16.4% jitter MUST merge into one heading.
    p = PageData(
        page_num=20,
        page_label="20",
        width_pt=460,
        height_pt=640,
        text="",
        blocks=[
            PageBlock(block_id="h1", text="Chapter 1 An Introduction", bbox=[0.11, 0.14, 0.72, 0.174]),
            PageBlock(block_id="h2", text="to the Problem", bbox=[0.11, 0.184, 0.42, 0.213]),
            PageBlock(block_id="p1", text="This study defends transcendental idealism with ob-", bbox=[0.12, 0.26, 0.88, 0.278]),
            PageBlock(block_id="p2", text="scures, a two-", bbox=[0.105, 0.29, 0.30, 0.308]),
            PageBlock(block_id="p2b", text="aspect reading from", bbox=[0.31, 0.29, 0.86, 0.308]),
            # 48% taller single line inside prose due to Vision bbox jitter + closing quote & superscript 2
            PageBlock(block_id="p3", text='the publishers and Library modesty."2', bbox=[0.103, 0.32, 0.86, 0.347]),
            PageBlock(block_id="p4", text="Another new paragraph begins cleanly here.", bbox=[0.15, 0.38, 0.78, 0.398]),
        ],
    )
    ref, ends_mid = build_reflow_page(p, source="ocr_machine")
    assert ends_mid is False
    headings = [b for b in ref.blocks if b.kind == "heading"]
    assert len(headings) == 1
    assert headings[0].text == "Chapter 1 An Introduction to the Problem"

    paras = [b for b in ref.blocks if b.kind == "paragraph"]
    assert len(paras) == 2
    assert "obscures" in paras[0].text
    assert "two-aspect" in paras[0].text
    assert 'Library modesty."2' in paras[0].text
    # Same-line merged blocks keep all source_block_ids
    assert {"p2", "p2b", "p3"}.issubset(set(paras[0].source_block_ids))


def test_dotless_toc_page_role_and_entry_grouping():
    p = PageData(
        page_num=7,
        page_label="7",
        width_pt=460,
        height_pt=640,
        text="",
        blocks=[
            PageBlock(block_id="c0", text="Contents", bbox=[0.12, 0.10, 0.35, 0.135]),
            PageBlock(block_id="c1", text="4 Discursivity and Judgment, 77", bbox=[0.12, 0.18, 0.78, 0.198]),
            PageBlock(block_id="c2", text="5 Critique of the Aesthetic", bbox=[0.12, 0.21, 0.75, 0.228]),
            PageBlock(block_id="c3", text="of Judgment, 202", bbox=[0.16, 0.235, 0.50, 0.253]),
            PageBlock(block_id="c4", text="Notes, 449", bbox=[0.12, 0.27, 0.40, 0.288]),
        ],
    )
    ref, _ = build_reflow_page(p, source="ocr_machine")
    assert ref.page_role == "toc"
    texts = [b.text for b in ref.blocks if b.kind != "heading"]
    assert len(texts) == 3
    assert "4 Discursivity and Judgment, 77" in texts[0]
    assert "5 Critique of the Aesthetic of Judgment, 202" in texts[1]
    assert "Notes, 449" in texts[2]


def test_edge_decorated_page_numbers_filtered_without_affecting_body():
    p = PageData(
        page_num=12,
        page_label="12",
        width_pt=460,
        height_pt=640,
        text="",
        blocks=[
            PageBlock(block_id="h0", text="p. 12", bbox=[0.44, 0.04, 0.56, 0.065]),
            PageBlock(block_id="b1", text="这是正文第一段，包含第 12 页的交叉引用说明。", bbox=[0.12, 0.22, 0.86, 0.25]),
            PageBlock(block_id="b2", text="第 12 页", bbox=[0.12, 0.45, 0.30, 0.475]),
            PageBlock(block_id="f1", text="— 12 —", bbox=[0.42, 0.92, 0.58, 0.945]),
            PageBlock(block_id="f2", text="· 12 ·", bbox=[0.42, 0.95, 0.58, 0.975]),
        ],
    )
    ref, _ = build_reflow_page(p, source="ocr_machine")
    joined = "\n".join(b.text for b in ref.blocks)
    assert "p. 12" not in joined
    assert "— 12 —" not in joined
    assert "· 12 ·" not in joined
    assert "这是正文第一段，包含第 12 页的交叉引用说明。" in joined
    assert "第 12 页" in joined  # body-region text is preserved


def test_long_running_header_filtered_in_top_margin():
    p = PageData(
        page_num=50,
        page_label="50",
        width_pt=450,
        height_pt=650,
        text="",
        blocks=[
            PageBlock(
                block_id="h0",
                text="Transcendental Realism, Transcendental Idealism",
                bbox=[0.424, 0.057, 0.879, 0.070],
            ),
            PageBlock(block_id="h1", text="33", bbox=[0.907, 0.057, 0.934, 0.068]),
            PageBlock(
                block_id="b1",
                text="be discerned in virtually all of his pre-critical writings.",
                bbox=[0.048, 0.108, 0.881, 0.132],
            ),
        ],
    )
    ref, _ = build_reflow_page(p, source="ocr_machine")
    joined = "\n".join(b.text for b in ref.blocks)
    assert "Transcendental Realism, Transcendental Idealism" not in joined
    assert "be discerned in virtually all of his pre-critical writings." in joined


def test_numbered_bilingual_section_heading_with_parentheses():
    p = PageData(
        page_num=154,
        page_label="154",
        width_pt=450,
        height_pt=650,
        text="",
        blocks=[
            PageBlock(
                block_id="p0",
                text="的必然性所给出的实质论证具有更为核心的意义。而当下亟需论证的关键问题在于：纯粹知性概念如何使经验对象的认识得以现实可能。",
                bbox=[0.12, 0.25, 0.88, 0.28],
            ),
            PageBlock(
                block_id="h1",
                text="9.1.2 论一般先验判断力 (A132/B171 – A136/B175) 9.1.2 Von der transzendentalen",
                bbox=[0.12, 0.34, 0.88, 0.365],
            ),
            PageBlock(
                block_id="h2",
                text="Urteilskraft überhaupt (A132/B171 – A136/B175)",
                bbox=[0.12, 0.372, 0.65, 0.397],
            ),
            PageBlock(
                block_id="p1",
                text="第二卷乃是“一套针对判断力（Urteilskraft）的法规（Kanon）……它教导判断力将知性概念运用于现象之上”（A131/B170）。",
                bbox=[0.12, 0.44, 0.88, 0.47],
            ),
        ],
    )
    ref, _ = build_reflow_page(p, source="native")
    headings = [b for b in ref.blocks if b.kind == "heading"]
    paras = [b for b in ref.blocks if b.kind == "paragraph"]
    assert len(headings) == 1
    assert "9.1.2 论一般先验判断力" in headings[0].text
    assert "Urteilskraft überhaupt" in headings[0].text
    assert len(paras) == 2
    assert paras[0].text.startswith("的必然性所给出的实质论证")
    assert paras[1].text.startswith("第二卷乃是")

