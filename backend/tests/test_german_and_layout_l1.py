"""L1 regression tests for German hyphenation, AA/GA/GW margin markers, and superscript footnotes."""
from __future__ import annotations

from app.ingest.notes_resolver import resolve_page_notes
from app.ingest.reading_order import reading_columns
from app.ingest.reflow import (
    _Line,
    _clean_lines,
    _physical_lines,
    _to_lines,
    build_reflow_page,
    join_hyphenated_text,
)
from app.schemas.bookpack import (
    InlineStyleSpan,
    PageBlock,
    PageData,
    PagesDocument,
    ReflowBlock,
    TocDocument,
)


def test_german_umlaut_soft_hyphen_and_suspended_compound_joining() -> None:
    # German umlaut & sharp-s lowercase continuation -> strip hyphen and join
    assert join_hyphenated_text("Möglich-", "keit")[0] == "Möglichkeit"
    assert join_hyphenated_text("Bewußt-", "sein")[0] == "Bewußtsein"
    assert join_hyphenated_text("über-", "haupt")[0] == "überhaupt"
    assert join_hyphenated_text("Gegen-", "stand")[0] == "Gegenstand"
    # Existing English hard compound prefix ("trans") stays hyphenated
    assert join_hyphenated_text("trans-", "cendental")[0] == "trans-cendental"

    # Soft hyphen U+00AD -> always strip and join directly
    merged, offset, stripped = join_hyphenated_text("Vernunft\u00ad", "begriff")
    assert merged == "Vernunftbegriff"
    assert stripped is True
    assert offset == len("Vernunft")

    # German suspended compound before conjunction -> keep hyphen + space
    assert join_hyphenated_text("Vor-", "und Nachsatz")[0] == "Vor- und Nachsatz"
    assert join_hyphenated_text("Geistes-", "oder Naturwissenschaft")[0] == "Geistes- oder Naturwissenschaft"

    # Capitalized German compound & acronyms -> keep hyphen
    assert join_hyphenated_text("Subjekt-", "Objekt")[0] == "Subjekt-Objekt"
    assert join_hyphenated_text("Kant-", "Forschung")[0] == "Kant-Forschung"
    assert join_hyphenated_text("GLGE-", "Test")[0] == "GLGE-Test"


def test_physical_lines_reuses_join_hyphenated_text() -> None:
    ln1 = _Line("b1", "paragraph", "Möglich-", 0.10, 0.20, 0.30, 0.22)
    ln2 = _Line("b2", "paragraph", "keit", 0.31, 0.20, 0.42, 0.22)
    out = _physical_lines([ln1, ln2])
    assert len(out) == 1
    assert out[0].text == "Möglichkeit"


def test_academic_margin_markers_exempt_from_header_footer_stripping() -> None:
    # Put AA III 108 near top header band (y1=0.06) and GW 9, 12 near bottom footer band (y0=0.92),
    # plus normal body lines and duplicate margin marker across two paragraphs.
    raw = [
        _Line("m1", "paragraph", "AA III 108", 0.01, 0.04, 0.09, 0.06),
        _Line("b1", "paragraph", "Die transzendentale Einheit der Apperzeption ist objektiv.", 0.12, 0.15, 0.85, 0.17),
        _Line("m2", "paragraph", "GA I/2, 255", 0.87, 0.15, 0.96, 0.17),
        _Line("b2", "paragraph", "Zweiter Absatz mit eigener Belegstelle im Textfluss.", 0.12, 0.40, 0.85, 0.42),
        _Line("m3", "paragraph", "GA I/2, 255", 0.87, 0.40, 0.96, 0.42),
        _Line("m4", "paragraph", "GW 9, 12", 0.01, 0.92, 0.09, 0.94),
        _Line("m5", "paragraph", "B 131", 0.87, 0.92, 0.95, 0.94),
    ]
    markers: list[tuple[float, float, str]] = []
    kept = _clean_lines(raw, set(), markers)
    marker_texts = [t for _, _, t in markers]
    assert "AA III 108" in marker_texts
    assert "GW 9, 12" in marker_texts
    assert "B 131" in marker_texts
    assert marker_texts.count("GA I/2, 255") == 2
    assert len(kept) == 2

    # Build full reflow page and verify duplicate GA I/2, 255 attaches to both distinct blocks
    pg = PageData(
        page_num=1,
        page_label="1",
        width_pt=420.0,
        height_pt=595.0,
        text="",
        blocks=[
            PageBlock(block_id="b1", kind="paragraph", text=raw[1].text, bbox=[0.12, 0.15, 0.85, 0.17]),
            PageBlock(block_id="m2", kind="paragraph", text="GA I/2, 255", bbox=[0.87, 0.15, 0.96, 0.17]),
            PageBlock(block_id="b2", kind="paragraph", text=raw[3].text, bbox=[0.12, 0.40, 0.85, 0.42]),
            PageBlock(block_id="m3", kind="paragraph", text="GA I/2, 255", bbox=[0.87, 0.40, 0.96, 0.42]),
        ],
    )
    rp, _ = build_reflow_page(pg)
    assert len(rp.blocks) == 2
    assert "GA I/2, 255" in rp.blocks[0].margin_markers
    assert "GA I/2, 255" in rp.blocks[1].margin_markers


def test_superscript_footnote_markers_exact_matching_and_no_false_positives() -> None:
    body_text = "Formel x2 im Jahr 1781 und Beleg39 sowie Anmerkung* hier."
    blk = ReflowBlock(
        block_id="p1-r1",
        kind="paragraph",
        text=body_text,
        bbox=[0.1, 0.1, 0.9, 0.2],
        inline_styles=[
            InlineStyleSpan(start=body_text.index("2"), end=body_text.index("2") + 1, style="sup"),
            InlineStyleSpan(start=body_text.index("39"), end=body_text.index("39") + 2, style="sup"),
            InlineStyleSpan(start=body_text.index("*"), end=body_text.index("*") + 1, style="sup"),
        ],
    )
    fn_blk = ReflowBlock(
        block_id="p1-fn1",
        kind="footnote",
        text="39 Vgl. Kant, KrV B 132.\n* Anmerkung des Herausgebers.",
        bbox=[0.1, 0.8, 0.9, 0.9],
    )
    pages_doc = PagesDocument(
        doc_slot="primary",
        page_count=1,
        pages=[PageData(page_num=1, page_label="1", width_pt=420, height_pt=595, text=body_text)],
    )
    notes = resolve_page_notes(
        book_id="test",
        source_sha256="sha",
        page_num=1,
        reflow_blocks=[blk, fn_blk],
        pages_doc=pages_doc,
        toc=TocDocument(doc_slot="primary", nodes=[]),
    )
    by_label = {n.label: n for n in notes}
    assert "39" in by_label
    assert "*" in by_label
    # Mathematical superscript "2" has no footnote definition -> must NOT be falsely emitted
    assert "2" not in by_label
    assert by_label["39"].block_id == "p1-r1"
    assert body_text[by_label["39"].char_start : by_label["39"].char_end] == "39"
    assert body_text[by_label["*"].char_start : by_label["*"].char_end] == "*"
    assert "KrV B 132" in by_label["39"].text
    assert "Herausgebers" in by_label["*"].text


def test_two_column_page_with_multi_line_abstract_does_not_interleave_or_mislabel_quote() -> None:
    blocks = [
        # Top-right narrow 2-line journal header tags (y1 slightly above 0.085)
        PageBlock(block_id="h1", kind="paragraph", text="学术\nAcademic", bbox=[0.77, 0.063, 0.827, 0.092]),
        PageBlock(block_id="h2", kind="paragraph", text="2017-23\n半月刊", bbox=[0.852, 0.063, 0.91, 0.091]),
        # Left-aligned title & author
        PageBlock(block_id="t1", kind="heading", text="伦理和道德的张力", bbox=[0.11, 0.229, 0.446, 0.266]),
        PageBlock(block_id="t2", kind="paragraph", text="■ 先 刚", bbox=[0.11, 0.282, 0.19, 0.295]),
        # Multi-line spanning abstract + keywords + bio (>= 6 spanning lines)
        PageBlock(
            block_id="a1",
            kind="paragraph",
            text="摘 要在古希腊和罗马，“伦理”和“道德”原本都是指历史传承下",
            bbox=[0.226, 0.370, 0.793, 0.385],
        ),
        PageBlock(
            block_id="a2",
            kind="paragraph",
            text="来的伦常习俗或生活方式。近代以来，随着“个人”“自由”",
            bbox=[0.332, 0.391, 0.793, 0.405],
        ),
        PageBlock(
            block_id="a3",
            kind="paragraph",
            text="等观念的兴起，康德明确区分伦理和道德，认为后者才是人的",
            bbox=[0.332, 0.411, 0.793, 0.425],
        ),
        PageBlock(
            block_id="a4",
            kind="paragraph",
            text="自我意识和自由的真正体现。黑格尔克服了康德制造出的这个",
            bbox=[0.332, 0.431, 0.793, 0.445],
        ),
        PageBlock(
            block_id="a5",
            kind="paragraph",
            text="分裂，他一方面指出伦理是真正的现实性，另一方面把康德推",
            bbox=[0.332, 0.451, 0.793, 0.465],
        ),
        PageBlock(
            block_id="a6",
            kind="paragraph",
            text="崇的道德自由融入到其中。",
            bbox=[0.332, 0.471, 0.536, 0.486],
        ),
        PageBlock(
            block_id="k1",
            kind="paragraph",
            text="关 键 词伦理；道德；现实性",
            bbox=[0.226, 0.498, 0.485, 0.512],
        ),
        PageBlock(
            block_id="bio",
            kind="paragraph",
            text="作者简介先刚，北京大学哲学系，教授，博士生导师",
            bbox=[0.226, 0.525, 0.654, 0.539],
        ),
        # Lower two-column body (left: x=0.11..0.485, right: x=0.535..0.91)
        PageBlock(block_id="l1", kind="heading", text="一、古希腊和罗马的伦理观念", bbox=[0.17, 0.642, 0.425, 0.658]),
        PageBlock(block_id="l2", kind="paragraph", text="在哲学和伦理学里面，甚至在日常生活里面，", bbox=[0.142, 0.689, 0.485, 0.702]),
        PageBlock(block_id="l3", kind="paragraph", text="“伦理”和“道德”都是一对经常被混淆使用的术语。", bbox=[0.11, 0.712, 0.485, 0.725]),
        PageBlock(block_id="l4", kind="paragraph", text="这个混淆有其客观依据，源于古希腊与拉丁传统。", bbox=[0.11, 0.735, 0.485, 0.749]),
        PageBlock(block_id="r1", kind="paragraph", text="和罗马人关于善和美德的观念如果不考虑反对意见，", bbox=[0.535, 0.642, 0.91, 0.655]),
        PageBlock(block_id="r2", kind="paragraph", text="可以说绝大多数希腊人和罗马人都坚持朴素信念。", bbox=[0.535, 0.665, 0.91, 0.679]),
        PageBlock(block_id="r3", kind="paragraph", text="凡是伦常习俗规定为善的东西就是善的。", bbox=[0.535, 0.689, 0.91, 0.702]),
        # Narrow 2-line corner tag inside right column (must not be mislabeled as quote)
        PageBlock(block_id="rtag", kind="paragraph", text="栏目\n标识", bbox=[0.84, 0.750, 0.905, 0.778]),
    ]
    pg = PageData(
        page_num=1,
        page_label="1",
        width_pt=595.0,
        height_pt=842.0,
        text="",
        blocks=blocks,
    )
    markers: list[tuple[float, float, str]] = []
    raw = _to_lines(pg.blocks, markers)
    kept = _clean_lines(raw, set(), markers)
    cols = reading_columns(kept, 1, lambda ln: ln.box, lambda ln: ln.text)
    assert len(cols) == 3

    rp, _ = build_reflow_page(pg)
    all_text = "\n".join(b.text for b in rp.blocks)
    # Top-right journal header tags must be filtered out and never emitted as quote
    assert "Academic" not in all_text
    assert "半月刊" not in all_text
    # Narrow 2-line corner tag inside right column and all two-column body blocks must not be mislabeled as quote
    assert not any(
        b.kind == "quote" and (b.bbox[1] >= 0.60 or b.bbox[1] < 0.15)
        for b in rp.blocks
    )

    # Left-column prose and right-column prose must stay contiguous without interleaving
    left_idx = next(i for i, b in enumerate(rp.blocks) if "甚至在日常生活里面" in b.text)
    right_idx = next(i for i, b in enumerate(rp.blocks) if "和罗马人关于善和美德" in b.text)
    assert left_idx < right_idx
    assert "经常被混淆使用的术语" in rp.blocks[left_idx].text
    assert "大多数希腊人和罗马人" in rp.blocks[right_idx].text
    assert rp.blocks[right_idx].kind == "paragraph"

