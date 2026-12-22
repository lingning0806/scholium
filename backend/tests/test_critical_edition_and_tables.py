"""Regression tests for critical-edition reflow (rules, margins, folios, apparatus) and multi-column tables."""
from __future__ import annotations

from app.ingest.reflow import build_reflow_page
from app.schemas.bookpack import PageBlock, PageData


def test_timaeus_p45_critical_edition_margins_long_footnote_apparatus_and_folio() -> None:
    page = PageData(
        page_num=45,
        page_label="45",
        width_pt=439.0,
        height_pt=602.0,
        text="critical edition sample",
        blocks=[
            PageBlock(block_id="p45-b01", kind="paragraph", bbox=[0.109, 0.083, 0.857, 0.170],
                      text="Natur umfaße, durch deren Anwendung auf die formlose Materie nicht\nnur einzelne Gegenstände hervorgebracht."),
            PageBlock(block_id="p45-b02", kind="paragraph", bbox=[0.879, 0.132, 0.899, 0.145], text="16."),
            PageBlock(block_id="p45-b04", kind="paragraph", bbox=[0.078, 0.179, 0.085, 0.189], text="5"),
            PageBlock(block_id="p45-b05", kind="paragraph", bbox=[0.109, 0.169, 0.856, 0.321],
                      text="In allen diesen Rüksichten also mußte Platon annehmen, daß jedem\nGegenstand eine ursprüngliche Idee im göttlichen Verstande entspreche."),
            PageBlock(block_id="p45-b06", kind="paragraph", bbox=[0.878, 0.175, 0.899, 0.188], text="14."),
            PageBlock(block_id="p45-b03", kind="paragraph", bbox=[0.072, 0.287, 0.085, 0.297], text="10"),
            PageBlock(block_id="p45-b07", kind="paragraph", bbox=[0.109, 0.373, 0.850, 0.417],
                      text="Der Welt demnach als Einem großen ζωον mußte Eine Idee im göttlichen\nVerstande zu Grunde liegen."),
            PageBlock(block_id="p45-b08", kind="paragraph", bbox=[0.072, 0.438, 0.084, 0.446], text="15"),
            PageBlock(block_id="p45-b09", kind="heading", bbox=[0.127, 0.426, 0.855, 0.449],
                      text="'»Πρώτον μεν σκεπτεον, sagt Plato im Philebus p. 216. °, ει τινας δει"),
            PageBlock(block_id="p45-b10", kind="paragraph", bbox=[0.071, 0.528, 0.084, 0.537], text="20"),
            PageBlock(block_id="p45-b11", kind="paragraph", bbox=[0.138, 0.446, 0.855, 0.539],
                      text="τοιαυτας είναι μονάδας ύπολαμβανειν, αληθώς ουσας."),
            PageBlock(block_id="p45-b12", kind="paragraph", bbox=[0.137, 0.536, 0.854, 0.703],
                      text="(mußten), dem menschlichen aber schreibt er nur die allgemeine\nForm solcher logischen Unterscheidung zu."),
            # Wide merged block holding left line num 25 + right manuscript folio 15.
            PageBlock(block_id="p45-b13", kind="paragraph", bbox=[0.070, 0.619, 0.895, 0.646], text="25\n15."),
            PageBlock(block_id="p45-b14", kind="paragraph", bbox=[0.070, 0.709, 0.084, 0.719], text="30"),
            PageBlock(block_id="p45-b15", kind="paragraph", bbox=[0.138, 0.700, 0.845, 0.739],
                      text="mit dem Ursprünge aller Wesen in seinem Verstände möglich geworden wären."),
            # Interleaved two-block apparatus region beneath horizontal divider y=0.772
            PageBlock(block_id="p45-b16", kind="footnote", bbox=[0.368, 0.767, 0.852, 0.842],
                      text="3 ihre] zuerst ihre wechselsei- 5 also] zuerst also ko\n9-10 Entstandnes u.] zuerst Entstandnes oder\n14 eine] zuerst eine Gattung oder eine Art"),
            PageBlock(block_id="p45-b17", kind="footnote", bbox=[0.107, 0.786, 0.400, 0.841],
                      text="1 die] zuerst die Materie\n7 sie] zuerst sie nicht erst\nVcrlohrengchendcs überhaupt"),
            PageBlock(block_id="p45-b18", kind="footnote", bbox=[0.108, 0.836, 0.227, 0.857], text="19 nur] nachtr."),
            PageBlock(block_id="p45-b19", kind="footnote", bbox=[0.277, 0.835, 0.517, 0.857], text="22 Form] zuerst Form dieser"),
            PageBlock(block_id="p45-b20", kind="paragraph", bbox=[0.824, 0.879, 0.845, 0.894], text="37"),
        ],
    )
    rp, _ = build_reflow_page(
        page,
        horizontal_rules=[(0.350, 0.11, 0.35), (0.772, 0.11, 0.20)],
    )
    all_text = "\n".join(b.text for b in rp.blocks)
    all_markers = {m for b in rp.blocks for m in b.margin_markers}

    # Folio 37 filtered out; margin markers rescued including 14., 15., 16. and 25
    assert not any(b.text.strip() == "37" for b in rp.blocks)
    for expected_m in ("5", "10", "15", "20", "25", "30", "14.", "15.", "16."):
        assert expected_m in all_markers, f"Missing margin marker {expected_m} in {all_markers}"
    assert not any(b.text.strip() in ("14.", "15.", "16.", "25 15.") for b in rp.blocks)

    # Rule at y=0.350 precedes prose ("Der Welt demnach...") — must NOT turn prose into footnote
    welt_blk = next(b for b in rp.blocks if "Der Welt demnach" in b.text)
    assert welt_blk.kind == "paragraph"

    # Long indented footnote starting at p45-b09 must stay continuous footnote (never heading)
    greek_blks = [b for b in rp.blocks if "Πρώτον" in b.text or "Ursprünge aller Wesen" in b.text]
    assert greek_blks and all(b.kind == "footnote" for b in greek_blks)
    assert not any(b.kind == "heading" for b in rp.blocks)

    # Apparatus rows are split inline and ordered 1 -> 3 -> 5 -> 7 -> 9-10 (+continuation) -> 14 -> 19 -> 22
    apparatus_blks = [b for b in rp.blocks if b.kind == "footnote" and b.bbox[1] >= 0.75]
    expected_heads = ["1 die]", "3 ihre]", "5 also]", "7 sie]", "9-10 Entstandnes u.]", "14 eine]", "19 nur]", "22 Form]"]
    assert len(apparatus_blks) == len(expected_heads), [b.text for b in apparatus_blks]
    for blk, head in zip(apparatus_blks, expected_heads):
        assert blk.text.startswith(head), f"Expected {head}, got {blk.text!r}"
    entstandnes = apparatus_blks[4].text
    assert "Vcrlohrengchendcs überhaupt" in entstandnes
    assert "Vcrlohrengchendcs überhaupt" not in apparatus_blks[5].text


def test_timaeus_p113_concordance_table_preserves_headings_and_eliminates_fake_headings() -> None:
    from app.ingest.notes_resolver import resolve_page_notes
    from app.schemas.bookpack import PagesDocument, TocDocument

    page = PageData(
        page_num=113,
        page_label="113",
        width_pt=439.0,
        height_pt=602.0,
        text="concordance",
        blocks=[
            PageBlock(block_id="b01", kind="heading", bbox=[0.108, 0.078, 0.848, 0.101],
                      text="Stellenkonkordanzen Schelling — Platon und Platon — Schelling"),
            PageBlock(block_id="b02", kind="heading", bbox=[0.108, 0.117, 0.336, 0.141],
                      text="I. Schelling — Platon1"),
            PageBlock(block_id="b03", kind="paragraph", bbox=[0.107, 0.163, 0.199, 0.190], text="Schelling\n(Seite, Zeile)"),
            PageBlock(block_id="b04", kind="paragraph", bbox=[0.267, 0.163, 0.362, 0.190], text="Bipontina\n(Band, Seite)"),
            PageBlock(block_id="b05", kind="paragraph", bbox=[0.487, 0.163, 0.577, 0.202], text="Bipontina\n(Stephanus)"),
            PageBlock(block_id="b06", kind="paragraph", bbox=[0.703, 0.162, 0.793, 0.201], text="Burnet\n(Stephanus)"),
            PageBlock(block_id="b07", kind="paragraph", bbox=[0.106, 0.245, 0.166, 0.373],
                      text="23, 3\n23, 6\n23, 24\n23, 27"),
            PageBlock(block_id="b09", kind="paragraph", bbox=[0.267, 0.248, 0.290, 0.263], text="IX"),
            PageBlock(block_id="b10", kind="paragraph", bbox=[0.304, 0.248, 0.381, 0.373],
                      text="303\n301 f\n304\n301 f"),
            PageBlock(block_id="b13", kind="paragraph", bbox=[0.486, 0.246, 0.599, 0.373],
                      text="28c 3f\n27d3 - 28a3\n29c 1f\n27d3 - 28a3"),
            PageBlock(block_id="b16", kind="paragraph", bbox=[0.702, 0.247, 0.816, 0.373],
                      text="28c 3-5\n27d5 - 28a4\n29c3\n27d5 - 28a4"),
            PageBlock(block_id="b18", kind="heading", bbox=[0.267, 0.393, 0.289, 0.427], text="IV\nIX"),
            PageBlock(block_id="b17", kind="paragraph", bbox=[0.106, 0.394, 0.157, 0.427], text="23, 30\n24, 2"),
            PageBlock(block_id="b19", kind="paragraph", bbox=[0.432, 0.394, 0.472, 0.427], text="Grg\nTim"),
            PageBlock(block_id="b20", kind="paragraph", bbox=[0.648, 0.393, 0.688, 0.427], text="Grg\nTim"),
            PageBlock(block_id="b21", kind="paragraph", bbox=[0.118, 0.469, 0.851, 0.600],
                      text="1 Die von Schelling genau identifizierten Platon-Stellen erscheinen in normaler Type."),
            PageBlock(block_id="b23", kind="footnote", bbox=[0.812, 0.877, 0.842, 0.891], text="105"),
        ],
    )
    rp, _ = build_reflow_page(
        page,
        toc_titles_on_page={"Stellenkonkordanzen Schelling-Platon und Platon-Schelling"},
        horizontal_rules=[(0.460, 0.11, 0.19)],
    )
    tables = [b for b in rp.blocks if b.kind == "table"]
    assert len(tables) == 1
    assert len(tables[0].table_rows) >= 5
    # Real headings split cleanly into two distinct hierarchy levels, fake IV IX heading eliminated
    headings = [b for b in rp.blocks if b.kind == "heading"]
    assert len(headings) == 2, [b.text for b in headings]
    assert headings[0].text == "Stellenkonkordanzen Schelling — Platon und Platon — Schelling"
    assert headings[0].level == 1
    assert headings[1].text == "I. Schelling — Platon1"
    assert headings[1].level == 2
    assert any(
        sp.style == "sup" and sp.start == len(headings[1].text) - 1 and sp.end == len(headings[1].text)
        for sp in headings[1].inline_styles
    ), f"Expected superscript '1' span in {headings[1].inline_styles!r}"
    assert not any("IV" in b.text and "IX" in b.text for b in headings)
    # Folio 105 filtered
    assert not any(b.text.strip() == "105" for b in rp.blocks)
    # Footnote beneath rule kept
    assert any(b.kind == "footnote" and "Die von Schelling" in b.text for b in rp.blocks)
    # Superscript marker '1' in heading resolves to interactive page_footnote note
    pages_doc = PagesDocument(doc_slot="primary", source_sha256="a" * 64, page_count=1, pages=[page])
    toc_doc = TocDocument(book_id="test", source_sha256="a" * 64, nodes=[])
    notes = resolve_page_notes(
        book_id="test",
        source_sha256="a" * 64,
        page_num=113,
        reflow_blocks=rp.blocks,
        pages_doc=pages_doc,
        toc=toc_doc,
    )
    assert len(notes) == 1
    assert notes[0].source == "page_footnote"
    assert notes[0].label == "1"
    assert "Die von Schelling" in notes[0].text


def test_wrapped_heading_merges_while_numbered_subheadings_split() -> None:
    wrapped = PageData(
        page_num=1,
        page_label="1",
        width_pt=439.0,
        height_pt=602.0,
        text="wrapped heading",
        blocks=[
            PageBlock(block_id="h1", kind="heading", bbox=[0.12, 0.10, 0.56, 0.125], text="Chapter 1 An Introduction"),
            PageBlock(block_id="h2", kind="heading", bbox=[0.12, 0.132, 0.38, 0.157], text="to the Problem"),
            PageBlock(block_id="p1", kind="paragraph", bbox=[0.12, 0.20, 0.85, 0.24],
                      text="This paragraph begins the main argument of the chapter with sufficient length."),
        ],
    )
    rp_w, _ = build_reflow_page(wrapped)
    w_headings = [b for b in rp_w.blocks if b.kind == "heading"]
    assert len(w_headings) == 1
    assert w_headings[0].text == "Chapter 1 An Introduction to the Problem"
    assert w_headings[0].level == 2

    for sub_title in ("I. First Section", "A. Alpha Part", "1.1 Subtopic Overview"):
        hier = PageData(
            page_num=2,
            page_label="2",
            width_pt=439.0,
            height_pt=602.0,
            text="hierarchical heading",
            blocks=[
                PageBlock(block_id="m1", kind="heading", bbox=[0.12, 0.10, 0.82, 0.128], text="Main Chapter Title"),
                PageBlock(block_id="s1", kind="heading", bbox=[0.12, 0.142, 0.45, 0.166], text=sub_title),
                PageBlock(block_id="p1", kind="paragraph", bbox=[0.12, 0.21, 0.85, 0.23],
                          text="Body text follows underneath the numbered subheading in normal type."),
                PageBlock(block_id="p2", kind="paragraph", bbox=[0.12, 0.24, 0.85, 0.26],
                          text="Another body line establishes normal baseline font height across the page."),
                PageBlock(block_id="p3", kind="paragraph", bbox=[0.12, 0.27, 0.85, 0.29],
                          text="Third body line ensures median line height reflects body prose rather than titles."),
            ],
        )
        rp_h, _ = build_reflow_page(hier)
        h_headings = [b for b in rp_h.blocks if b.kind == "heading"]
        assert len(h_headings) == 2, (sub_title, [b.text for b in h_headings])
        assert h_headings[0].text == "Main Chapter Title"
        assert h_headings[0].level == 1
        assert h_headings[1].text == sub_title
        assert h_headings[1].level == 2


def test_gutter_specks_removed_and_two_column_prose_never_becomes_table() -> None:
    # Two-column academic paper prose must never trigger table detection
    page = PageData(
        page_num=2,
        page_label="2",
        width_pt=595.0,
        height_pt=842.0,
        text="two column prose",
        blocks=[
            PageBlock(block_id="s1", kind="paragraph", bbox=[0.006, 0.20, 0.011, 0.21], text="ί"),
            PageBlock(block_id="s2", kind="paragraph", bbox=[0.006, 0.45, 0.010, 0.46], text="<"),
            PageBlock(block_id="l1", kind="paragraph", bbox=[0.08, 0.15, 0.47, 0.40],
                      text="在德国古典哲学的视域中，伦理与道德之间的张力构成了黑格尔法哲学的核心议题。\n这种张力并非简单的对立，而是在更高层次上获得扬弃与统一。"),
            PageBlock(block_id="l2", kind="paragraph", bbox=[0.08, 0.42, 0.47, 0.65],
                      text="正如康德的纯粹实践理性所揭示的那样，普遍法则的自律构成了道德的基础。\n然而单凭形式的自律尚不足以说明现实共同体中的制度生活。"),
            PageBlock(block_id="r1", kind="paragraph", bbox=[0.52, 0.15, 0.91, 0.40],
                      text="黑格尔在《法哲学原理》中通过伦理实体（Sittlichkeit）的概念完成了关键推进。\n家庭、市民社会与国家构成了自由得以现实化的三个环节。"),
            PageBlock(block_id="r2", kind="paragraph", bbox=[0.52, 0.42, 0.91, 0.65],
                      text="因此，从道德向伦理的过渡并不是对主体自由的取消，而是使其获得客观内容。\n这一论断至今仍是政治哲学讨论的重要起点。"),
        ],
    )
    rp, _ = build_reflow_page(page)
    assert not any(b.kind == "table" for b in rp.blocks)
    all_markers = {m for b in rp.blocks for m in b.margin_markers}
    assert "ί" not in all_markers
    assert "<" not in all_markers
    assert not any(b.text.strip() in ("ί", "<") for b in rp.blocks)


def test_mid_page_short_number_is_not_deleted_as_folio() -> None:
    page = PageData(
        page_num=10,
        page_label="10",
        width_pt=440.0,
        height_pt=600.0,
        text="body",
        blocks=[
            PageBlock(block_id="b1", kind="paragraph", bbox=[0.12, 0.15, 0.85, 0.22], text="第一段正文内容在这里结束。"),
            PageBlock(block_id="b2", kind="paragraph", bbox=[0.46, 0.28, 0.50, 0.30], text="42"),
            PageBlock(block_id="b3", kind="paragraph", bbox=[0.12, 0.36, 0.85, 0.44], text="第二段正文继续讨论这一命题。"),
        ],
    )
    rp, _ = build_reflow_page(page)
    assert any("42" in b.text for b in rp.blocks)


def test_detect_horizontal_rules_batch_and_pages_readonly_cache(tmp_path) -> None:
    import pymupdf as fitz
    from unittest.mock import patch

    from app.config import Settings
    from app.ingest import page_geometry
    from app.schemas.bookpack import BookManifest, DocSlotInfo, PagesDocument
    from app.storage.pack_store import PackStore

    # 1. Batch rule detector opens PDF at most once for uncached pages and serves hits from cache
    pdf_path = tmp_path / "rules.pdf"
    doc = fitz.open()
    for pno in range(3):
        pg = doc.new_page(width=400, height=600)
        if pno == 1:
            pg.draw_line(fitz.Point(40, 450), fitz.Point(160, 450), width=1.0)
    doc.save(str(pdf_path))
    doc.close()

    with page_geometry._RULE_CACHE_LOCK:
        page_geometry._RULE_CACHE.clear()
    open_calls = 0
    real_open = fitz.open

    def counting_open(*args, **kwargs):
        nonlocal open_calls
        open_calls += 1
        return real_open(*args, **kwargs)

    with patch.object(page_geometry.fitz, "open", side_effect=counting_open):
        first = page_geometry.detect_horizontal_rules_batch(pdf_path, [1, 2, 3])
        second = page_geometry.detect_horizontal_rules_batch(pdf_path, [1, 2, 3])
    assert open_calls == 1
    assert first[1] == [] and first[3] == []
    assert len(first[2]) == 1
    assert second == first

    # 2. get_pages_readonly reuses validated cache and invalidates on save_pages
    settings = Settings(SCHOLIUM_DATA_DIR=tmp_path / "packs")
    store = PackStore(settings)
    book_id = "cache-test-book"
    manifest = BookManifest(
        book_id=book_id,
        title="Cache Test",
        created_at="2026-12-23T00:00:00+08:00",
        updated_at="2026-12-23T00:00:00+08:00",
        primary_doc=DocSlotInfo(
            filename="sample.pdf",
            abs_path=str(pdf_path),
            sha256="a" * 64,
            file_size_bytes=pdf_path.stat().st_size,
            page_count=1,
            has_text_layer=True,
            extracted_at="2026-12-23T00:00:00+08:00",
        ),
    )
    store.save_manifest(manifest, update_index=False)
    pages_v1 = PagesDocument(
        doc_slot="primary",
        source_sha256="a" * 64,
        page_count=1,
        pages=[
            PageData(
                page_num=1,
                page_label="1",
                width_pt=400,
                height_pt=600,
                text="v1",
                blocks=[PageBlock(block_id="p1-b1", kind="paragraph", bbox=[0.1, 0.1, 0.8, 0.2], text="v1")],
            )
        ],
    )
    store.save_pages(book_id, pages_v1, slot="primary")
    r1 = store.get_pages_readonly(book_id, slot="primary")
    r2 = store.get_pages_readonly(book_id, slot="primary")
    assert r1 is r2
    assert r1.pages[0].text == "v1"

    pages_v2 = PagesDocument(
        doc_slot="primary",
        source_sha256="a" * 64,
        page_count=1,
        pages=[
            PageData(
                page_num=1,
                page_label="1",
                width_pt=400,
                height_pt=600,
                text="v2",
                blocks=[PageBlock(block_id="p1-b1", kind="paragraph", bbox=[0.1, 0.1, 0.8, 0.2], text="v2")],
            )
        ],
    )
    store.save_pages(book_id, pages_v2, slot="primary")
    r3 = store.get_pages_readonly(book_id, slot="primary")
    assert r3 is not r1
    assert r3.pages[0].text == "v2"
