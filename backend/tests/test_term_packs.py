"""Tests for direct 术语单源.tsv loading, mtime cache, and shareable Term Pack DLCs."""
from __future__ import annotations

import json
import os
import time

from app.config import get_settings
from app.storage.assets_readonly import ReadonlyAssetsGateway
from app.storage.term_packs import SCHEMA_VERSION
from test_page_ocr import local  # noqa: F401

DICT_URL = "http://127.0.0.1:8420/api/v1/assets/dictionary"
PACKS_URL = "http://127.0.0.1:8420/api/v1/assets/term-packs"

TSV_HEADER = "id\tlang\tterms\tprimary_zh\tschools\tdefinition\tmono_section\tin_mono\tin_terminologie\tupdated_at\n"


def _configure_isolated(tmp_path):
    cfg = get_settings()
    term_dir = tmp_path / "terms_bank"
    term_dir.mkdir(exist_ok=True)
    cfg.term_bank_dir = term_dir
    cfg.library_data_dir = tmp_path / "lib"
    cfg.data_dir = tmp_path / "data"
    cfg.data_dir.mkdir(exist_ok=True)
    return cfg, term_dir


def test_tsv_direct_load_merge_names_and_mtime_refresh(local, tmp_path):
    cfg, term_dir = _configure_isolated(tmp_path)
    tsv = term_dir / "术语单源.tsv"
    tsv.write_text(
        TSV_HEADER
        + "de-anschauung\tde\tAnschauung\t直观\tkant\t康德意义上的直接表象。\t高频\t1\t1\t\n"
        + "de-ding-an-sich\tde\tDing an sich / Dinge an sich\t物自身\tkant,hegel\t物自身（康德）；自在之物（黑格尔）。\t高频\t1\t1\t\n",
        encoding="utf-8",
    )
    # 存在 TSV 时应优先使用 TSV + 人名表，忽略旧单语 .md 避免重复
    (term_dir / "德语术语长期翻译记忆.md").write_text(
        "| OldTerm | 旧词条 | 不应出现在TSV优先模式 |", encoding="utf-8"
    )
    (term_dir / "人名长期翻译记忆.md").write_text(
        "| Kant, Immanuel | 康德 | 德国古典哲学创始人 |", encoding="utf-8"
    )

    overview = local.get(PACKS_URL).raise_for_status().json()
    assert overview["local_bank"]["available"] is True
    assert overview["local_bank"]["source_files"] == ["术语单源.tsv", "人名长期翻译记忆.md"]
    assert overview["local_bank"]["entry_count"] == 3
    assert str(tmp_path) not in json.dumps(overview, ensure_ascii=False)

    # 前缀/子串匹配（交互式短查询）
    prefix_hits = local.post(DICT_URL, json={"query": "Anschau"}).raise_for_status().json()["bank"]
    assert any(h["standard_zh"] == "直观" and h["source_file"] == "术语单源.tsv" for h in prefix_hits)
    assert local.post(DICT_URL, json={"query": "OldTerm"}).raise_for_status().json()["bank"] == []

    # 长文本严格词边界匹配：仅含前缀不应误报
    gw = ReadonlyAssetsGateway(cfg)
    long_text = (
        "This long paragraph mentions anschau only as a broken prefix fragment "
        "without naming the actual philosophical term at all."
    )
    assert gw.lookup_term_bank(long_text, limit=5) == []

    # 修改 TSV 后 mtime/size 变化应自动刷新缓存
    old_mtime = tsv.stat().st_mtime_ns
    tsv.write_text(
        tsv.read_text(encoding="utf-8")
        + "de-vereinigung\tde\tVereinigungsphilosophie\t联合哲学\tfichte\t早期浪漫派与荷尔德林语境。\t高频\t1\t1\t\n",
        encoding="utf-8",
    )
    if tsv.stat().st_mtime_ns == old_mtime:
        os.utime(tsv, ns=(old_mtime + 1_000_000, old_mtime + 1_000_000))

    hits = local.post(DICT_URL, json={"query": "联合哲学"}).raise_for_status().json()["bank"]
    assert len(hits) == 1
    assert hits[0]["original_terms"] == ["Vereinigungsphilosophie"]


def test_fallback_to_mono_md_when_no_tsv(local, tmp_path):
    _, term_dir = _configure_isolated(tmp_path)
    (term_dir / "德语术语长期翻译记忆.md").write_text(
        "| Vermittlung | 中介 | 黑格尔核心概念 |", encoding="utf-8"
    )
    overview = local.get(PACKS_URL).raise_for_status().json()
    assert overview["local_bank"]["source_files"] == ["德语术语长期翻译记忆.md"]
    assert overview["local_bank"]["entry_count"] == 1
    hits = local.post(DICT_URL, json={"query": "Vermittlung"}).raise_for_status().json()["bank"]
    assert hits[0]["standard_zh"] == "中介"


def test_dlc_import_export_toggle_and_delete(local, tmp_path):
    _, term_dir = _configure_isolated(tmp_path)
    (term_dir / "术语单源.tsv").write_text(
        TSV_HEADER
        + "en-noumenon\ten\tnoumenon / noumena\t智思物\tkant\t依 2026-10-15 规范统一。\t高频\t1\t1\t\n",
        encoding="utf-8",
    )
    (term_dir / "人名长期翻译记忆.md").write_text(
        "| Henrich, Dieter | 亨利希 | 当代德国哲学家 |", encoding="utf-8"
    )

    # 1. 从本机挂载库一键打包导出 DLC，验证无本机路径泄漏
    exp_resp = local.post(
        f"{PACKS_URL}/export-local",
        json={"name": "星注德古词典", "version": "2026.12.22", "include_names": True},
    )
    assert exp_resp.status_code == 200
    assert str(tmp_path) not in exp_resp.text
    exported = exp_resp.json()
    assert exported["schema"] == SCHEMA_VERSION
    assert len(exported["entries"]) == 2

    # 2. 导入标准 DLC JSON
    dlc_payload = {
        "schema": SCHEMA_VERSION,
        "id": "kant-extra",
        "name": "康德增补包",
        "version": "1.0.0",
        "description": "测试分享包",
        "entries": [
            {"zh": "理知世界", "forms": ["mundus intelligibilis"], "gloss": "理知世界测试释义。"}
        ],
    }
    imp = local.post(
        f"{PACKS_URL}/import",
        files={"file": ("kant-extra.termpack.json", json.dumps(dlc_payload).encode("utf-8"), "application/json")},
    )
    assert imp.status_code == 200
    assert imp.json()["id"] == "kant-extra"
    assert imp.json()["enabled"] is True

    # 3. 导入个人词库数组 JSON
    arr_payload = [{"zh": "摆荡", "forms": ["schweben"], "gloss": "费希特想象力的摆荡。"}]
    imp2 = local.post(
        f"{PACKS_URL}/import",
        files={"file": ("personal-share.json", json.dumps(arr_payload).encode("utf-8"), "application/json")},
        data={"name": "费希特小包", "version": "0.1"},
    )
    assert imp2.status_code == 200
    arr_id = imp2.json()["id"]

    # 4. 导入 TSV 文件作为 DLC
    tsv_bytes = (TSV_HEADER + "fr-diff\tfr\tdifférance\t延异\tpostmodern\t德里达术语。\t高频\t1\t0\t\n").encode("utf-8")
    imp3 = local.post(
        f"{PACKS_URL}/import",
        files={"file": ("french.tsv", tsv_bytes, "text/tab-separated-values")},
        data={"name": "法语测试包", "version": "2026.12"},
    )
    assert imp3.status_code == 200

    # 5. 验证全部启用 DLC 可被查词命中，并带 DLC· 前缀
    hits = local.post(DICT_URL, json={"query": "mundus intelligibilis"}).raise_for_status().json()["bank"]
    assert any(h["standard_zh"] == "理知世界" and h["source_file"] == "DLC·康德增补包" for h in hits)
    assert local.post(DICT_URL, json={"query": "schweben"}).raise_for_status().json()["bank"]
    assert local.post(DICT_URL, json={"query": "延异"}).raise_for_status().json()["bank"]

    # 6. 停用后立即不可命中
    patched = local.patch(f"{PACKS_URL}/kant-extra", json={"enabled": False}).raise_for_status().json()
    assert patched["enabled"] is False
    assert local.post(DICT_URL, json={"query": "mundus intelligibilis"}).raise_for_status().json()["bank"] == []

    # 7. 重新启用并导出
    local.patch(f"{PACKS_URL}/kant-extra", json={"enabled": True}).raise_for_status()
    get_exp = local.get(f"{PACKS_URL}/kant-extra/export")
    assert get_exp.status_code == 200
    assert get_exp.json()["version"] == "1.0.0"

    # 8. 卸载
    assert local.delete(f"{PACKS_URL}/{arr_id}").status_code == 200
    assert local.post(DICT_URL, json={"query": "schweben"}).raise_for_status().json()["bank"] == []


def test_dlc_url_subscribe_sync_and_ssrf_block(local, tmp_path, monkeypatch):
    _configure_isolated(tmp_path)

    # 拒绝非 HTTPS 与本机/私网地址
    assert local.post(f"{PACKS_URL}/install-url", json={"url": "http://example.com/pack.json"}).status_code == 422
    assert local.post(f"{PACKS_URL}/install-url", json={"url": "https://127.0.0.1/pack.json"}).status_code == 422
    assert local.post(f"{PACKS_URL}/install-url", json={"url": "https://localhost/pack.json"}).status_code == 422

    versions = [
        {
            "schema": SCHEMA_VERSION,
            "id": "shared-phil",
            "name": "共享哲学词典",
            "version": "1.0.0",
            "entries": [{"zh": "智思物", "forms": ["noumenon"], "gloss": "V1"}],
        },
        {
            "schema": SCHEMA_VERSION,
            "id": "shared-phil",
            "name": "共享哲学词典",
            "version": "1.1.0",
            "entries": [
                {"zh": "智思物", "forms": ["noumenon"], "gloss": "V2"},
                {"zh": "有学识的无知", "forms": ["docta ignorantia"], "gloss": "库萨的尼古拉"},
            ],
        },
    ]
    call_idx = {"i": 0}

    def fake_fetch(url: str) -> bytes:
        assert url == "https://example.org/scholium/shared.termpack.json"
        payload = versions[call_idx["i"]]
        call_idx["i"] += 1
        return json.dumps(payload, ensure_ascii=False).encode("utf-8")

    monkeypatch.setattr("app.storage.term_packs.fetch_https_json_bytes", fake_fetch)

    installed = local.post(
        f"{PACKS_URL}/install-url",
        json={"url": "https://example.org/scholium/shared.termpack.json"},
    ).raise_for_status().json()
    assert installed["version"] == "1.0.0"
    assert installed["entry_count"] == 1

    synced = local.post(f"{PACKS_URL}/shared-phil/sync").raise_for_status().json()
    assert synced["previous_version"] == "1.0.0"
    assert synced["version"] == "1.1.0"
    assert synced["entry_count"] == 2

    hits = local.post(DICT_URL, json={"query": "docta ignorantia"}).raise_for_status().json()["bank"]
    assert any(h["standard_zh"] == "有学识的无知" for h in hits)


def test_term_audit_language_isolation_and_german_case(tmp_path):
    from app.pipelines.term_audit import audit_pair_terms
    from app.storage.pack_store import PackStore

    cfg, term_dir = _configure_isolated(tmp_path)
    (term_dir / "术语单源.tsv").write_text(
        TSV_HEADER
        + "de-all\tde\tAll\t大全\tgeneral\t德语名词：大全。\t高频\t1\t0\t\n"
        + "de-idealist\tde\tIdealist\t观念论的\tgeneral\t德语名词。\t高频\t1\t0\t\n"
        + "en-content\ten\tcontent\t内容\tgeneral\t英语术语。\t高频\t1\t0\t\n"
        + "en-system\ten\tsystem\t体系\tgeneral\t英语术语。\t高频\t1\t0\t\n",
        encoding="utf-8",
    )

    class _DummyStore(PackStore):
        def __init__(self):
            pass

        def get_glossary(self, book_id: str):
            return []

    store = _DummyStore()

    # 英文段落不应误命中德语 All / Idealist，应正常命中英文 system / content
    en_text = (
        "Why are the German idealists so obsessed with a philosophical system, "
        "instead of being content to say something? Must it be all or nothing?"
    )
    zh_text = "为什么德国观念论者如此执着于一个哲学体系，而不满足于说些什么？难道非得全有或全无？"
    _, _, en_audit = audit_pair_terms(store, cfg, "dummy", zh_text, "zh", en_text, "en")
    matched_en = {h.original_term.lower() for h in en_audit.hits}
    assert "all" not in matched_en
    assert "idealist" not in matched_en
    assert "system" in matched_en
    assert "content" in matched_en

    # 未显式标语种时也能靠启发式识别英文，不混入德语名词
    _, _, en_auto = audit_pair_terms(store, cfg, "dummy", zh_text, "", en_text, "")
    matched_auto = {h.original_term.lower() for h in en_auto.hits}
    assert "all" not in matched_auto
    assert "idealist" not in matched_auto
    assert "system" in matched_auto

    # 德文段落中，小写 "all" 不应命中德语名词 All，大写 "das All" 应命中
    de_lower = "Das ist nicht all und alles, was der Geist denkt."
    _, _, de_lower_audit = audit_pair_terms(store, cfg, "dummy", "这不是心灵所思的一切。", "zh", de_lower, "de")
    assert all(h.original_term != "All" for h in de_lower_audit.hits)

    de_upper = "Die Philosophie betrachtet das All als ein Ganzes."
    _, _, de_upper_audit = audit_pair_terms(store, cfg, "dummy", "哲学将大全视为整体。", "zh", de_upper, "de")
    assert any(h.original_term == "All" and h.status == "aligned" for h in de_upper_audit.hits)

