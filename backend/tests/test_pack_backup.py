"""Exercise migration with a ZIP produced by this test and a separate PDF."""
import io
import json
from pathlib import Path
from zipfile import ZipFile

import pytest
from test_page_ocr import local
from test_file_import import sample, send

from app.config import get_settings
from app.ingest.book_import import import_pdf, local_digest
from app.storage.pack_store import PackStore


def test_migration_relinks_only_source(local, tmp_path):
    data = sample("Which clock is reliable?")
    original = send(local, data).raise_for_status().json()
    bid = original["book_id"]
    source = Path(original["manifest"]["primary_doc"]["abs_path"])
    base = "/api/v1/books/" + bid
    local.post(base+"/highlights", json={"page_num":1, "text":"", "note":"判断的根据"}).raise_for_status()
    local.post(base+"/qa/stream", json={"question":"Explain", "page_num":1}).raise_for_status()
    local.post(base+"/prelude/generate", json={"profile":"article"}).raise_for_status()
    local.get(base+"/prelude/stream").raise_for_status()
    pack = tmp_path/"packs"/(bid+".bookpack")
    # Distinct active and historical OCR payloads must survive unchanged,
    # including files that did not exist in the earliest bookpack schema.
    for subdir, text in [("ocr/pages", "校订稿"), ("ocr/versions/1", "识别初稿")]:
        folder = pack/subdir
        folder.mkdir(parents=True, exist_ok=True)
        (folder/"1.json").write_text(json.dumps({"text": text}), encoding="utf8")
    manifest = pack/"manifest.json"
    raw = json.loads(manifest.read_bytes())
    raw["extension"] = {"reader": "old"}
    raw["primary_doc"]["custom_labels"] = {"1":"A12"}
    manifest.write_text(json.dumps(raw), encoding="utf8")
    saved = {p.relative_to(pack):p.read_bytes() for p in pack.rglob("*") if p.is_file()}
    archive = local.get(base+"/export-pack").raise_for_status()
    new = PackStore(get_settings().model_copy(update={"data_dir":tmp_path/"新书库 B"}))
    with ZipFile(io.BytesIO(archive.content)) as zf:
        assert zf.testzip() is None
        assert set(zf.namelist()) == {pack.name+"/"+p.as_posix() for p in saved}
        zf.extractall(new.root)
    relocated = tmp_path/"另一位置.PDF"
    source.rename(relocated)
    assert not new.list_books()[0].source_exists
    book, reused = import_pdf(new, relocated, local_digest(relocated), "auto", None)
    assert reused and book.book_id == bid and len(new.list_books()) == 1
    assert new.list_books()[0].source_exists
    assert any(m.role == "assistant" for t in new.get_threads(bid) for m in t.messages)
    assert new.get_highlights(bid)[0].note == "判断的根据"
    assert new.get_prelude_bundle(bid).status == "ready"
    raw["primary_doc"]["abs_path"] = str(relocated)
    assert json.loads((new.pack_dir(bid)/"manifest.json").read_bytes()) == raw
    assert relocated.read_bytes() == data
    for path, content in saved.items():
        assert (pack/path).read_bytes() == content
        if path.name != "manifest.json":
            assert (new.pack_dir(bid)/path).read_bytes() == content


def test_export_excludes_uncommitted_files_and_pdf(local, tmp_path):
    bid = send(local, sample()).json()["book_id"]
    pack = tmp_path/"packs"/(bid+".bookpack")
    for name in ("extra.PDF", ".env", "ai_config.json", "workspace/.threads.json.1234.tmp"):
        (pack/name).write_bytes(b"fixture")
    archive = local.get("/api/v1/books/"+bid+"/export-pack").raise_for_status()
    with ZipFile(io.BytesIO(archive.content)) as zf:
        assert not any(zf.read(f)==b"fixture" for f in zf.namelist())


@pytest.mark.parametrize("failure", ["link", "placeholder", "changed"])
def test_export_refuses_incomplete_snapshot(local, tmp_path, monkeypatch, failure):
    import tempfile
    import app.storage.pack_store as storage
    bid = send(local, sample()).json()["book_id"]
    pack = tmp_path/"packs"/(bid+".bookpack")
    target = pack/"workspace/highlights.json"
    if failure == "link":
        try:
            target.symlink_to(pack/"manifest.json")
        except OSError:
            pytest.skip("No local symlink permission")
    elif failure == "placeholder":
        target.write_bytes(b"[]")
        ino = target.stat().st_ino
        monkeypatch.setattr(storage,"is_placeholder",lambda info: info.st_ino == ino)
    else:
        old = ZipFile.write
        def write(self,*args,**kwargs):
            old(self,*args,**kwargs)
            target.write_bytes(b"[]")
        monkeypatch.setattr(ZipFile,"write",write)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    response = local.get("/api/v1/books/"+bid+"/export-pack")
    assert response.status_code == 409
    assert not list(tmp_path.glob("scholium-export-*"))


def test_corrupt_progress_isolated_and_preserved(local, tmp_path):
    bid = send(local, sample("Isolate this book")).json()["book_id"]
    normal = send(local, sample("Still readable")).json()["book_id"]
    state = tmp_path/"packs"/(bid+".bookpack")/"workspace/reading_state.json"
    broken = b'{"last_page": 2,'
    state.write_bytes(broken)
    base = "/api/v1/books/" + bid
    shelf = local.get("/api/v1/books").raise_for_status().json()
    assert {book["book_id"] for book in shelf} == {bid, normal}
    assert [b["book_id"] for b in shelf if b.get("progress_blocked")] == [bid]
    assert local.get(base+"/reading-state").json()["progress_blocked"]
    assert local.patch(base+"/reading-state", json={"last_page": 1}).status_code == 409
    assert state.read_bytes() == broken
    assert local.get(base+"/pdf").status_code == 200
    assert local.get(base+"/export-pack").status_code == 200
    state.write_bytes(b'{"last_page":1}')
    assert local.patch(base+"/reading-state", json={"last_page": 1}).status_code == 200


def test_delete_refuses_nested_pdf(local, tmp_path):
    bid = send(local, sample()).json()["book_id"]
    pack = tmp_path/"packs"/(bid+".bookpack")
    nested = pack/"workspace"/".my-original.PdF"
    data = sample("A different original")
    nested.write_bytes(data)
    assert local.delete("/api/v1/books/" + bid).status_code == 409
    assert nested.read_bytes() == data
    assert (pack/"manifest.json").exists()


def test_cloud_progress_blocks_read_write_and_removal(local, tmp_path, monkeypatch):
    import app.storage.pack_store as storage
    bid = send(local, sample("A cloud placeholder")).json()["book_id"]
    base = "/api/v1/books/" + bid
    state = tmp_path/"packs"/(bid+".bookpack")/"workspace/reading_state.json"
    data, ino = state.read_bytes(), state.stat().st_ino
    read_bytes = Path.read_bytes

    def protect(path):
        assert path != state, "reading progress should not hydrate a placeholder"
        return read_bytes(path)

    with monkeypatch.context() as guard:
        guard.setattr(storage, "is_placeholder", lambda info: info.st_ino == ino)
        guard.setattr(Path, "read_bytes", protect)
        assert local.get(base+"/reading-state").json()["progress_blocked"]
        assert local.patch(base+"/reading-state", json={"last_page":1}).status_code == 409
        assert local.delete(base).status_code == 409
    assert state.read_bytes() == data
    assert not local.get(base+"/reading-state").json()["progress_blocked"]


def test_failed_progress_replace_keeps_last_commit(local, tmp_path, monkeypatch):
    import app.storage.pack_store as storage
    from app.schemas.bookpack import ReadingState
    bid = send(local, sample("A temporary lock")).json()["book_id"]
    store = PackStore(get_settings())
    path = store.pack_dir(bid)/"workspace/reading_state.json"
    before = path.read_bytes()
    replace = storage.os.replace
    attempts = []

    def locked(source, dest):
        if Path(dest) == path:
            attempts.append(dest)
            error = PermissionError("locked")
            error.winerror = 32
            raise error
        return replace(source, dest)

    with monkeypatch.context() as guard:
        guard.setattr(storage.os, "replace", locked)
        with pytest.raises(PermissionError):
            store.save_reading_state(bid, ReadingState(zoom=1.3))
    assert len(attempts) > 1
    assert path.read_bytes() == before and not list(path.parent.glob("*.tmp"))
    store.save_reading_state(bid, ReadingState(zoom=1.3))
    assert store.get_reading_state(bid).zoom == 1.3


def restore(client, data):
    return client.post("http://127.0.0.1/api/v1/books/import-pack", content=data,
                       headers={"Content-Type":"application/zip"})


@pytest.mark.parametrize("count", [1, 2])
def test_restore_backup(local, count):
    base = "/api/v1/books"
    docs = [sample("Sample text number %d" % i) for i in range(count)]
    books = [send(local, doc).raise_for_status().json() for doc in docs]
    ids = [book["book_id"] for book in books]
    if count == 1:
        response = local.get(base+"/"+ids[0]+"/export-pack")
    else:
        response = local.post(base+"/export-packs", json={"book_ids": ids+ids})
        assert "scholium-bookpacks-backup.zip" in response.headers["content-disposition"]
    data = response.raise_for_status().content
    with ZipFile(io.BytesIO(data)) as archive:
        assert len(set(archive.namelist())) == len(archive.namelist())
        assert not any(n.lower().endswith((".pdf","ai_config.json")) for n in archive.namelist())
    assert restore(local, data).status_code == 409
    for bid in ids:
        local.delete(base+"/"+bid).raise_for_status()
    result = restore(local, data).raise_for_status().json()
    assert {b["book_id"] for b in result if b["source_exists"]} == set(ids)
    for book, doc in zip(books, docs):
        assert Path(book["manifest"]["primary_doc"]["abs_path"]).read_bytes() == doc
    duplicate = books[0]["manifest"]
    duplicate["book_id"] = "different"
    buf = io.BytesIO()
    with ZipFile(buf, "w") as z:
        z.writestr("different.bookpack/manifest.json", json.dumps(duplicate))
    assert restore(local, buf.getvalue()).status_code == 409
    assert len(local.get(base).json()) == count


@pytest.mark.parametrize("name", ["../out", "/out", "C:/out", "bad\\path", "sub/AI_config.JSON",
                                 "sub/hidden.PDF", "workspace/reading_state.json", "primary/pages.json", "link"])
def test_restore_rejects_unsafe_archive(local, tmp_path, name):
    from zipfile import ZipInfo
    book = send(local, sample()).json()["manifest"]
    book["book_id"] = "temp"
    buf = io.BytesIO()
    with ZipFile(buf, "w") as z:
        z.writestr("temp.bookpack/manifest.json", json.dumps(book))
        member = ZipInfo("temp.bookpack/" + name)
        if name == "link":
            member.external_attr = 0o120777 << 16
        z.writestr(member, b"bad")
    assert restore(local, buf.getvalue()).status_code == 422
    assert not (tmp_path/"packs/temp.bookpack").exists()


def test_backup_limits_and_local_guard(local, monkeypatch):
    from app.routers import books
    from app.storage import pack_store
    base = "/api/v1/books"
    assert local.post(base+"/import-pack", content=b"bad").status_code == 403
    for ids in ([], ["../other"], ["bad/segment"], ["a"] * 51):
        assert local.post(base+"/export-packs", json={"book_ids":ids}).status_code == 422
    monkeypatch.setattr(books, "ZIP_LIMIT", 1024)
    assert restore(local, b"0" * 1025).status_code == 413
    import zipfile
    buf = io.BytesIO()
    with ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("test.bookpack/manifest.json", b"0" * 4096)
    monkeypatch.setattr(pack_store, "ZIP_LIMIT", 1024)
    assert "解压" in restore(local, buf.getvalue()).json()["detail"]


def test_old_pack_without_source_or_coverage(local, tmp_path):
    book = send(local, sample()).json()["manifest"]
    bid = book["book_id"]
    base = "/api/v1/books/" + bid
    data = local.get(base+"/export-pack").raise_for_status().content
    local.delete(base).raise_for_status()
    book["primary_doc"]["abs_path"] = str(tmp_path / "unavailable.pdf")
    for key in ("scope", "selected_node_ids", "covered_node_ids", "completed_batches", "total_batches"):
        book["prelude_state"].pop(key)
    buf = io.BytesIO()
    with ZipFile(io.BytesIO(data)) as original, ZipFile(buf, "w") as archive:
        for name in original.namelist():
            archive.writestr(name, json.dumps(book) if name.endswith("/manifest.json") else original.read(name))
    assert restore(local, buf.getvalue()).raise_for_status().json()[0]["source_exists"] is False
    bundle = local.get(base+"/prelude").raise_for_status().json()
    assert bundle["scope"] == "full" and bundle["selected_node_ids"] == []
    assert local.get(base+"/toc").is_success
