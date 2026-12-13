"""Only generated terms and fixtures in the caller's temporary directory."""
import json
import sqlite3

from test_page_ocr import local

URL = "http://127.0.0.1:8420/api/v1/assets/dictionary"


def test_dictionary_lookup(local, tmp_path):
    from app.config import get_settings
    cfg = get_settings()
    terms = tmp_path / "个人"
    terms.mkdir()
    cfg.term_bank_dir = terms
    cfg.library_data_dir = tmp_path
    cfg.fts_db_path = tmp_path / "词典 #1.sqlite3"
    lexicons = tmp_path / "lexicons"
    lexicons.mkdir()
    bank = terms / "德语术语长期翻译记忆.md"
    bank.write_text("| Verstand / understanding | 知性 | 测试译注 |", encoding="utf8")
    data = lexicons / "index.json"
    data.write_text(json.dumps({"title": "样本辞书", "book_id": "test", "entries": [
        None, {"headword":"知性", "start_page":"错误页"},
        {"headword":"知性", "start_page":5}
    ]}), encoding="utf8")
    with sqlite3.connect(cfg.fts_db_path) as conn:
        conn.execute("create table pages (book_id text, unit_index integer, unit_label text, body text)")
        conn.execute("insert into pages values ('test', 5, '5', '样本释义')")
    conn.close()
    files = [bank, data, cfg.fts_db_path]
    before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in files]
    response = local.post(URL, json={"query": "知性"}).raise_for_status().json()
    assert response["bank"][0]["standard_zh"] == "知性"
    assert response["lexicons"] == [{"headword":"知性","lexicon_title":"样本辞书","excerpt":"样本释义","pages":"p.5"}]
    assert str(tmp_path) not in str(response)
    assert local.post(URL, json={"query":"Verstand"}).json()["bank"][0]["notes"] == "测试译注"
    assert before == [(p.read_bytes(), p.stat().st_mtime_ns) for p in files]


def test_dictionary_unavailable_and_restrictions(local, tmp_path):
    from app.config import get_settings
    cfg = get_settings()
    cfg.term_bank_dir = cfg.library_data_dir = tmp_path / "absent"
    assert local.post(URL, json={"query":"知性"}).json() == {"bank": [], "lexicons": []}
    assert local.post(URL, json={"query":" "}).status_code == 422
    assert local.post(URL, json={"query":"x"*101}).status_code == 422
    assert local.post(URL, json={"query":"知性"}, headers={"origin":"https://other.invalid"}).status_code == 403
    assert local.post("/api/v1/assets/dictionary", json={"query":"知性"}).status_code == 403
