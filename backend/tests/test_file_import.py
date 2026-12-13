"""Local browser imports. All sources, copies and packs reside under tmp_path."""
import errno
import hashlib
import io
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote
from zipfile import ZipFile

import pymupdf
import pytest
from fastapi import HTTPException
from test_page_ocr import local, make_scan
from app.ingest.book_import import local_digest
from app.storage.pack_store import PackStore

URL = "http://127.0.0.1:8420/api/v1/books/import-file"


def send(client, data, name="阅读 100% #1.PDF", **extra):
    return client.post(URL, content=data, headers={
        "Content-Type": "application/pdf", "X-PDF-Name": quote(name, safe=""), **extra,
    })


def sample(text="The river changes.", password=False):
    with pymupdf.open() as doc:
        doc.new_page().insert_text((48, 180), text, fontsize=17)
        if password:
            return doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="test", user_pw="test")
        return doc.tobytes()


def test_upload_managed_and_reuse(local, tmp_path):
    src = tmp_path/"两只钟 & Reading 100%.PDF"
    src.write_bytes(sample())
    before = src.read_bytes(), src.stat().st_mtime_ns
    result = send(local, before[0], src.name).raise_for_status().json()
    assert not result["already_exists"] and result["manifest"]["title"] == src.stem
    root = tmp_path/"packs"
    bid = result["book_id"]
    pack = root/(bid+".bookpack")
    copy = Path(result["manifest"]["primary_doc"]["abs_path"])
    assert copy == root/"pdfs"/hashlib.sha256(before[0]).hexdigest()/"source.pdf"
    assert copy.read_bytes() == before[0] and not list(pack.rglob("*.pdf"))
    base = "/api/v1/books/"+bid
    assert local.get("/api/v1/books").json()[0]["local_copy"]
    assert local.get(base+"/pdf", headers={"Range":"bytes=0-31"}).content == before[0][:32]
    local.post(base+"/highlights",json={"page_num":1,"text":"","note":"一条批注"}).raise_for_status()
    local.post(base+"/qa/stream",json={"question":"Explain","page_num":1}).raise_for_status()
    local.post(base+"/prelude/generate",json={"profile":"article"}).raise_for_status()
    local.get(base+"/prelude/stream").raise_for_status()
    files = [copy, pack/"workspace/highlights.json", pack/"workspace/threads.json",
             pack/"prelude/reading_map.md", pack/"manifest.json"]
    checks = [(f.read_bytes(),f.stat().st_mtime_ns) for f in files]
    again = send(local, before[0], "改名.pdf").raise_for_status().json()
    assert again["already_exists"] and again["book_id"] == bid
    assert checks == [(f.read_bytes(),f.stat().st_mtime_ns) for f in files]
    assert local.get(base+"/text-health").json()["status"] == "ok"
    with ZipFile(io.BytesIO(local.get(base+"/export-pack").content)) as exported:
        assert not any(n.lower().endswith(".pdf") for n in exported.namelist())
    other = send(local, sample("Another edition"), src.name).raise_for_status().json()
    assert other["book_id"] != bid
    local.delete(base).raise_for_status()
    assert not pack.exists() and copy.read_bytes() == before[0]
    assert before == (src.read_bytes(),src.stat().st_mtime_ns)
    assert not list(root.glob(".upload-*")) and not list(root.glob(".pack-*"))


def test_path_and_drop_same_book(local, tmp_path):
    path = make_scan(tmp_path/"带 空格.PDF")
    data = path.read_bytes()
    imp = local.post("/api/v1/books/import",json={"abs_path":f'"{path}"'}).raise_for_status().json()
    base = "/api/v1/books/"+imp["book_id"]
    assert send(local, data).json()["already_exists"]
    assert local.get(base).json()["primary_doc"]["abs_path"] == str(path.resolve())
    assert not (tmp_path/"packs/pdfs").exists()
    path.rename(tmp_path/"moved.pdf")
    new = send(local, data).raise_for_status().json()
    assert new["already_exists"] and new["book_id"] == imp["book_id"]
    assert local.get(base+"/pdf").content == data
    assert local.get(base+"/text-health").json()["status"] == "ok"
    copy = Path(new["manifest"]["primary_doc"]["abs_path"])
    copy.rename(tmp_path/"离线副本.pdf")
    assert send(local, data).raise_for_status().json()["already_exists"]
    assert copy.read_bytes() == data
    copy.write_bytes(b"wrong version")
    assert send(local, data).status_code == 409
    assert copy.read_bytes() == b"wrong version"


def test_bad_inputs_leave_no_pack(local, tmp_path):
    for name in ["../file.pdf",r"C:\fakepath\paper.pdf","file.exe","a.pdf:bad.pdf"]:
        assert send(local,b"bad",name).status_code == 400
    assert send(local,b"").status_code == 400
    assert send(local,b"not a PDF").status_code == 422
    assert send(local,b"%PDF-fake").status_code == 422
    assert send(local,sample(password=True)).status_code == 422
    assert send(local,b"no",**{"Content-Type":"text/plain"}).status_code == 415
    assert send(local,sample(),Origin="https://example.org").status_code == 403
    assert send(local,b"hello",**{"Content-Length":"42"}).status_code == 400
    assert local.get("/api/v1/books").json() == []
    assert not list((tmp_path/"packs").glob(".upload-*"))
    assert not list((tmp_path/"packs").rglob("*.pdf"))


def test_parallel_import_and_failure_cleanup(local, tmp_path, monkeypatch):
    data = sample()
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda n: send(local,data,str(n)+".pdf").raise_for_status().json(), range(2)))
    assert results[0]["book_id"] == results[1]["book_id"]
    assert sorted(r["already_exists"] for r in results) == [False, True]
    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "no room")
    monkeypatch.setattr(PackStore,"save_pages",full)
    assert send(local,sample("second")).status_code == 507
    root = tmp_path/"packs"
    assert len(list(root.glob("*.bookpack"))) == len(list(root.rglob("*.pdf"))) == 1
    assert not list(root.glob(".upload-*")) and not list(root.glob(".pack-*"))


@pytest.mark.parametrize("flags,attrs", [(0x40000000,0),(0,0x1000),(0,0x40000),(0,0x400000)])
def test_placeholder_not_opened(flags, attrs):
    path = SimpleNamespace(stat=lambda:SimpleNamespace(st_flags=flags,st_file_attributes=attrs))
    with pytest.raises(HTTPException) as error:
        local_digest(path)
    assert error.value.status_code == 409

def test_windows_metadata_and_no_disk(local, tmp_path, monkeypatch):
    from app.storage.assets_readonly import _is_readable_local_file
    from app.routers import books
    fake = SimpleNamespace(is_file=lambda: True)
    with monkeypatch.context() as patch:
        patch.setattr("os.lstat", lambda _: SimpleNamespace(st_file_attributes=32))
        assert _is_readable_local_file(fake)
        patch.setattr("os.lstat", lambda _: SimpleNamespace(st_file_attributes=0x400000))
        assert not _is_readable_local_file(fake)
    monkeypatch.setattr(books.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    assert send(local, sample()).status_code == 507
    assert not list((tmp_path/"packs").glob(".upload-*"))


def test_starter_guide_local_only_reuses_pack(local, tmp_path):
    url = URL.replace("import-file", "reading-sample")
    assert local.post(url, headers={"Origin": "https://other.invalid"}).status_code == 403
    assert local.get("/api/v1/books").json() == []
    book = local.post(url).raise_for_status().json()
    bid = book["book_id"]
    base = "/api/v1/books/" + bid
    guide = local.get(base + "/prelude").json()
    assert guide["status"] == "ready"
    assert [r["page_num"] for r in guide["inline_citations"]] == [1, 2]
    assert all(r["verified"] and r["phrase"] for r in guide["inline_citations"])
    assert book["manifest"]["primary_doc"]["page_count"] == 2
    path = tmp_path / "packs" / (bid + ".bookpack") / "prelude" / "reading_map.md"
    path.write_text("已修改的导读", encoding="utf8")
    assert local.post(url).json()["already_exists"]
    assert path.read_text(encoding="utf8") == "已修改的导读"
