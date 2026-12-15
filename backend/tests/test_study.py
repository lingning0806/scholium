"""Offline contractual coverage for the single-page study workflow."""
import json
from pathlib import Path
from types import SimpleNamespace

from test_page_ocr import local, make_scan
from test_file_import import sample, send


def test_study(local, monkeypatch):
    from app.routers import translation
    text = "A reason is not necessarily a sufficient condition."
    book = send(local, sample(text)).raise_for_status().json()
    base = "http://127.0.0.1:8420/api/v1/books/" + book["book_id"]
    req = dict(text=text, page_num=1, provider="mock", model="mock-scholar", target="简体中文",
               terms=[{"original":"reason", "preferred":"理由"}])
    assert local.post(base+"/translate", json=req).json()["translation"] == ""
    assert local.post(base+"/translate", json={**req,"provider":"ollama"}).status_code == 409
    assert local.post(base+"/translate", json={**req,"text":"not on this page"}).status_code == 409
    assert local.post(base+"/translate", json=req, headers={"Origin":"https://other.invalid"}).status_code == 403
    captured = []
    async def complete(system, user, **kwargs):
        captured.append((system,json.loads(user)))
        return "一个理由未必是充分条件。", None
    monkeypatch.setattr(translation, "resolve_provider",
                        lambda *a,**kw:SimpleNamespace(provider_name="ollama", model="fixture",complete_text=complete))
    from app.config import get_settings
    monkeypatch.setattr(get_settings(),"llm_provider_override",None)
    result = local.post(base+"/translate", json={**req,"provider":"ollama","model":"fixture"}).raise_for_status().json()
    assert result["translation"] == "一个理由未必是充分条件。"
    system, supplied = captured[0]
    assert "必要与充分" in system and supplied == {"passage":text,"terms":req["terms"],"source":"PDF 文字层"}
    assert len(captured) == 1
    study = dict(kind="假说",locator="卷一 §7",page_label="A51",translation=result["translation"],
                 target=req["target"],translated_by="离线测试")
    item = local.post(base+"/highlights",json=dict(text=text,note="甲",page_num=1,study=study)).raise_for_status().json()
    url = base + "/highlights/" + item["highlight_id"]
    assert local.patch(url,json={"previous":"甲","note":"乙"}).status_code == 200
    assert local.patch(url,json={"previous":"甲","note":"丙"}).status_code == 409
    current, = local.get(base+"/highlights").json()
    assert current == {**item,"note":"乙"}

    # Update color, kind, locator together, then change color only without touching note.
    patched = local.patch(
        url,
        json={"previous": "乙", "note": "丙", "color": "vermilion", "kind": "疑问", "locator": "B75"},
    ).raise_for_status().json()
    assert patched["note"] == "丙"
    assert patched["color"] == "vermilion"
    assert patched["study"]["kind"] == "疑问"
    assert patched["study"]["locator"] == "B75"

    color_only = local.patch(
        url,
        json={"previous": "丙", "note": "丙", "color": "slate"},
    ).raise_for_status().json()
    assert color_only["color"] == "slate"
    assert color_only["note"] == "丙"

    # Passage highlight can clear its note back to a plain highlight/excerpt.
    cleared = local.patch(
        url,
        json={"previous": "丙", "note": "", "kind": "摘录"},
    ).raise_for_status().json()
    assert cleared["note"] == ""
    assert cleared["study"]["kind"] == "摘录"

    # Page-only note (empty text) still rejects empty note edits.
    page_note = local.post(
        base + "/highlights",
        json={"text": "", "note": "页批注", "page_num": 1, "rects": []},
    ).raise_for_status().json()
    assert local.patch(
        base + "/highlights/" + page_note["highlight_id"],
        json={"previous": "页批注", "note": "   "},
    ).status_code == 422


def test_ocr_translation_must_match(local,tmp_path,monkeypatch):
    from app.pipelines import page_ocr
    book=send(local,Path(make_scan(tmp_path/"scan.pdf")).read_bytes()).json()
    monkeypatch.setattr(page_ocr,"recognize", lambda *a,**kw: [
        page_ocr.OcrLine(text="Knowledge and experience",bbox=(.1,.1,.8,.2),confidence=.45)])
    monkeypatch.setattr(page_ocr,"engines", lambda *_: {"tesseract":["eng"]})
    url="http://127.0.0.1:8420/api/v1/books/"+book["book_id"]
    req=dict(page_num=1,text="Knowledge",target="简体中文",provider="mock",model="fixture")
    assert local.post(url+"/translate",json=req).status_code == 409
    row=local.post(url+"/ocr/1",json={"engine":"tesseract","language":"eng"}).raise_for_status().json()
    assert row["quality"]=="low"
    rejected=local.post(url+"/translate",json={**req,"ocr_revision":row["revision"]})
    assert rejected.status_code==409 and "置信度" in rejected.json()["detail"]
    assert local.post(url+"/translate",json={**req,"ocr_revision":"old"}).status_code==409
