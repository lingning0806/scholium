from __future__ import annotations

import csv
import hashlib
import io
import ipaddress
import json
import os
import re
import socket
import stat
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from app.config import Settings
from app.storage.local_files import is_placeholder
from app.storage.pack_store import atomic_write_json

SCHEMA_VERSION = "scholium.term-pack.v1"
MAX_PACK_BYTES = 8 * 1024 * 1024
MAX_ENTRIES = 10_000
MAX_FORMS = 24
MAX_ZH_LEN = 120
MAX_FORM_LEN = 120
MAX_GLOSS_LEN = 1500
MAX_META_LEN = 200
MAX_DESC_LEN = 1000
MAX_URL_LEN = 500
FETCH_TIMEOUT_SEC = 15

_PACK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_LIST_ENTRY_RE = re.compile(r"^\s*-\s+(.+?)[：:]\s*(.+)$")
_BACKTICK_RE = re.compile(r"`([^`]+)`")

_FALLBACK_MONO_FILES = (
    "德语术语长期翻译记忆.md",
    "英语术语与人名长期翻译记忆.md",
    "法语术语长期翻译记忆.md",
)
_NAME_MEMORY_FILE = "人名长期翻译记忆.md"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _clean_text(value: object, max_len: int) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:max_len]


def _slugify_pack_id(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", raw.strip().lower()).strip("-_")
    cleaned = cleaned[:64].strip("-_")
    if cleaned and _PACK_ID_RE.match(cleaned):
        return cleaned
    digest = hashlib.sha256((raw or "term-pack").encode("utf-8")).hexdigest()[:12]
    return f"pack-{digest}"


def _is_readable_local_file(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return not is_placeholder(st) and not stat.S_ISLNK(getattr(st, "st_mode", 0)) and path.is_file()


def _validate_https_url(raw_url: str, *, resolve_dns: bool = True) -> str:
    url = raw_url.strip()
    if not url:
        raise ValueError("同步链接不能为空。")
    if len(url) > MAX_URL_LEN:
        raise ValueError("同步链接过长。")
    parsed = urlsplit(url)
    if parsed.scheme.lower() != "https":
        raise ValueError("同步链接仅支持 HTTPS 协议。")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("同步链接缺少有效域名。")
    if parsed.username or parsed.password:
        raise ValueError("同步链接不允许包含账号凭据。")
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        raise ValueError("同步链接不允许指向本机或局域网地址。")

    def _check_ip(ip_str: str) -> None:
        ip = ipaddress.ip_address(ip_str)
        if not ip.is_global:
            raise ValueError("同步链接不允许指向私网、回环或保留 IP 地址。")

    # Direct IP literal check
    try:
        _check_ip(host)
    except ValueError as exc:
        if "不允许指向" in str(exc):
            raise
        # Not an IP literal; resolve DNS if required
        if resolve_dns:
            port = parsed.port or 443
            try:
                infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            except OSError as dns_exc:
                raise ValueError(f"无法解析同步域名: {host}") from dns_exc
            if not infos:
                raise ValueError(f"无法解析同步域名: {host}")
            for info in infos:
                addr = info[4][0]
                _check_ip(addr)
    return url


class _NoPrivateRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_https_url(newurl, resolve_dns=True)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_https_json_bytes(url: str) -> bytes:
    """安全拉取公网 HTTPS 词典包（含 SSRF 校验与 8MB 硬上限）。"""
    checked = _validate_https_url(url, resolve_dns=True)
    opener = urllib.request.build_opener(_NoPrivateRedirectHandler())
    req = urllib.request.Request(
        checked,
        headers={
            "Accept": "application/json, text/plain;q=0.5",
            "User-Agent": "Scholium-TermPack/1.0",
        },
        method="GET",
    )
    try:
        with opener.open(req, timeout=FETCH_TIMEOUT_SEC) as resp:
            status = getattr(resp, "status", 200)
            if status >= 400:
                raise ValueError(f"远端返回 HTTP {status}。")
            data = resp.read(MAX_PACK_BYTES + 1)
    except ValueError:
        raise
    except urllib.error.HTTPError as exc:
        raise ValueError(f"远端返回 HTTP {exc.code}。") from exc
    except Exception as exc:
        raise ValueError(f"拉取词典包失败: {exc}") from exc
    if len(data) > MAX_PACK_BYTES:
        raise ValueError("远端词典包超过 8 MB 大小上限。")
    return data


def _normalize_entry(raw: dict[str, Any]) -> dict[str, Any] | None:
    zh = _clean_text(raw.get("zh") or raw.get("standard_zh") or raw.get("primary_zh"), MAX_ZH_LEN)
    raw_forms = raw.get("forms")
    if isinstance(raw_forms, str):
        forms_iter = re.split(r"\s*[;/；]\s*", raw_forms)
    elif isinstance(raw_forms, list):
        forms_iter = raw_forms
    else:
        forms_iter = raw.get("original_terms") if isinstance(raw.get("original_terms"), list) else []
    forms: list[str] = []
    seen_forms: set[str] = set()
    for f in forms_iter:
        cleaned = _clean_text(f, MAX_FORM_LEN)
        if not cleaned:
            continue
        key = cleaned.lower()
        if key in seen_forms:
            continue
        seen_forms.add(key)
        forms.append(cleaned)
        if len(forms) >= MAX_FORMS:
            break
    gloss = _clean_text(raw.get("gloss") or raw.get("notes") or raw.get("definition"), MAX_GLOSS_LEN)
    if not zh and not forms:
        return None
    if not zh:
        zh = forms[0]
    if not gloss:
        gloss = zh
    entry: dict[str, Any] = {"zh": zh, "forms": forms, "gloss": gloss}
    lang = _clean_text(raw.get("lang"), 24)
    if lang:
        entry["lang"] = lang
    schools = raw.get("schools")
    if isinstance(schools, str) and schools.strip():
        entry["schools"] = [s.strip()[:32] for s in re.split(r"[,，;；\s]+", schools) if s.strip()][:12]
    elif isinstance(schools, list):
        entry["schools"] = [_clean_text(s, 32) for s in schools if _clean_text(s, 32)][:12]
    return entry


def parse_tsv_entries(text: str) -> list[dict[str, Any]]:
    """解析 `术语单源.tsv` 或兼容 TSV 表头。"""
    cleaned = text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(cleaned), delimiter="\t")
    if not reader.fieldnames:
        raise ValueError("TSV 缺少表头。")
    fields = {f.strip() for f in reader.fieldnames if f}
    if not ({"terms", "primary_zh"} <= fields or {"original_terms", "standard_zh"} <= fields):
        raise ValueError("TSV 需包含 terms / primary_zh 表头。")
    entries: list[dict[str, Any]] = []
    for row in reader:
        if len(entries) >= MAX_ENTRIES:
            break
        raw_terms = (row.get("terms") or row.get("original_terms") or "").strip()
        forms = [t.strip() for t in re.split(r"\s*/\s*", raw_terms) if t.strip()]
        zh = (row.get("primary_zh") or row.get("standard_zh") or "").strip()
        gloss = (row.get("definition") or row.get("gloss") or row.get("notes") or zh).strip()
        item = _normalize_entry(
            {
                "zh": zh,
                "forms": forms,
                "gloss": gloss,
                "lang": (row.get("lang") or "").strip(),
                "schools": (row.get("schools") or "").strip(),
            }
        )
        if item:
            entries.append(item)
    if not entries:
        raise ValueError("TSV 未解析到有效词条。")
    return entries


def parse_md_memory_entries(text: str) -> list[dict[str, Any]]:
    """解析单语长期翻译记忆或人名记忆 `.md`（表格行与反引号列表行）。"""
    entries: list[dict[str, Any]] = []
    for raw_line in text.splitlines():
        if len(entries) >= MAX_ENTRIES:
            break
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("|") and line.endswith("|"):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if (
                len(cells) >= 2
                and cells[0]
                and not cells[0].startswith("-")
                and cells[0] not in ("原名", "原文", "术语")
            ):
                originals = [
                    x.strip(" `") for x in re.split(r"\s*/\s*", cells[0]) if x.strip(" `")
                ]
                zh = cells[1].strip()
                notes = cells[2].strip() if len(cells) > 2 else zh
                if originals and zh:
                    item = _normalize_entry({"zh": zh, "forms": originals, "gloss": notes or zh})
                    if item:
                        entries.append(item)
            continue
        m = _LIST_ENTRY_RE.match(line)
        if not m:
            continue
        lhs, rhs = m.group(1).strip(), m.group(2).strip()
        bt_terms = _BACKTICK_RE.findall(lhs)
        if not bt_terms:
            continue
        originals = [t.strip() for t in bt_terms if len(t.strip()) >= 2]
        if not originals:
            continue
        zh_head = re.split(r"[；;。]", rhs, maxsplit=1)[0].strip()
        if not zh_head or len(zh_head) > 36:
            continue
        item = _normalize_entry({"zh": zh_head, "forms": originals, "gloss": rhs})
        if item:
            entries.append(item)
    return entries


def parse_term_pack_bytes(
    filename: str,
    data: bytes,
    *,
    name: str = "",
    version: str = "",
    description: str = "",
    author: str = "",
    source_url: str = "",
    pack_id_override: str | None = None,
) -> dict[str, Any]:
    """将上传或拉取的 bytes 解析为标准 `scholium.term-pack.v1` 结构。"""
    if len(data) > MAX_PACK_BYTES:
        raise ValueError("词典包超过 8 MB 大小上限。")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("词典包须使用 UTF-8 编码。") from exc

    stem = Path(filename or "term-pack").stem or "term-pack"
    ext = Path(filename or "").suffix.lower()

    meta_id = ""
    meta_name = ""
    meta_version = ""
    meta_desc = ""
    meta_author = ""
    meta_url = ""
    meta_updated = ""
    raw_entries: list[dict[str, Any]] = []

    is_tsv = ext == ".tsv"
    if not is_tsv:
        stripped = text.lstrip()
        if not (stripped.startswith("{") or stripped.startswith("[")):
            first_line = stripped.splitlines()[0] if stripped else ""
            if "\t" in first_line:
                is_tsv = True

    if is_tsv:
        raw_entries = parse_tsv_entries(text)
    else:
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError("词典包不是合法的 JSON 或 TSV 文件。") from exc
        if isinstance(obj, list):
            if len(obj) > MAX_ENTRIES:
                raise ValueError(f"词条数超过上限 {MAX_ENTRIES}。")
            for row in obj:
                if isinstance(row, dict):
                    item = _normalize_entry(row)
                    if item:
                        raw_entries.append(item)
        elif isinstance(obj, dict):
            schema = obj.get("schema")
            if schema is not None and schema != SCHEMA_VERSION:
                raise ValueError(f"不支持的词典包格式: {schema}")
            entries_obj = obj.get("entries")
            if not isinstance(entries_obj, list):
                raise ValueError("词典包 JSON 缺少 entries 数组。")
            if len(entries_obj) > MAX_ENTRIES:
                raise ValueError(f"词条数超过上限 {MAX_ENTRIES}。")
            meta_id = _clean_text(obj.get("id"), 64)
            meta_name = _clean_text(obj.get("name"), MAX_META_LEN)
            meta_version = _clean_text(obj.get("version"), 48)
            meta_desc = _clean_text(obj.get("description"), MAX_DESC_LEN)
            meta_author = _clean_text(obj.get("author"), MAX_META_LEN)
            meta_url = _clean_text(obj.get("source_url"), MAX_URL_LEN)
            meta_updated = _clean_text(obj.get("updated_at"), 64)
            for row in entries_obj:
                if isinstance(row, dict):
                    item = _normalize_entry(row)
                    if item:
                        raw_entries.append(item)
        else:
            raise ValueError("词典包 JSON 顶层须为对象或词条数组。")

    if not raw_entries:
        raise ValueError("词典包中没有可用词条。")

    final_name = _clean_text(name, MAX_META_LEN) or meta_name or stem
    final_id = pack_id_override or (
        meta_id if _PACK_ID_RE.match(meta_id) else _slugify_pack_id(final_name)
    )
    final_version = _clean_text(version, 48) or meta_version or datetime.now().strftime("%Y.%m.%d")
    final_desc = _clean_text(description, MAX_DESC_LEN) or meta_desc
    final_author = _clean_text(author, MAX_META_LEN) or meta_author
    final_url = _clean_text(source_url, MAX_URL_LEN) or meta_url
    if final_url:
        _validate_https_url(final_url, resolve_dns=False)

    return {
        "schema": SCHEMA_VERSION,
        "id": final_id,
        "name": final_name,
        "version": final_version,
        "description": final_desc,
        "author": final_author,
        "updated_at": meta_updated or _utc_now_iso(),
        "source_url": final_url,
        "enabled": True,
        "entries": raw_entries,
    }


def build_pack_from_local_bank(
    settings: Settings,
    *,
    name: str,
    version: str = "",
    description: str = "",
    author: str = "",
    source_url: str = "",
    include_names: bool = False,
) -> dict[str, Any]:
    """从本机挂载的 `term_bank_dir` 打包生成可分享的标准 DLC JSON（不含任何本机路径）。"""
    term_dir = settings.term_bank_dir
    try:
        exists_dir = not is_placeholder(term_dir.lstat()) and not term_dir.is_symlink() and term_dir.is_dir()
    except OSError:
        exists_dir = False
    if not exists_dir:
        raise FileNotFoundError("本机未挂载术语库目录。")

    final_url = _clean_text(source_url, MAX_URL_LEN)
    if final_url:
        _validate_https_url(final_url, resolve_dns=False)

    entries: list[dict[str, Any]] = []
    source_labels: list[str] = []
    tsv_path = term_dir / "术语单源.tsv"
    if _is_readable_local_file(tsv_path):
        entries.extend(parse_tsv_entries(tsv_path.read_text(encoding="utf-8")))
        source_labels.append("术语单源.tsv")
    else:
        for fname in _FALLBACK_MONO_FILES:
            fpath = term_dir / fname
            if _is_readable_local_file(fpath):
                entries.extend(parse_md_memory_entries(fpath.read_text(encoding="utf-8")))
                source_labels.append(fname)

    if include_names:
        name_path = term_dir / _NAME_MEMORY_FILE
        if _is_readable_local_file(name_path):
            entries.extend(parse_md_memory_entries(name_path.read_text(encoding="utf-8")))
            source_labels.append(_NAME_MEMORY_FILE)

    if not entries:
        raise FileNotFoundError("本机术语库中未读取到可用词条。")

    final_name = _clean_text(name, MAX_META_LEN) or "哲学翻译词典"
    final_version = _clean_text(version, 48) or datetime.now().strftime("%Y.%m.%d")
    final_desc = _clean_text(description, MAX_DESC_LEN) or f"由 {'、'.join(source_labels)} 打包导出"
    return {
        "schema": SCHEMA_VERSION,
        "id": _slugify_pack_id(final_name),
        "name": final_name,
        "version": final_version,
        "description": final_desc,
        "author": _clean_text(author, MAX_META_LEN),
        "updated_at": _utc_now_iso(),
        "source_url": final_url,
        "entries": entries[:MAX_ENTRIES],
    }


@dataclass
class LoadedTermPack:
    pack_id: str
    name: str
    entries: list[dict[str, Any]]


class TermPackStore:
    """管理 `data_dir/term_packs/*.json` 可分享同步的词典 DLC。"""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.dir = settings.resolved_data_dir() / "term_packs"

    def _pack_path(self, pack_id: str) -> Path:
        if not _PACK_ID_RE.match(pack_id):
            raise ValueError("无效的词典包 ID。")
        return self.dir / f"{pack_id}.json"

    def _read_pack(self, path: Path) -> dict[str, Any] | None:
        if not _is_readable_local_file(path):
            return None
        try:
            obj = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(obj, dict) or obj.get("schema") != SCHEMA_VERSION:
            return None
        pid = obj.get("id")
        if not isinstance(pid, str) or not _PACK_ID_RE.match(pid):
            return None
        if not isinstance(obj.get("entries"), list):
            return None
        return obj

    def _summary(self, obj: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": obj["id"],
            "name": obj.get("name") or obj["id"],
            "version": obj.get("version") or "",
            "description": obj.get("description") or "",
            "author": obj.get("author") or "",
            "updated_at": obj.get("updated_at") or "",
            "source_url": obj.get("source_url") or "",
            "enabled": bool(obj.get("enabled", True)),
            "entry_count": len(obj.get("entries") or []),
        }

    def list_packs(self) -> list[dict[str, Any]]:
        if not self.dir.is_dir():
            return []
        items: list[dict[str, Any]] = []
        for path in sorted(self.dir.glob("*.json")):
            obj = self._read_pack(path)
            if obj is not None:
                items.append(self._summary(obj))
        return items

    def enabled_fingerprint(self) -> tuple[tuple[str, int, int], ...]:
        if not self.dir.is_dir():
            return ()
        fp: list[tuple[str, int, int]] = []
        for path in sorted(self.dir.glob("*.json")):
            try:
                st = os.lstat(path)
            except OSError:
                continue
            fp.append((path.name, st.st_mtime_ns, st.st_size))
        return tuple(fp)

    def load_enabled_packs(self) -> list[LoadedTermPack]:
        if not self.dir.is_dir():
            return []
        loaded: list[LoadedTermPack] = []
        for path in sorted(self.dir.glob("*.json")):
            obj = self._read_pack(path)
            if obj is None or not obj.get("enabled", True):
                continue
            loaded.append(
                LoadedTermPack(
                    pack_id=obj["id"],
                    name=str(obj.get("name") or obj["id"]),
                    entries=obj["entries"],
                )
            )
        return loaded

    def import_bytes(
        self,
        filename: str,
        data: bytes,
        *,
        name: str = "",
        version: str = "",
        description: str = "",
        author: str = "",
        source_url: str = "",
        pack_id_override: str | None = None,
    ) -> dict[str, Any]:
        payload = parse_term_pack_bytes(
            filename,
            data,
            name=name,
            version=version,
            description=description,
            author=author,
            source_url=source_url,
            pack_id_override=pack_id_override,
        )
        self.dir.mkdir(parents=True, exist_ok=True)
        target = self._pack_path(payload["id"])
        existing = self._read_pack(target)
        if existing is not None:
            payload["enabled"] = bool(existing.get("enabled", True))
            if not payload["source_url"] and existing.get("source_url"):
                payload["source_url"] = str(existing["source_url"])
        atomic_write_json(target, payload)
        return self._summary(payload)

    def install_or_sync_from_url(
        self, url: str, *, existing_pack_id: str | None = None
    ) -> dict[str, Any]:
        previous_version = ""
        existing_enabled = True
        if existing_pack_id:
            target = self._pack_path(existing_pack_id)
            existing = self._read_pack(target)
            if existing is None:
                raise FileNotFoundError(f"未找到词典包: {existing_pack_id}")
            previous_version = str(existing.get("version") or "")
            existing_enabled = bool(existing.get("enabled", True))
        raw = fetch_https_json_bytes(url)
        fname = Path(urlsplit(url).path).name or "remote-term-pack.json"
        if not fname.lower().endswith((".json", ".tsv")):
            fname = "remote-term-pack.json"
        payload = parse_term_pack_bytes(
            fname,
            raw,
            source_url=url.strip(),
            pack_id_override=existing_pack_id,
        )
        payload["source_url"] = url.strip()
        if existing_pack_id:
            payload["enabled"] = existing_enabled
        else:
            existing = self._read_pack(self._pack_path(payload["id"]))
            if existing is not None:
                previous_version = str(existing.get("version") or "")
                payload["enabled"] = bool(existing.get("enabled", True))
        self.dir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(self._pack_path(payload["id"]), payload)
        summary = self._summary(payload)
        if existing_pack_id is not None or previous_version:
            summary["previous_version"] = previous_version
        return summary

    def sync_pack(self, pack_id: str) -> dict[str, Any]:
        target = self._pack_path(pack_id)
        existing = self._read_pack(target)
        if existing is None:
            raise FileNotFoundError(f"未找到词典包: {pack_id}")
        source_url = str(existing.get("source_url") or "").strip()
        if not source_url:
            raise ValueError("该词典包未配置 HTTPS 同步链接。")
        return self.install_or_sync_from_url(source_url, existing_pack_id=pack_id)

    def update_pack(
        self,
        pack_id: str,
        *,
        enabled: bool | None = None,
        source_url: str | None = None,
    ) -> dict[str, Any]:
        target = self._pack_path(pack_id)
        existing = self._read_pack(target)
        if existing is None:
            raise FileNotFoundError(f"未找到词典包: {pack_id}")
        if enabled is not None:
            existing["enabled"] = bool(enabled)
        if source_url is not None:
            cleaned_url = source_url.strip()
            if cleaned_url:
                _validate_https_url(cleaned_url, resolve_dns=False)
            existing["source_url"] = cleaned_url
        atomic_write_json(target, existing)
        return self._summary(existing)

    def delete_pack(self, pack_id: str) -> None:
        target = self._pack_path(pack_id)
        if not target.is_file():
            raise FileNotFoundError(f"未找到词典包: {pack_id}")
        target.unlink()

    def get_export_payload(self, pack_id: str) -> dict[str, Any]:
        target = self._pack_path(pack_id)
        existing = self._read_pack(target)
        if existing is None:
            raise FileNotFoundError(f"未找到词典包: {pack_id}")
        return {
            "schema": SCHEMA_VERSION,
            "id": existing["id"],
            "name": existing.get("name") or existing["id"],
            "version": existing.get("version") or "",
            "description": existing.get("description") or "",
            "author": existing.get("author") or "",
            "updated_at": existing.get("updated_at") or "",
            "source_url": existing.get("source_url") or "",
            "entries": existing.get("entries") or [],
        }
