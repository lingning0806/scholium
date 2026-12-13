"""Exercise the evaluation runner without public sources, credentials or network."""
import json
from pathlib import Path

import httpx
import pytest

import compare_reading
import real_reading


def test_blind_comparison_offline(tmp_path, monkeypatch):
    source = {
        "hume": "The consequence follows. The first sentence ends here. " * 6,
        "mill": "Waiving, however, this possibility—assuming the opinion remains. " * 6,
    }
    source = {k: v.strip() for k, v in source.items()}
    monkeypatch.setattr(real_reading, "EXPECTED", real_reading.digest(source["hume"]))
    monkeypatch.setattr(real_reading, "MILL_HASH", real_reading.digest(source["mill"]))
    secret = "temporary-secret-for-test"
    seen = []

    async def fake_send(self, request, **kwargs):
        assert not self.follow_redirects
        if request.url.host == "generativelanguage.googleapis.com":
            assert request.headers["authorization"] == "Bearer " + secret
            text = "first answer"
        else:
            assert request.url.host == "127.0.0.1"
            assert secret not in request.headers["authorization"]
            text = "second answer"
        seen.append(text)
        event = json.dumps({"choices": [{"delta": {"content": text}}]})
        return httpx.Response(200, text=f"data: {event}\n\ndata: [DONE]\n\n")

    monkeypatch.setattr(httpx.AsyncClient, "send", fake_send)
    cwd = Path.cwd()
    with pytest.raises(ValueError, match="pinned"):
        real_reading.run("unverified input", tmp_path / "refused", ["guide"], False, gemini_key=secret)
    for engine, key in [("qwen", None), ("gemini", secret)]:
        for case, text in source.items():
            real_reading.run(text, tmp_path / f"{engine}-{case}", list(real_reading.QUESTIONS),
                             False, gemini_key=key)
            assert Path.cwd() == cwd
    assert len(seen) == 12
    assert all(secret not in p.read_text() for p in tmp_path.rglob("*.json"))
    target = tmp_path / "gemini-mill/guide.json"
    original = target.read_text()
    target.write_text(json.dumps({**json.loads(original), "user_hash": "mismatch"}))
    with pytest.raises(ValueError, match="user_hash"):
        compare_reading.pairs(tmp_path)
    target.write_text(original)
    compare_reading.pairs(tmp_path)
    pairs = json.loads((tmp_path / "comparison/blind.json").read_text())
    labels = json.loads((tmp_path / "comparison/labels.json").read_text())
    assert len(pairs) == len(labels) == 6
    for pair in pairs:
        assert set(pair) == {"id", "question", "A", "B"}
        assert pair["A"] != pair["B"]
        for tag in "AB":
            assert ("first answer" in pair[tag]) == labels[pair["id"]][tag].startswith("gemini")
