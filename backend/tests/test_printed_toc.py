"""Tests for shared printed TOC parsing, heading noise filtering, and TOC rebuild sync."""
from __future__ import annotations

import hashlib
from pathlib import Path

from app.config import get_settings
from app.ingest.pdf_extractor import _build_toc_tree, _detect_heading_level, flatten_toc
from app.ingest.printed_toc import (
    TocLine,
    build_printed_toc_from_pages,
    parse_printed_toc_page,
)
from app.ingest.reflow import build_reflow_page
from app.pipelines.ocr_toc import rebuild_ocr_toc
from app.pipelines.page_ocr import OcrLine, PageOcr
from app.schemas.bookpack import (
    PAGE_EXTRACTION_VERSION,
    BookManifest,
    DocSlotInfo,
    PageBlock,
    PageData,
    PagesDocument,
    TocDocument,
    TocNode,
)
from app.storage.pack_store import PackStore, atomic_write_json, utc_now_iso
from app.storage.page_integrity import payload_digest


def _timaeus_p5_lines() -> list[TocLine]:
    """Synthetic p.5 geometry matching Timaeus (1794) Inhalt with tall OCR box & 3 indent levels."""
    return [
        TocLine("Inhalt", (0.122, 0.090, 0.189, 0.109)),
        TocLine("VII", (0.828, 0.171, 0.855, 0.186)),
        TocLine("Vorwort", (0.122, 0.172, 0.210, 0.188)),
        TocLine("115", (0.825, 0.389, 0.856, 0.404)),
        TocLine("175", (0.826, 0.528, 0.856, 0.543)),
        TocLine("Verzeichnis der Siglen, Zeichen, Abkürzungen", (0.123, 0.520, 0.582, 0.541)),
        TocLine("V", (0.840, 0.876, 0.855, 0.891)),
        TocLine("Hermann Krings: Genesis und Materie — Zur Bedeutung", (0.123, 0.366, 0.686, 0.387)),
        TocLine("der »Timaeus«-Handschrift für Schellings Naturphilosophie . .", (0.122, 0.378, 0.750, 0.408)),
        TocLine("Register . . .", (0.123, 0.411, 0.293, 0.451)),
        TocLine("Bibliographie", (0.151, 0.446, 0.288, 0.462)),
        TocLine("Personenregister", (0.151, 0.466, 0.314, 0.482)),
        TocLine("Sachregister .", (0.151, 0.474, 0.298, 0.505)),
        TocLine("1", (0.846, 0.213, 0.853, 0.225)),
        TocLine("3", (0.845, 0.231, 0.855, 0.245)),
        TocLine("3", (0.845, 0.251, 0.855, 0.265)),
        TocLine("13", (0.836, 0.271, 0.855, 0.285)),
        TocLine("23", (0.834, 0.291, 0.856, 0.305)),
        TocLine("77", (0.834, 0.311, 0.855, 0.325)),
        TocLine("105", (0.824, 0.330, 0.855, 0.345)),
        TocLine("157", (0.826, 0.429, 0.857, 0.444)),
        TocLine("159", (0.826, 0.449, 0.857, 0.463)),
        TocLine("165", (0.826, 0.469, 0.857, 0.483)),
        TocLine("167", (0.826, 0.488, 0.857, 0.503)),
        TocLine("»Timaeus vol. IX. ed. Bip«", (0.121, 0.210, 0.385, 0.227)),
        # Tall bbox overlapping vertically with previous line — must NOT merge with same x-range
        TocLine("Editorischer Bericht", (0.151, 0.211, 0.385, 0.253)),
        TocLine("Zur Edition des Textes", (0.179, 0.247, 0.433, 0.268)),
        TocLine("Zur Entstehungsgeschichte des Textes", (0.179, 0.268, 0.578, 0.287)),
        TocLine("Text", (0.150, 0.288, 0.217, 0.308)),
        TocLine("Erklärende Anmerkungen", (0.151, 0.307, 0.434, 0.327)),
        TocLine("Stellenkonkordanzen Schelling-Platon und Platon-Schelling", (0.151, 0.326, 0.736, 0.347)),
    ]


def test_timaeus_p5_printed_toc_recovers_14_entries_3_levels_and_dual_offsets() -> None:
    pages: dict[int, list[TocLine]] = {
        5: _timaeus_p5_lines(),
        7: [
            TocLine("Vorwort", (0.105, 0.089, 0.22, 0.107)),
            TocLine("VII", (0.83, 0.881, 0.855, 0.897)),
        ],
        9: [TocLine("»Timaeus vol. IX. ed. Bip«", (0.109, 0.083, 0.45, 0.102))],
        11: [
            TocLine("Editorischer Bericht", (0.113, 0.085, 0.38, 0.104)),
            TocLine("Zur Edition des Textes", (0.113, 0.147, 0.40, 0.165)),
            TocLine("3", (0.83, 0.880, 0.85, 0.896)),
        ],
        31: [TocLine("23", (0.83, 0.880, 0.85, 0.896))],
        85: [TocLine("Erklärende Anmerkungen", (0.123, 0.078, 0.45, 0.100))],
        113: [
            TocLine("Stellenkonkordanzen Schelling — Platon", (0.108, 0.078, 0.70, 0.100)),
            TocLine("105", (0.81, 0.877, 0.844, 0.891)),
        ],
        165: [TocLine("Register", (0.113, 0.084, 0.24, 0.102))],
        183: [TocLine("175", (0.82, 0.880, 0.85, 0.895))],
    }

    toc_doc, offset, verified = build_printed_toc_from_pages(
        pages,
        184,
        doc_slot="primary",
        detect_heading_level_fn=_detect_heading_level,
        build_toc_tree_fn=_build_toc_tree,
        scan_limit=25,
        require_verified_offset=True,
    )
    assert verified is True
    assert offset == 8

    flat = flatten_toc(toc_doc.nodes)
    assert len(flat) == 14
    by_prefix = {n.title.split(":")[0].strip(): n for n in flat}
    assert by_prefix["Vorwort"].start_page == 7
    assert by_prefix["Vorwort"].level == 1
    assert by_prefix["»Timaeus vol. IX. ed. Bip«"].start_page == 9
    assert by_prefix["»Timaeus vol. IX. ed. Bip«"].level == 1
    assert by_prefix["Editorischer Bericht"].start_page == 11
    assert by_prefix["Editorischer Bericht"].level == 2
    assert by_prefix["Zur Edition des Textes"].start_page == 11
    assert by_prefix["Zur Edition des Textes"].level == 3
    assert by_prefix["Zur Entstehungsgeschichte des Textes"].start_page == 21
    assert by_prefix["Zur Entstehungsgeschichte des Textes"].level == 3
    assert by_prefix["Text"].start_page == 31
    assert by_prefix["Erklärende Anmerkungen"].start_page == 85
    assert by_prefix["Stellenkonkordanzen Schelling-Platon und Platon-Schelling"].start_page == 113
    assert by_prefix["Hermann Krings"].start_page == 123
    assert by_prefix["Register"].start_page == 165
    assert by_prefix["Register"].level == 1
    assert by_prefix["Bibliographie"].level == 2
    assert by_prefix["Verzeichnis der Siglen, Zeichen, Abkürzungen"].start_page == 183


def test_headerless_short_abbreviation_list_is_rejected_as_toc() -> None:
    lines = [
        TocLine("Abbr 4", (0.12, 0.20, 0.35, 0.22)),
        TocLine("Abbr 5", (0.12, 0.24, 0.35, 0.26)),
        TocLine("Abbr 6", (0.12, 0.28, 0.35, 0.30)),
        TocLine("Abbr 7", (0.12, 0.32, 0.35, 0.34)),
    ]
    is_toc, _ = parse_printed_toc_page(lines)
    assert is_toc is False


def test_detect_heading_level_rejects_concordance_and_bib_noise_but_keeps_real_headings() -> None:
    noisy = [
        "IV IX",
        "IX 302",
        "IX 308",
        "IV 24 7f IX 337",
        "IV 240",
        "IV 240J",
        "VII 284-287",
        "IX 301f",
        "38.6 Siehe Erkl. Anm. zu 30,32",
        "1903. S. 465-565. -► 124, 135, 152",
    ]
    for s in noisy:
        assert _detect_heading_level(s) is None, f"Should reject noise heading: {s!r}"

    valid = [
        ("I. Der Nous als eine Ursache der Weltentstehung", 1),
        ("II. Die Ananke (»Materie«) als elementare Mit-Ursache der Weltentstehung", 1),
        ("Vorwort", 1),
        ("第一章 先验感性论", 1),
        ("1.1 先验二元论", 2),
    ]
    for s, expected in valid:
        assert _detect_heading_level(s) == expected, f"Should keep valid heading: {s!r}"


def test_reflow_detects_german_inhalt_page_role_as_toc() -> None:
    blocks = [
        PageBlock(
            block_id=f"b{i}",
            kind="paragraph",
            text=ln.text,
            bbox=list(ln.bbox),
        )
        for i, ln in enumerate(_timaeus_p5_lines(), start=1)
    ]
    page = PageData(
        page_num=5,
        page_label="5",
        width_pt=444.0,
        height_pt=607.0,
        text="\n".join(ln.text for ln in _timaeus_p5_lines()),
        blocks=blocks,
    )
    rp, _ = build_reflow_page(page)
    assert rp.page_role == "toc"


def test_rebuild_ocr_toc_updates_pages_chapter_node_ids(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "packs"))
    get_settings.cache_clear()
    store = PackStore(get_settings())

    pdf = tmp_path / "scan.pdf"
    raw = b"%PDF-1.4 dummy"
    pdf.write_bytes(raw)
    sha = hashlib.sha256(raw).hexdigest()
    book_id = "sync-ch-id-book"
    now = utc_now_iso()

    manifest = BookManifest(
        book_id=book_id,
        title="Sync Chapter IDs",
        created_at=now,
        updated_at=now,
        primary_doc=DocSlotInfo(
            slot="primary",
            source_type="pdf",
            abs_path=str(pdf),
            sha256=sha,
            file_size_bytes=len(raw),
            page_count=10,
            language="de",
            has_text_layer=False,
            extracted_at=now,
        ),
    )
    store.save_manifest(manifest)
    store.save_toc(
        book_id,
        TocDocument(
            doc_slot="primary",
            nodes=[TocNode(node_id="stale-ch-99", title="旧章节", level=1, start_page=1, end_page=10)],
        ),
        slot="primary",
    )
    pages_doc = PagesDocument(
        doc_slot="primary",
        extractor_version=PAGE_EXTRACTION_VERSION,
        source_sha256=sha,
        page_count=10,
        pages=[
            PageData(
                page_num=i,
                page_label=str(i),
                width_pt=440,
                height_pt=600,
                text="",
                chapter_node_id="stale-ch-99",
                blocks=[],
            )
            for i in range(1, 11)
        ],
    )
    pages_doc.payload_sha256 = payload_digest(pages_doc)
    store.save_pages(book_id, pages_doc, slot="primary")

    ocr_root = store.ocr_root(book_id, "primary")
    atomic_write_json(
        ocr_root / "ocr" / "pages" / "2.json",
        PageOcr(
            version=1,
            source_sha256=sha,
            page_num=2,
            engine="vision",
            language="auto",
            created_at=now,
            lines=[
                OcrLine(text="Inhalt", bbox=(0.12, 0.08, 0.25, 0.11), confidence=0.98),
                OcrLine(text="Erstes Kapitel", bbox=(0.12, 0.20, 0.45, 0.23), confidence=0.98),
                OcrLine(text="1", bbox=(0.82, 0.20, 0.86, 0.23), confidence=0.98),
                OcrLine(text="Zweites Kapitel", bbox=(0.12, 0.26, 0.45, 0.29), confidence=0.98),
                OcrLine(text="5", bbox=(0.82, 0.26, 0.86, 0.29), confidence=0.98),
            ],
        ),
    )
    atomic_write_json(
        ocr_root / "ocr" / "pages" / "3.json",
        PageOcr(
            version=1,
            source_sha256=sha,
            page_num=3,
            engine="vision",
            language="auto",
            created_at=now,
            lines=[
                OcrLine(text="Erstes Kapitel", bbox=(0.12, 0.10, 0.45, 0.14), confidence=0.98),
                OcrLine(text="1", bbox=(0.82, 0.88, 0.86, 0.90), confidence=0.98),
            ],
        ),
    )

    res = rebuild_ocr_toc(store, book_id, "primary", scan_front_pages=False)
    assert res.source == "ocr_toc_pages"
    assert len(res.toc.nodes) == 2

    reloaded = store.get_pages(book_id, slot="primary")
    by_num = {p.page_num: p.chapter_node_id for p in reloaded.pages}
    assert by_num[3] == "ch-01"
    assert by_num[7] == "ch-02"
    assert "stale-ch-99" not in by_num.values()
