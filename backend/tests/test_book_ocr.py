"""Offline book OCR acceptance: real pack I/O, synthetic PDFs and model requests."""
import time
from threading import Event

import pytest
from test_page_ocr import local, make_scan
from app.pipelines import page_ocr
from app.llm.mock_provider import MockLLMProvider


def fixture(local, tmp_path, monkeypatch, *, mixed=True):
    pdf = make_scan(tmp_path/"含 空格.pdf", mixed=mixed)
    bid = local.post("/api/v1/books/import", json={"abs_path": str(pdf)}).json()["book_id"]
    base = "/api/v1/books/" + bid
    root = tmp_path/"packs"/(bid+".bookpack")
    monkeypatch.setattr(page_ocr, "engines", lambda *_: {"tesseract":["eng"],"vision":["auto"]})
    return pdf, base, root


def wait_for(local, url, state):
    for _ in range(250):
        data = local.get(url).json()
        if data and data["state"] == state and not data["in_flight"]:
            return data
        time.sleep(.025)
    pytest.fail(str(data))


TESS = dict(engine="tesseract", language="eng")


def line(text, score=.94):
    return page_ocr.OcrLine(text=text, confidence=score, bbox=(.1,.15,.6,.2))


def test_pause_retry_and_increment(local, tmp_path, monkeypatch):
    pdf, base, root = fixture(local, tmp_path, monkeypatch)
    url = base+"/ocr-job"
    calls = []
    entered, release = Event(), Event()

    def recognize(path, page, engine, *args):
        calls.append((page, engine))
        if page == 1:
            entered.set()
            release.wait(5)
        if page == 2 and engine == "tesseract":
            raise page_ocr.OcrError("语言包异常")
        return [line("Unicode ﬁle" if page == 1 else "第二页 English")]

    monkeypatch.setattr(page_ocr, "recognize", recognize)
    local.post(base+"/highlights", json={"page_num":1,"note":"保留","text":""}).raise_for_status()
    local.post(base+"/threads", json={"title":"历史问题"}).raise_for_status()
    protected = [pdf, root/"primary/pages.json", root/"workspace/highlights.json",
                 root/"workspace/threads.json", root/"manifest.json"]
    before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in protected]
    job = local.post(url,json=dict(action="start",**TESS)).json()
    assert entered.wait(3)
    assert local.post(url,json=dict(action="pause",job_id="old")).status_code == 409
    assert local.post(base+"/ocr/1",json=TESS).status_code == 409
    local.post(url,json=dict(action="pause",job_id=job["id"])).raise_for_status()
    release.set()
    paused = wait_for(local, url, "paused")
    assert paused["cursor"] == 1 and paused["total"] == 2 and paused["native"] == 1
    local.post(url,json=dict(action="resume",job_id=job["id"])).raise_for_status()
    job = wait_for(local,url,"finished")
    assert job["failed"] == {"2":"语言包异常"}
    local.post(url,json=dict(action="retry",job_id=job["id"],engine="vision",language="auto")).raise_for_status()
    done = wait_for(local,url,"finished")
    assert done["total"] == 1 and not done["failed"]
    local.post(url,json=dict(action="start",job_id=done["id"],**TESS)).raise_for_status()
    assert wait_for(local,url,"finished")["skipped"] == 2
    assert calls == [(1,"tesseract"),(2,"tesseract"),(2,"vision")]
    for n,q in enumerate(["file","第二页English","Short native"],1):
        hit, = local.get(base+"/search",params={"q":q}).json()
        assert hit["page_num"] == n
        assert bool(hit["ocr"]) == (n < 3)
    assert [(p.read_bytes(),p.stat().st_mtime_ns) for p in protected] == before


def test_review_is_immutable_and_versioned(local,tmp_path,monkeypatch):
    pdf, base, root = fixture(local,tmp_path,monkeypatch,mixed=False)
    raw = "untrustworthy reading"
    monkeypatch.setattr(page_ocr,"recognize",lambda *args:[line(raw,.41)])
    url = base+"/ocr/1"
    first = local.post(url,json=TESS).json()
    assert first["quality"] == "low"
    endpoint = base+"/qa/stream"
    assert local.post(endpoint,json=dict(question="test",ocr_revision=first["revision"])).status_code == 409
    assert local.post(base+"/prelude/generate",json={"include_ocr":True}).status_code == 409
    assert local.get(base+"/search",params={"q":"untrustworthy"}).json()[0]["ocr"]["quality"] == "low"
    edits = url+"/versions"
    update = dict(expected=first["revision"],lines=["Confirmed wording"])
    current = local.post(edits,json=update).json()
    assert current["corrected"] and current["revision"] != first["revision"]
    assert local.post(edits,json=update).status_code == 409
    response = local.post(endpoint,json=dict(question="解释「Confirmed wording」",ocr_revision=current["revision"]))
    assert "人工校订" in response.text and "原书页码实证" not in response.text
    archive = root/"workspace/threads.json"
    history = archive.read_bytes()
    monkeypatch.setattr(page_ocr,"recognize",lambda *args:[line("different machine reading")])
    assert local.post(url,json=dict(engine="vision",language="auto",force=True)).json() == current
    rows = local.get(edits).json()
    assert len(rows) == 3
    assert local.get(base+"/search",params={"q":"different"}).json() == []
    def select(rev, key):
        return local.post(edits,json={"expected":rev,"version":key}).json()
    other = select(current["revision"],rows[0]["key"])
    assert other["engine"] == "vision"
    assert local.get(base+"/threads").json()[0]["messages"][-1]["citations"][0]["phrase"] is None
    assert select(other["revision"], rows[1]["key"]) == current
    ref = local.get(base+"/threads").json()[0]["messages"][-1]["citations"][0]
    assert ref["phrase"] == "Confirmed wording" and ref["tier"] == "reviewed" and not ref["verified"]
    assert archive.read_bytes() == history


@pytest.mark.parametrize("profile",["article","monograph"])
def test_guide_book_context_and_trust(profile,local,tmp_path,monkeypatch):
    pdf, base, root = fixture(local,tmp_path,monkeypatch)
    monkeypatch.setattr(page_ocr,"recognize",lambda path,n,*args:
                        [line("Original Alpha GW 42" if n==1 else "DO NOT PASS",.92 if n==1 else .35)])
    raw = (root/"primary/pages.json").read_bytes()
    first = local.post(base+"/ocr/1",json=TESS).json()
    local.post(base+"/ocr/2",json=TESS).raise_for_status()
    requests = []
    original = MockLLMProvider.complete_json

    async def capture(self, system, user, schema):
        requests.append((system,user))
        result, usage = await original(self,system,user,schema)
        if hasattr(result,"reading_map_md"):
            result.reading_map_md = '[原书页码实证]「Original Alpha」[[p:1]]「Short native」[[p:3]]'
        return result,usage

    monkeypatch.setattr(MockLLMProvider,"complete_json",capture)
    local.post(base+"/prelude/generate",json=dict(profile=profile,include_ocr=True)).raise_for_status()
    for _ in range(120):
        bundle = local.get(base+"/prelude").json()
        if bundle["status"] == "ready":
            break
        time.sleep(.025)
    assert bundle["status"] == "ready"
    assert len(requests) == (1 if profile=="article" else 2)
    assert all("扫描材料规则" in system for system,_ in requests)
    assert "DO NOT PASS" not in str(requests) and "Original Alpha" in str(requests)
    assert "原书页码实证" not in bundle["reading_map_md"]
    assert set(bundle["ocr_sources"]) == {"1"}
    one,three = bundle["inline_citations"][:2]
    assert one["phrase"] == "Original Alpha" and one["tier"]=="ocr" and not one["verified"]
    assert three["tier"]=="book_text" and three["verified"]
    assert any(c["raw_ref"]=="GW 42" and c["evidence_tier"]=="ocr" for c in bundle["citations"])
    seen = []
    chat = MockLLMProvider.stream_chat

    async def capture_chat(self,system,messages,**kw):
        seen.append((system,messages))
        async for event in chat(self,system,messages,**kw):
            yield event

    monkeypatch.setattr(MockLLMProvider,"stream_chat",capture_chat)
    local.post(base+"/qa/stream",json=dict(question="解释「Original Alpha」",ocr_revision=first["revision"],
                                           include_ocr=True)).raise_for_status()
    assert "扫描材料规则" in seen[-1][0] and "DO NOT PASS" not in str(seen)
    thread = local.get(base+"/threads").json()[0]
    ref = thread["messages"][-1]["citations"][0]
    assert ref["tier"]=="ocr" and ref["phrase"]=="Original Alpha" and not ref["verified"]
    local.post(base+"/qa/stream",json=dict(thread_id=thread["thread_id"],page_num=3,question="native")).raise_for_status()
    assert "Original Alpha" not in str(seen[-1])
    guide = root/"prelude/reading_map.md"
    before = guide.read_bytes()
    local.post(base+"/ocr/1/versions",json=dict(expected=first["revision"],lines=["Different wording"])).raise_for_status()
    changed = local.get(base+"/prelude").json()
    assert changed["stale_ocr"] == [1] and not changed["inline_citations"][0]["phrase"]
    assert (root/"primary/pages.json").read_bytes() == raw and guide.read_bytes() == before


def test_reviewed_only_filters_both_prompts_and_recall(local,tmp_path,monkeypatch):
    _, base, root = fixture(local,tmp_path,monkeypatch)
    monkeypatch.setattr(page_ocr,"recognize",lambda path,n,*args:
                        [line("Terminology" if n==1 else "unreviewed secret",.99)])
    one = local.post(base+"/ocr/1",json=TESS).json()
    two = local.post(base+"/ocr/2",json=TESS).json()
    options = {"include_ocr":True, "reviewed_only":True}
    assert local.post(base+"/prelude/generate",json=options).status_code == 409
    assert local.post(base+"/qa/stream",json=dict(options, question="?", page_num=2,
                                                   ocr_revision=two["revision"])).status_code == 409
    local.post(base+"/ocr/1/versions",json=dict(expected=one["revision"],lines=["Terminology"])).raise_for_status()
    calls = []
    original = MockLLMProvider.complete_json
    chat = MockLLMProvider.stream_chat

    async def guide(self, system, user, schema):
        calls.append((system,user))
        return await original(self,system,user,schema)

    async def ask(self,system,messages,**kwargs):
        calls.append((system,messages))
        async for chunk in chat(self,system,messages,**kwargs):
            yield chunk

    monkeypatch.setattr(MockLLMProvider,"complete_json",guide)
    monkeypatch.setattr(MockLLMProvider,"stream_chat",ask)
    primary_map = root/"primary/structure_map.json"
    before = primary_map.read_bytes()
    local.post(base+"/prelude/generate",json=options).raise_for_status()
    local.get(base+"/prelude/stream").raise_for_status()
    assert primary_map.read_bytes() == before
    assert "人工校订" in calls[0][1] and "Short native" in calls[0][1]
    local.post(base+"/qa/stream",json=dict(options,question="Terminology?",page_num=3)).raise_for_status()
    assert "Terminology" in calls[1][0] and "p.1 【人工校订】" in calls[1][0]
    assert "unreviewed secret" not in str(calls)
    ctx = local.get(base+"/threads").json()[0]["messages"][-1]["context_manifest"]
    assert ctx["recalled_pages"] == [1] and ctx["ocr_sources"]["1"]["quality"] == "reviewed"


def test_quality_guard_on_confident_gibberish():
    from app.pipelines.page_ocr import PageOcr
    for sample in ("bad \ufffd glyph", "private \ue003 glyph"):
        page = PageOcr(version=1, source_sha256="test",page_num=1,created_at="test",
                       lines=[line(sample,.99)], **TESS)
        assert page.quality == "low"


@pytest.mark.asyncio
async def test_model_cannot_claim_manual_review():
    from app.llm.base import StreamChunk
    from app.pipelines.ocr_book import safe_labels
    from app.pipelines.ocr_reading import ocr_stream
    from app.schemas.bookpack import OcrSource
    sources = {1: OcrSource(**TESS, revision="example", quality="machine", confidence=.98)}
    text = "【人工校订】「old spelling」[[p:1]]"
    assert safe_labels(text, sources).startswith("【OCR 转写】")

    async def split():
        for char in text:
            yield StreamChunk(delta=char)

    assert "".join([c.delta async for c in ocr_stream(split())]) == safe_labels(text, sources)


def test_windows_transient_file_lock_and_protection(tmp_path,monkeypatch):
    from app.storage import pack_store
    dest = tmp_path / "识别 页.json"
    dest.write_text("old")
    original = pack_store.os.replace
    attempts = []
    def locked(src,target):
        assert dest.read_text() == "old"
        attempts.append(src)
        if len(attempts) <= 2:
            error = PermissionError()
            error.winerror = 32
            raise error
        original(src,target)
    monkeypatch.setattr(pack_store.os,"replace",locked)
    pack_store.atomic_write_text(dest,"new")
    assert len(attempts) == 3 and dest.read_text() == "new"
    def denied(src,target):
        error = PermissionError()
        error.winerror = 5
        raise error
    monkeypatch.setattr(pack_store.os,"replace",denied)
    with pytest.raises(PermissionError):
        pack_store.atomic_write_text(dest,"do not publish")
    assert dest.read_text() == "new" and list(tmp_path.iterdir()) == [dest]


def test_search_cache_invalidation(local,tmp_path,monkeypatch):
    from app.pipelines import ocr_search
    _,base,root=fixture(local,tmp_path,monkeypatch)
    monkeypatch.setattr(page_ocr,"recognize",lambda *_:[line("Knowledge claim")])
    raw = local.post(base+"/ocr/1",json=TESS).json()
    calls = []
    original = ocr_search.read_cached
    def count(*args):
        calls.append(args[-1])
        return original(*args)
    monkeypatch.setattr(ocr_search,"read_cached",count)
    def search(q):
        return local.get(base+"/search",params={"q":q}).json()
    assert not search("absent") and not calls
    assert search("claim")[0]["ocr"]["quality"] == "machine"
    path = root/"ocr/pages/1.json"
    replacement = path.with_suffix(".tmp")
    replacement.write_bytes(path.read_bytes().replace(b"claim",b"truth"))
    replacement.replace(path)
    assert not search("claim") and search("truth")
    path.unlink()
    assert not search("truth")
    assert raw["page_num"] == 1
