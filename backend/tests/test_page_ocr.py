"""Isolated scanner fixtures shared by offline and opt-in desktop OCR checks."""
import hashlib
import json
from pathlib import Path

import pymupdf
import pytest


def make_scan(path: Path, mixed=False, headings=("Reading the original page", "Next chapter")):
    with pymupdf.open() as doc:
        for heading in headings:
            with pymupdf.open() as src:
                src_page = src.new_page(width=595, height=842)
                src_page.insert_text((64, 124), heading, fontsize=28, fontname="tiro")
                src_page.insert_text((64, 186), "Knowledge and experience", fontsize=22)
                src_page.insert_text((64, 236), "The book remains unchanged.", fontsize=18)
                img = src_page.get_pixmap(matrix=pymupdf.Matrix(2,2)).tobytes()
            pg = doc.new_page(width=595, height=842)
            pg.insert_image(pg.rect, stream=img)
        if mixed:
            page = doc.new_page(width=595, height=842)
            page.insert_text((72, 140), "Short native text", fontsize=16)
        doc.save(path)
    return path


@pytest.fixture
def local(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app.config import get_settings
    from app.main import create_app
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "packs"))
    monkeypatch.setenv("SCHOLIUM_LLM_PROVIDER", "mock")
    get_settings.cache_clear()
    with TestClient(create_app()) as app:
        yield app
    get_settings.cache_clear()


def test_scan_ocr_sidecar(local, tmp_path, monkeypatch):
    from app.pipelines import page_ocr
    pdf = make_scan(tmp_path / "原件 with spaces.pdf")
    before = pdf.read_bytes()
    req = {"abs_path": f'"{pdf}"'}
    imp = local.post("/api/v1/books/import", json=req).json()
    bid = imp["book_id"]
    base = "/api/v1/books/" + bid
    assert not imp["manifest"]["primary_doc"]["has_text_layer"]
    assert local.get("/api/v1/books").json()[0]["textless_count"] == 2
    assert local.get(base + "/pages/2").json()["text"] == ""
    assert local.get(base + "/pdf").content == before
    assert local.get(base + "/ocr/1").json() is None
    assert local.get(base + "/ocr/3").status_code == 404
    params = dict(engine="tesseract", language="eng")
    assert local.post(base + "/ocr/0", json=params).status_code == 404
    assert local.post(base + "/ocr/1", json={**params, "path": "bad"}).status_code == 422
    calls = []
    def recognize(path, page, *args):
        calls.append(page)
        return [page_ocr.OcrLine(text="test", confidence=.91, bbox=(.1,.2,.4,.5))]
    monkeypatch.setattr(page_ocr, "recognize", recognize)
    root = tmp_path / "packs" / (bid+".bookpack")
    pages = root / "primary/pages.json"
    original_pages = pages.read_bytes()
    first = local.post(base + "/ocr/1", json=params).json()
    assert first["source_sha256"] == hashlib.sha256(before).hexdigest()
    assert first["lines"][0]["bbox"] == [.1,.2,.4,.5]
    assert local.post(base + "/ocr/1", json=params).json() == first
    assert local.get(base + "/ocr/2").json() is None and calls == [1]
    assert pages.read_bytes() == original_pages
    monkeypatch.setattr(page_ocr, "recognize", lambda *args: [])
    assert local.post(base + "/ocr/1", json={**params, "force": True}).status_code == 422
    assert local.get(base + "/ocr/1").json() == first
    local.post(base + "/highlights", json={"page_num":1,"text":"","note":"annotation","rects":[]}).raise_for_status()
    pages.write_bytes(b"broken")
    assert local.get(base + "/text-health").json()["status"] == "corrupt"
    local.post(base + "/repair-text").raise_for_status()
    assert local.get(base + "/text-health").json()["status"] == "ok"
    assert local.get(base + "/ocr/1").json() == first
    assert local.get(base + "/highlights").json()[0]["note"] == "annotation"
    assert local.post("/api/v1/books/import", json=req).json()["already_exists"]
    assert pdf.read_bytes() == before
    pdf.write_bytes(b"other edition")
    assert local.post(base + "/ocr/1", json=params).status_code == 409
    (root / "ocr/pages/1.json").write_text(json.dumps({**first, "source_sha256":"other"}))
    assert local.get(base + "/ocr/1").json() is None


def test_mixed_short_and_unavailable(local, tmp_path, monkeypatch):
    from app.pipelines import page_ocr
    pdf = make_scan(tmp_path / "mixed.pdf", mixed=True)
    imp = local.post("/api/v1/books/import", json={"abs_path":str(pdf)}).json()
    base = "/api/v1/books/" + imp["book_id"]
    info = imp["manifest"]["primary_doc"]
    assert info["has_text_layer"] and info["textless_pages"] == [1,2]
    assert "Short native" in local.get(base + "/pages/3").text
    assert local.post(base + "/qa/stream", json={"page_num":2,"question":"?"}).status_code == 409
    monkeypatch.setattr(page_ocr, "engines", lambda _: {})
    assert local.get("/api/v1/system/ocr").json() == {}
    assert local.post(base + "/ocr/1",json={"engine":"tesseract","language":"eng"}).status_code == 422
    assert local.get(base+"/pdf").status_code == 200


def test_windows_discovery_and_pipe(tmp_path, monkeypatch):
    from app.pipelines import page_ocr
    from types import SimpleNamespace
    exe = tmp_path / "Program Files/Tesseract-OCR/tesseract.exe"
    exe.parent.mkdir(parents=True)
    exe.touch(mode=0o700)
    monkeypatch.setattr(page_ocr, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setenv("ProgramFiles", str(exe.parents[1]))
    monkeypatch.setenv("GEMINI_API_KEY","fake")
    monkeypatch.setattr(page_ocr.subprocess,"CREATE_NO_WINDOW",0x08000000,raising=False)
    monkeypatch.setattr(page_ocr.subprocess,"BELOW_NORMAL_PRIORITY_CLASS",0x4000,raising=False)
    assert page_ocr.tesseract_path("") == exe
    assert page_ocr.tesseract_path(str(exe)) == exe
    assert page_ocr.tesseract_path(str(exe.with_suffix(".bat"))) is None
    assert page_ocr.tesseract_path(str(exe.with_name("absent.exe"))) is None
    def run(args, **kw):
        assert args[0] == str(exe) and not kw.get("shell") and kw["creationflags"] == (0x08004000 if kw["input"] else 0x08000000)
        assert kw["env"]["OMP_THREAD_LIMIT"] == "1"
        assert "GEMINI_API_KEY" not in kw["env"]
        if args[1] == "--list-langs":
            return SimpleNamespace(stdout=b"List of available languages (3):\r\neng\r\nchi_sim\r\nosd\r\n")
        assert kw["input"] == b"png" and args[1:] == ["stdin","stdout","-l","chi_sim+eng","tsv"]
        return SimpleNamespace(stdout="5\t1\t1\t1\t1\t1\t10\t10\t20\t20\t90\t原\r\n5\t1\t1\t1\t1\t2\t30\t10\t20\t20\t80\t文\r\n".encode())
    monkeypatch.setattr(page_ocr.subprocess,"run",run)
    monkeypatch.setattr(page_ocr,"raster", lambda *args: (b"png",100,100))
    assert page_ocr.engines("") == {"tesseract":["chi_sim+eng","chi_sim","eng"]}
    lines = page_ocr.recognize(tmp_path/"含 空格.pdf", 1, "tesseract","chi_sim+eng","")
    assert [w.bbox for w in lines[0].words] == [(.1,.1,.3,.3),(.3,.1,.5,.3)]
    assert lines[0].text == "原文" and lines[0].confidence == .85 and lines[0].bbox == (.1,.1,.5,.3)
    with pytest.raises(page_ocr.OcrError):
        page_ocr.recognize(tmp_path/"x.pdf",1,"tesseract","--bad","")


def test_offline_mixed_language_availability(monkeypatch):
    from app.pipelines import page_ocr
    monkeypatch.setattr(page_ocr, "tesseract_path", lambda _: "tesseract")
    monkeypatch.setattr(page_ocr, "_run", lambda *a, **kw: "eng\nchi_sim\nchi_tra\ndeu\ngrc\ndeu_latf\nosd")
    options = page_ocr.engines("")["tesseract"]
    assert options[:3] == ["chi_sim+eng","chi_tra+eng","deu+eng"]
    assert options[-2:] == ["chi_sim+eng+deu","chi_tra+eng+deu"]
    assert "grc" in options and "deu_latf" in options
    monkeypatch.setattr(page_ocr, "_run", lambda *a, **kw: "eng\nchi_sim")
    assert not any("deu" in s for s in page_ocr.engines("")["tesseract"])


def test_ocr_consent_and_context_isolation(local, tmp_path, monkeypatch):
    from app.llm.mock_provider import MockLLMProvider
    from app.pipelines import page_ocr

    pdf = make_scan(tmp_path / "混合.pdf", mixed=True)
    bid = local.post("/api/v1/books/import", json={"abs_path": str(pdf)}).json()["book_id"]
    base = "/api/v1/books/" + bid
    calls = []
    original = MockLLMProvider.stream_chat

    async def observe(self, system, messages, **kwargs):
        calls.append((system, messages))
        async for chunk in original(self, system, messages, **kwargs):
            yield chunk

    monkeypatch.setattr(MockLLMProvider, "stream_chat", observe)
    def recognize(_path, page, *args):
        return [page_ocr.OcrLine(text="第一处 Knowledge" if page == 1 else "another-scan",
                                 confidence=.83, bbox=(.1,.2,.5,.3)),
                page_ocr.OcrLine(text="and experience", confidence=.81, bbox=(.1,.3,.5,.4))]
    monkeypatch.setattr(page_ocr, "recognize", recognize)
    params = {"engine": "tesseract", "language": "eng"}
    revision = local.post(base + "/ocr/1", json=params).json()["revision"]
    second = local.post(base + "/ocr/2", json=params).json()["revision"]
    assert second != revision
    thread = local.post(base + "/threads", json={}).json()["thread_id"]
    def ask(**params):
        return local.post(base + "/qa/stream", json={"thread_id": thread, "question": "这句话？", **params})
    selection = dict(page_num=1, selected_text="Knowledge and experience", ocr_revision=revision)
    payload = dict(ocr_revision=revision, selection=selection)
    assert ask().status_code == 409
    assert ask(**payload, mode="agent").status_code == 409
    assert ask(ocr_revision=second).status_code == 409
    assert ask(ocr_revision=revision, page_num=3).status_code == 409
    assert ask(ocr_revision=revision, selection={**selection, "selected_text": "fake"}).status_code == 409
    assert not calls
    first = ask(**payload, reading_mode="close").text
    assert "event: done" in first and "原书页码实证" not in first and "【原文】" not in first
    system, messages = calls[-1]
    assert "本轮阅读模式：精读" in system and "机器转写" in system
    assert "第一处 Knowledge" in messages[-1]["content"]
    assert "Short native" not in str(calls) and "another-scan" not in str(calls)
    answer = local.get(base + "/threads").json()[0]["messages"][-1]
    assert "原书页码实证" not in answer["content"] and "【OCR 转写】" in answer["content"]
    assert answer["context_manifest"]["ocr_revision"] == revision
    assert answer["citation_pages"] == [1]
    ref, = answer["citations"]
    assert ref["tier"] == "ocr" and not ref["verified"]
    assert ref["phrase"] == selection["selected_text"] and ref["bbox"] == [.1,.2,.5,.3]
    ask(ocr_revision=revision, question="继续展开", reading_mode="research").raise_for_status()
    assert "研究讨论" in calls[-1][0] and len(calls[-1][1]) == 3
    ask(ocr_revision=second, page_num=2, question="换页", reading_mode="guide").raise_for_status()
    assert "本轮阅读模式：导读" in calls[-1][0] and len(calls[-1][1]) == 1
    assert "Knowledge" not in str(calls[-1])
    ask(page_num=3, question="原生页").raise_for_status()
    assert "Short native" in str(calls[-1]) and "another-scan" not in str(calls[-1])
    assert "Knowledge" not in str(calls[-1]) and len(calls[-1][1]) == 1
    pdf.write_bytes(b"wrong edition")
    assert ask(**payload).status_code == 409 and len(calls) == 4


def test_ocr_history_revision_and_bad_cache(local, tmp_path, monkeypatch):
    from app.pipelines import page_ocr
    from app.pipelines.ocr_reading import ocr_citations, transcript

    pdf = make_scan(tmp_path / "scan.pdf")
    bid = local.post("/api/v1/books/import", json={"abs_path":str(pdf)}).json()["book_id"]
    base = "/api/v1/books/" + bid
    root = tmp_path / "packs" / (bid + ".bookpack")
    path = root / "ocr/pages/1.json"
    lines = [page_ocr.OcrLine(text="The old line", confidence=.8, bbox=(.1,.2,.5,.3))]
    monkeypatch.setattr(page_ocr, "recognize", lambda *args: lines)
    def recognize():
        return local.post(base + "/ocr/1", json={"engine":"vision","language":"auto","force":True}).json()
    record = recognize()
    old_revision = record.pop("revision")
    path.write_text(json.dumps(record))  # old v1 archive, without a computed revision
    assert local.get(base + "/ocr/1").json()["revision"] == old_revision
    doc = transcript(page_ocr.PageOcr.model_validate(record), 2)
    _, refs = ocr_citations("「old line」[[p:1]]「absent」[[p:1]]「old line」[[p:2]]", doc, 1)
    assert [ref.phrase for ref in refs] == ["old line", None, None]
    assert all(not ref.verified for ref in refs)
    request = dict(question="请解释「old line」", ocr_revision=old_revision)
    local.post(base + "/qa/stream", json=request).raise_for_status()
    local.post(base + "/highlights", json=dict(page_num=1, text="old line", ocr_revision=old_revision,
                                               rects=[[.2,.2,.5,.3]])).raise_for_status()
    def historical():
        return local.get(base + "/threads").json()[0]["messages"][-1]["citations"][0]
    protected = [pdf, root/"primary/pages.json", root/"workspace/threads.json", root/"workspace/highlights.json"]
    before = [p.read_bytes() for p in protected]
    assert historical()["phrase"] == "old line"
    assert recognize()["revision"] == old_revision
    lines[0] = lines[0].model_copy(update={"bbox": (.2,.2,.5,.3)})
    assert recognize()["revision"] != old_revision
    assert local.post(base + "/qa/stream", json=request).status_code == 409
    for damaged in (None, b"broken"):
        if damaged is not None:
            path.write_bytes(damaged)
        ref = historical()
        assert not ref["verified"] and ref["tier"] == "ocr"
        assert ref["bbox"] is None and ref["phrase"] is None
    path.write_text(json.dumps(record))
    local.post(base + "/citations/reverify").raise_for_status()
    assert historical()["phrase"] == "old line"
    assert [p.read_bytes() for p in protected] == before

@pytest.mark.asyncio
async def test_ocr_stream_split_labels():
    from app.llm.base import StreamChunk
    from app.pipelines.ocr_reading import ocr_stream
    async def split():
        for char in "[原书页码实证]【原文】「摘录」[[p:1]]【解释】待核实。":
            yield StreamChunk(delta=char)
        yield StreamChunk(event_type="done", done=True)

    events = [c async for c in ocr_stream(split())]
    text = "".join(c.delta for c in events)
    assert "原书页码实证" not in text and "【原文】" not in text
    assert "【OCR 转写】「摘录」[[p:1]]【解释】待核实。" in text
    assert events[-1].done
