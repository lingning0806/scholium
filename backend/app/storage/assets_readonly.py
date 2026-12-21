from __future__ import annotations

import json
import os
import re
import sqlite3
import stat
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import BaseModel

from app.storage.local_files import is_placeholder
from app.storage.term_packs import (
    TermPackStore,
    parse_md_memory_entries,
    parse_tsv_entries,
)
from app.config import Settings

_TERM_BANK_CACHE: dict[tuple, tuple[list[TermRecord], list[str], int]] = {}
_TERM_BANK_CACHE_MAX = 16
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

_ROMAN_MAP = {
    "I": 1,
    "II": 2,
    "III": 3,
    "IV": 4,
    "V": 5,
    "VI": 6,
    "VII": 7,
    "VIII": 8,
    "IX": 9,
    "X": 10,
    "XI": 11,
    "XII": 12,
    "XIII": 13,
    "XIV": 14,
    "XV": 15,
    "XVI": 16,
    "XVII": 17,
    "XVIII": 18,
    "XIX": 19,
    "XX": 20,
    "XXI": 21,
    "XXII": 22,
    "XXIII": 23,
    "XXIV": 24,
    "XXV": 25,
    "XXVI": 26,
    "XXVII": 27,
    "XXVIII": 28,
    "XXIX": 29,
}

_LIST_ENTRY_RE = re.compile(r"^\s*-\s+(.+?)[：:]\s*(.+)$")
_BACKTICK_RE = re.compile(r"`([^`]+)`")
_AA_RE = re.compile(r"\bAA\s+([IVX]+|\d+)\s*[,，]\s*(\d+)", re.IGNORECASE)
_GA_SW_RE = re.compile(
    r"\b(GA|SW)\s+([IVX]+|\d+)\s*[/,]\s*(\d+)\s*[,，]\s*(\d+)", re.IGNORECASE
)
_GW_RE = re.compile(r"\bGW\s+(\d+)\s*[,，]\s*(\d+)", re.IGNORECASE)
_KRV_RE = re.compile(r"\b(?:KrV|CPR)\s+([AB])\s*(\d+)", re.IGNORECASE)


def _is_readable_local_file(path: Path) -> bool:
    """检查文件存在且非 Google Drive 云端占位符（SF_DATALESS）。"""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return not is_placeholder(st) and not stat.S_ISLNK(getattr(st, "st_mode", 0)) and path.is_file()


def _safe_is_dir(path: Path) -> bool:
    try:
        return not is_placeholder(path.lstat()) and not path.is_symlink() and path.is_dir()
    except OSError:
        return False


def _safe_exists(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:
        return False


def _safe_glob(path: Path, pattern: str) -> list[Path]:
    if not _safe_is_dir(path):
        return []
    try:
        return sorted(path.glob(pattern))
    except OSError:
        return []


def _parse_roman_or_int(tok: str) -> str:
    up = tok.strip().upper()
    if up in _ROMAN_MAP:
        return str(_ROMAN_MAP[up])
    return tok.strip()


def _norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\u4e00-\u9fff]+", " ", s.lower())).strip()


class AssetMountStatus(BaseModel):
    key: str
    label: str
    path: str
    exists: bool
    read_only: bool = True
    note: str


@dataclass
class TermRecord:
    original_terms: list[str]
    standard_zh: str
    notes: str
    source_file: str
    lang: str = ""


_UNIVERSAL_LANGS = {"", "general", "la", "el", "grc", "multi", "all"}


def _normalize_lang(raw: str | None) -> str:
    s = (raw or "").strip().lower()
    if not s:
        return ""
    if s.startswith("de") or "german" in s or "deutsch" in s:
        return "de"
    if s.startswith("en") or "english" in s:
        return "en"
    if s.startswith("fr") or "french" in s or "français" in s or "francais" in s:
        return "fr"
    if s.startswith("zh") or "chinese" in s:
        return "zh"
    if s in ("la", "latin"):
        return "la"
    if s in ("el", "grc", "greek"):
        return "el"
    if s in _UNIVERSAL_LANGS:
        return "general"
    return ""


def _lang_from_filename(fname: str) -> str:
    if "德语" in fname:
        return "de"
    if "英语" in fname:
        return "en"
    if "法语" in fname:
        return "fr"
    return ""


def _lang_compatible(record_lang: str, target_lang: str) -> bool:
    if not target_lang:
        return True
    rl = _normalize_lang(record_lang)
    if rl in _UNIVERSAL_LANGS:
        return True
    return rl == target_lang


@dataclass
class _LexiconMeta:
    title: str
    book_id: str
    entries: list[dict]


@dataclass
class _HandbookMeta:
    title: str
    book_id: str
    subject: str
    entries: list[dict]


@dataclass
class _EditionMeta:
    edition_id: str
    sigla: str
    title: str
    volumes: dict[str, dict] = field(default_factory=dict)


class ReadonlyAssetsGateway:
    """复用星丛文献库与术语翻译记忆的只读检索引擎（严禁写入外部原目录）。"""

    def __init__(self, settings: Settings):
        self.settings = settings
        self._terms_cache: list[TermRecord] | None = None
        self._lexicons_cache: list[_LexiconMeta] | None = None
        self._handbooks_cache: list[_HandbookMeta] | None = None
        self._editions_cache: dict[str, _EditionMeta] | None = None

    def _library_root(self) -> Path:
        return self.settings.library_data_dir.parent

    def _fts_db_path(self) -> Path:
        return self.settings.fts_db_path.expanduser()

    def status_report(self) -> list[AssetMountStatus]:
        lib_dir = self.settings.library_data_dir
        term_dir = self.settings.term_bank_dir
        obsidian_dir = self.settings.obsidian_vault_dir
        fts_path = self._fts_db_path()
        return [
            AssetMountStatus(
                key="library_data",
                label="馆藏书目与德古原典批判版数据",
                path=str(lib_dir),
                exists=_safe_exists(lib_dir),
                read_only=True,
                note="已接入导读与问答：直连 critical_editions / lexicons / handbooks",
            ),
            AssetMountStatus(
                key="term_bank",
                label="哲学多语术语与人名主库",
                path=str(term_dir),
                exists=_safe_exists(term_dir),
                read_only=True,
                note="已接入导读与问答：自动匹配德/英/法术语及人名标准译名 [术语库命中]",
            ),
            AssetMountStatus(
                key="fulltext_fts5",
                label="外部文献库 SQLite 全文索引",
                path=str(fts_path),
                exists=_is_readable_local_file(fts_path),
                read_only=True,
                note="可与外部只读文献库 MCP 共享同源全文索引，按页按条提取词典与评注",
            ),
            AssetMountStatus(
                key="obsidian_vault",
                label="Obsidian 知识库导出目标",
                path=str(obsidian_dir),
                exists=_safe_exists(obsidian_dir),
                read_only=False,
                note="Phase 3 启用：仅写入指定导出子目录，不改已有笔记",
            ),
        ]

    # === 1. 哲学多语术语与人名主库检索 ===

    def _local_term_files(self) -> tuple[Path, list[str]]:
        term_dir = self.settings.term_bank_dir
        if not _safe_is_dir(term_dir):
            return term_dir, []
        if _is_readable_local_file(term_dir / "术语单源.tsv"):
            candidates = ["术语单源.tsv", "人名长期翻译记忆.md"]
        else:
            candidates = [
                "德语术语长期翻译记忆.md",
                "英语术语与人名长期翻译记忆.md",
                "法语术语长期翻译记忆.md",
                "人名长期翻译记忆.md",
            ]
        return term_dir, [f for f in candidates if _is_readable_local_file(term_dir / f)]

    def _load_terms_with_meta(self) -> tuple[list[TermRecord], list[str], int]:
        term_dir, target_files = self._local_term_files()
        local_fp: list[tuple[str, int, int]] = []
        for fname in target_files:
            try:
                st = os.lstat(term_dir / fname)
                local_fp.append((fname, st.st_mtime_ns, st.st_size))
            except OSError:
                continue

        pack_store: TermPackStore | None = None
        pack_fp: tuple[tuple[str, int, int], ...] = ()
        try:
            pack_store = TermPackStore(self.settings)
            pack_fp = pack_store.enabled_fingerprint()
        except Exception:
            pack_store = None
            pack_fp = ()

        cache_key = (str(term_dir), tuple(local_fp), pack_fp)
        cached = _TERM_BANK_CACHE.get(cache_key)
        if cached is not None:
            self._terms_cache = cached[0]
            return cached

        records: list[TermRecord] = []
        source_files: list[str] = []
        for fname, _, _ in local_fp:
            fpath = term_dir / fname
            try:
                text = fpath.read_text(encoding="utf-8")
            except Exception:
                continue
            parsed_entries: list[dict] = []
            try:
                if fname.endswith(".tsv"):
                    parsed_entries = parse_tsv_entries(text)
                else:
                    parsed_entries = parse_md_memory_entries(text)
            except Exception:
                parsed_entries = []
            if parsed_entries:
                source_files.append(fname)
                fallback_lang = _lang_from_filename(fname)
                for item in parsed_entries:
                    originals = item.get("forms") or []
                    zh = str(item.get("zh") or "").strip()
                    notes = str(item.get("gloss") or "").strip()
                    rec_lang = _normalize_lang(str(item.get("lang") or "")) or fallback_lang
                    if originals and zh:
                        records.append(
                            TermRecord(
                                original_terms=originals,
                                standard_zh=zh,
                                notes=notes,
                                source_file=fname,
                                lang=rec_lang,
                            )
                        )
        local_entry_count = len(records)

        if pack_store is not None:
            for pack in pack_store.load_enabled_packs():
                label = f"DLC·{pack.name}"
                for item in pack.entries:
                    if not isinstance(item, dict):
                        continue
                    zh = str(item.get("zh") or "").strip()
                    forms = [str(f).strip() for f in (item.get("forms") or []) if str(f).strip()]
                    gloss = str(item.get("gloss") or "").strip()
                    rec_lang = _normalize_lang(str(item.get("lang") or ""))
                    if not zh and not forms:
                        continue
                    records.append(
                        TermRecord(
                            original_terms=forms or [zh],
                            standard_zh=zh or forms[0],
                            notes=gloss,
                            source_file=label,
                            lang=rec_lang,
                        )
                    )

        if len(_TERM_BANK_CACHE) >= _TERM_BANK_CACHE_MAX:
            _TERM_BANK_CACHE.pop(next(iter(_TERM_BANK_CACHE)), None)
        bundle = (records, source_files, local_entry_count)
        _TERM_BANK_CACHE[cache_key] = bundle
        self._terms_cache = records
        return bundle

    def _load_terms(self) -> list[TermRecord]:
        return self._load_terms_with_meta()[0]

    def term_bank_summary(self) -> dict:
        _, source_files, local_entry_count = self._load_terms_with_meta()
        return {
            "available": bool(source_files),
            "source_files": source_files,
            "entry_count": local_entry_count,
        }

    def lookup_term_bank(
        self,
        text_or_query: str,
        limit: int = 12,
        *,
        language: str | None = None,
        strict_german_case: bool = False,
    ) -> list[dict]:
        """在传入文本或查询词上匹配多语术语、人名主库及已启用词典 DLC。"""
        hay = text_or_query.strip()
        if not hay:
            return []
        hay_lower = hay.lower()
        target_lang = _normalize_lang(language)
        is_interactive = 2 <= len(hay) <= 40
        has_cjk = bool(_CJK_RE.search(hay))
        enforce_de_case = strict_german_case or not is_interactive
        records = self._load_terms()
        if not records:
            return []

        hits: list[tuple[int, dict]] = []
        seen_zh_orig: set[str] = set()

        for rec in records:
            if not _lang_compatible(rec.lang, target_lang):
                continue
            matched_term: str | None = None
            score = 0
            source_bonus = (
                10
                if rec.source_file != "人名长期翻译记忆.md"
                else 4
            )
            # 先查外文原词（词边界精确匹配；德语名词在审核/长文本模式下保留首字母大小写）
            for orig in sorted(rec.original_terms, key=len, reverse=True):
                ol = orig.lower()
                if len(ol) < 3:
                    continue
                if enforce_de_case and rec.lang == "de" and orig[:1].isupper():
                    pat = rf"(?<![A-Za-zÀ-ÖØ-öø-ÿ]){re.escape(orig)}(?![A-Za-zÀ-ÖØ-öø-ÿ])"
                    matched = re.search(pat, hay) is not None
                else:
                    pat = rf"(?<![A-Za-zÀ-ÖØ-öø-ÿ]){re.escape(ol)}(?![A-Za-zÀ-ÖØ-öø-ÿ])"
                    matched = re.search(pat, hay_lower) is not None
                if matched:
                    matched_term = orig
                    exact_bonus = 60 if ol == hay_lower else 0
                    score = exact_bonus + len(ol) * 3 + source_bonus
                    break
            # 再查中文译名（例如中文论文里直接出现「先验统觉」「理知世界」等）
            if matched_term is None:
                zh_cands = [z.strip() for z in re.split(r"[／/、；;]", rec.standard_zh) if len(z.strip()) >= 2]
                for zh in sorted(zh_cands, key=len, reverse=True):
                    if len(zh) >= 2 and zh in hay:
                        matched_term = zh
                        exact_bonus = 50 if zh == hay else 0
                        score = exact_bonus + len(zh) * 2
                        break
            # 交互式短查询补充：外文前缀/子串 & 中文包含匹配（分数低于精确命中）
            if matched_term is None and is_interactive:
                if has_cjk:
                    if hay in rec.standard_zh:
                        matched_term = hay
                        score = max(1, 20 + len(hay) * 2 - len(rec.standard_zh))
                else:
                    best_sub = 0
                    for orig in rec.original_terms:
                        ol = orig.lower()
                        if len(ol) < 2:
                            continue
                        if ol.startswith(hay_lower):
                            cand_score = 32 + max(0, 12 - (len(ol) - len(hay_lower))) + (2 if source_bonus == 10 else 0)
                        elif len(hay_lower) >= 3 and hay_lower in ol:
                            cand_score = 18 + max(0, 8 - (len(ol) - len(hay_lower))) + (1 if source_bonus == 10 else 0)
                        else:
                            continue
                        if cand_score > best_sub:
                            best_sub = cand_score
                            matched_term = orig
                    score = best_sub

            if matched_term is None:
                continue

            dedup_key = f"{rec.original_terms[0].lower()}::{rec.standard_zh}"
            if dedup_key in seen_zh_orig:
                continue
            seen_zh_orig.add(dedup_key)

            hits.append(
                (
                    score,
                    {
                        "original_terms": rec.original_terms,
                        "matched_term": matched_term,
                        "standard_zh": rec.standard_zh,
                        "notes": rec.notes[:220],
                        "source_file": rec.source_file,
                        "lang": rec.lang,
                    },
                )
            )

        hits.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in hits[:limit]]

    # === 2. FTS5 只读页面读取 ===

    def _fetch_fts_pages(
        self, book_id: str, start_unit: int, end_unit: int, max_rows: int = 2
    ) -> list[tuple[str, str]]:
        db = self._fts_db_path()
        if not book_id or not _is_readable_local_file(db):
            return []
        try:
            con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
            try:
                rows = con.execute(
                    "SELECT unit_label, body FROM pages "
                    "WHERE book_id = ? AND unit_index BETWEEN ? AND ? "
                    "ORDER BY unit_index LIMIT ?",
                    (str(book_id), int(start_unit), int(end_unit), int(max_rows)),
                ).fetchall()
                return [(str(r[0]), str(r[1])) for r in rows]
            finally:
                con.close()
        except Exception:
            return []

    def _search_fts_book(self, book_id: str, needle: str, limit: int = 2) -> list[tuple[str, str]]:
        db = self._fts_db_path()
        if not book_id or not needle or not _is_readable_local_file(db):
            return []
        try:
            con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
            try:
                rows = con.execute(
                    "SELECT unit_label, body FROM pages "
                    "WHERE book_id = ? AND body LIKE ? "
                    "ORDER BY unit_index LIMIT ?",
                    (str(book_id), f"%{needle}%", int(limit)),
                ).fetchall()
                return [(str(r[0]), str(r[1])) for r in rows]
            finally:
                con.close()
        except Exception:
            return []

    # === 3. 权威词典与评注手册索引检索 ===

    def _load_lexicons(self) -> list[_LexiconMeta]:
        if self._lexicons_cache is not None:
            return self._lexicons_cache
        out: list[_LexiconMeta] = []
        ldir = self.settings.library_data_dir / "lexicons"
        for f in _safe_glob(ldir, "*.json"):
            if not _is_readable_local_file(f):
                continue
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                out.append(
                    _LexiconMeta(
                        title=str(d.get("title") or f.stem),
                        book_id=str(d.get("book_id") or ""),
                        entries=list(d.get("entries") or []),
                    )
                )
            except Exception:
                continue
        self._lexicons_cache = out
        return out

    def lookup_lexicon(
        self, queries: list[str], max_hits: int = 3, max_chars: int = 620
    ) -> list[dict]:
        clean_qs = [word for q in queries if q and (word := _norm_text(q))
                    if len(word) >= 3 or re.fullmatch(r"[\u4e00-\u9fff]{2}", word)]
        if not clean_qs:
            return []
        lexicons = self._load_lexicons()
        if not lexicons:
            return []

        scored: list[tuple[int, _LexiconMeta, dict]] = []
        for lex in lexicons:
            for entry in lex.entries:
                if not isinstance(entry, dict):
                    continue
                norm_hw = str(entry.get("norm") or _norm_text(str(entry.get("headword") or "")))
                if not norm_hw:
                    continue
                best = 0
                for q in clean_qs:
                    if q == norm_hw:
                        best = max(best, 100)
                    elif f" {q} " in f" {norm_hw} " or norm_hw.startswith(f"{q} "):
                        best = max(best, 60 + len(q))
                    elif len(norm_hw) >= 4 and norm_hw in q:
                        best = max(best, 40 + len(norm_hw))
                if best > 0:
                    scored.append((best, lex, entry))

        scored.sort(key=lambda x: x[0], reverse=True)
        results: list[dict] = []
        seen_hw: set[str] = set()
        for _, lex, entry in scored:
            hw = str(entry.get("headword") or "")
            key = f"{lex.book_id}:{hw.lower()}"
            if key in seen_hw:
                continue
            try:
                sp = int(entry.get("start_page") or 1)
                ep = int(entry.get("end_page") or sp)
            except (TypeError, ValueError):
                continue
            seen_hw.add(key)
            rows = self._fetch_fts_pages(lex.book_id, sp, min(ep, sp + 1), max_rows=2)
            excerpt = "\n".join(body.strip() for _, body in rows).strip()[:max_chars]
            results.append(
                {
                    "lexicon_title": lex.title,
                    "headword": hw,
                    "pages": f"p.{sp}-{ep}" if ep != sp else f"p.{sp}",
                    "excerpt": excerpt,
                }
            )
            if len(results) >= max_hits:
                break
        return results

    def _load_handbooks(self) -> list[_HandbookMeta]:
        if self._handbooks_cache is not None:
            return self._handbooks_cache
        out: list[_HandbookMeta] = []
        hdir = self.settings.library_data_dir / "handbooks"
        for f in _safe_glob(hdir, "*.json"):
            if not _is_readable_local_file(f):
                continue
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                out.append(
                    _HandbookMeta(
                        title=str(d.get("title") or f.stem),
                        book_id=str(d.get("book_id") or ""),
                        subject=str(d.get("subject") or ""),
                        entries=list(d.get("entries") or []),
                    )
                )
            except Exception:
                continue
        self._handbooks_cache = out
        return out

    def lookup_handbooks(
        self,
        queries: list[str],
        subject_hint: str = "",
        max_hits: int = 2,
        max_chars: int = 580,
    ) -> list[dict]:
        clean_qs = [_norm_text(q) for q in queries if q and len(_norm_text(q)) >= 3]
        if not clean_qs:
            return []
        handbooks = self._load_handbooks()
        if not handbooks:
            return []

        subj_l = subject_hint.lower()
        scored: list[tuple[int, _HandbookMeta, dict]] = []
        for hb in handbooks:
            subj_bonus = 15 if subj_l and subj_l in (hb.subject + " " + hb.title).lower() else 0
            for entry in hb.entries:
                norm = str(entry.get("norm") or "")
                title_zh = str(entry.get("title_zh") or "")
                hay = f"{norm} {title_zh.lower()}"
                score = subj_bonus
                hit_q = False
                for q in clean_qs:
                    if q in hay:
                        score += 30 + min(25, len(q))
                        hit_q = True
                if hit_q:
                    scored.append((score, hb, entry))

        scored.sort(key=lambda x: x[0], reverse=True)
        results: list[dict] = []
        seen: set[str] = set()
        for _, hb, entry in scored:
            etitle = str(entry.get("title") or entry.get("title_zh") or "")
            key = f"{hb.book_id}:{etitle}"
            if key in seen:
                continue
            seen.add(key)

            ch_idx = entry.get("chapter_index")
            excerpt = ""
            if isinstance(ch_idx, int) and hb.book_id:
                rows = self._fetch_fts_pages(hb.book_id, ch_idx, ch_idx + 1, max_rows=1)
                if rows:
                    offset = int(entry.get("char_offset") or 0)
                    body = rows[0][1]
                    excerpt = body[offset : offset + max_chars].strip() or body[:max_chars].strip()
            results.append(
                {
                    "handbook_title": hb.title,
                    "entry_title": etitle,
                    "author": str(entry.get("author") or ""),
                    "excerpt": excerpt,
                }
            )
            if len(results) >= max_hits:
                break
        return results

    # === 4. 德古批判版原典精准字节回查 ===

    def _load_editions(self) -> dict[str, _EditionMeta]:
        if self._editions_cache is not None:
            return self._editions_cache
        out: dict[str, _EditionMeta] = {}
        cdir = self.settings.library_data_dir / "critical_editions"
        for f in _safe_glob(cdir, "*.json"):
            if not _is_readable_local_file(f):
                continue
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                sigla = str(d.get("sigla") or "").upper()
                vols_raw = d.get("volumes") or []
                vol_map: dict[str, dict] = {}
                if isinstance(vols_raw, list):
                    for v in vols_raw:
                        vk = str(v.get("volume_key") or "").strip()
                        if vk:
                            vol_map[vk.upper()] = v
                elif isinstance(vols_raw, dict):
                    for vk, v in vols_raw.items():
                        vol_map[str(vk).upper()] = v
                if sigla:
                    out[sigla] = _EditionMeta(
                        edition_id=str(d.get("edition_id") or f.stem),
                        sigla=sigla,
                        title=str(d.get("title") or sigla),
                        volumes=vol_map,
                    )
            except Exception:
                continue
        self._editions_cache = out
        return out

    def _read_edition_slice(self, vol_meta: dict, page_str: str, max_chars: int) -> str | None:
        pages_map = vol_meta.get("pages") or {}
        span = pages_map.get(page_str)
        rel_path = vol_meta.get("rel_path")
        if not span or not rel_path or len(span) < 2:
            return None
        fpath = self._library_root() / str(rel_path)
        if not _is_readable_local_file(fpath):
            return None
        start_b, end_b = int(span[0]), int(span[1])
        if end_b <= start_b:
            return None
        with fpath.open("rb") as fh:
            fh.seek(start_b)
            raw = fh.read(min(end_b - start_b, max_chars * 4))
        text = raw.decode("utf-8", errors="replace").strip()
        return text[:max_chars]

    def lookup_critical_edition(self, normalized_key: str, max_chars: int = 700) -> dict | None:
        """按标准原典 sigla（AA / GA / SW / GW / KrV）只读查询本地批判版原文。"""
        ref = normalized_key.strip()
        if not ref:
            return None
        editions = self._load_editions()
        if not editions:
            return None

        # 1) AA 卷页：AA 3, 108 / AA IV, 316
        if m := _AA_RE.search(ref):
            vol_num = _parse_roman_or_int(m.group(1))
            pg = m.group(2)
            ed = editions.get("AA")
            vol_key = f"AA {vol_num}"
            if ed and vol_key in ed.volumes:
                excerpt = self._read_edition_slice(ed.volumes[vol_key], pg, max_chars)
                if excerpt:
                    return {
                        "edition_title": ed.title,
                        "volume_key": vol_key,
                        "page": pg,
                        "rel_path": ed.volumes[vol_key].get("rel_path"),
                        "excerpt": excerpt,
                    }

        # 2) GA / SW：GA I,2, 255 或 GA I/2, 255
        if m := _GA_SW_RE.search(ref):
            sigla = m.group(1).upper()
            part = m.group(2).upper()
            sub = m.group(3)
            pg = m.group(4)
            ed = editions.get(sigla)
            vol_key = f"{sigla} {part},{sub}"
            if ed and vol_key in ed.volumes:
                excerpt = self._read_edition_slice(ed.volumes[vol_key], pg, max_chars)
                if excerpt:
                    return {
                        "edition_title": ed.title,
                        "volume_key": vol_key,
                        "page": pg,
                        "rel_path": ed.volumes[vol_key].get("rel_path"),
                        "excerpt": excerpt,
                    }

        # 3) GW：GW 9, 53
        if m := _GW_RE.search(ref):
            vol_num = m.group(1)
            pg = m.group(2)
            ed = editions.get("GW")
            vol_key = f"GW {vol_num}"
            if ed and vol_key in ed.volumes:
                excerpt = self._read_edition_slice(ed.volumes[vol_key], pg, max_chars)
                if excerpt:
                    return {
                        "edition_title": ed.title,
                        "volume_key": vol_key,
                        "page": pg,
                        "rel_path": ed.volumes[vol_key].get("rel_path"),
                        "excerpt": excerpt,
                    }

        # 4) KrV A/B 边码 → 查 AA 3 (B版) / AA 4 (A版) 文件中的边码或近似页
        if m := _KRV_RE.search(ref):
            ab = m.group(1).upper()
            num = m.group(2)
            ed = editions.get("AA")
            vol_key = "AA 3" if ab == "B" else "AA 4"
            if ed and vol_key in ed.volumes:
                vol_meta = ed.volumes[vol_key]
                rel_path = vol_meta.get("rel_path")
                fpath = self._library_root() / str(rel_path) if rel_path else None
                if fpath and _is_readable_local_file(fpath):
                    try:
                        content = fpath.read_text(encoding="utf-8", errors="replace")
                        pat = re.compile(rf"\b{ab}\s*{num}\b")
                        hit = pat.search(content)
                        if hit:
                            s = max(0, hit.start() - 120)
                            e = min(len(content), hit.end() + max_chars - 120)
                            return {
                                "edition_title": ed.title,
                                "volume_key": f"{vol_key} (KrV {ab}{num})",
                                "page": f"{ab}{num}",
                                "rel_path": rel_path,
                                "excerpt": content[s:e].strip(),
                            }
                    except Exception:
                        pass

        return None
