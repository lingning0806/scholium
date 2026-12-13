"""Opt-in reading evaluation. Defaults to local Qwen. This is never run by pytest or on startup."""
from __future__ import annotations

import argparse
from contextlib import ExitStack, chdir
import getpass
import hashlib
import html
import json
import os
import re
import sys
import tempfile
import time
import warnings
from pathlib import Path
from unittest.mock import patch

import httpx
import pymupdf
from fastapi.testclient import TestClient

SOURCE = "https://davidhume.org/texts/e/4"
EXPECTED = "6f090f30b2715e9160af9c4b6a12b117dc6ba3f8b5eaf251bd97bd840081aa05"
TITLE = ("David Hume, An Enquiry concerning Human Understanding, IV.II, E 4.16 "
         "(SBN 32-34), Hume Texts Online, single-page extract")
MODEL = "qwen3:8b"
QUESTIONS = {
    "guide": "第一次读这一段。休谟为什么要谈面包？请带我读进去。",
    "close": "请细读 may justly be inferred 和 always is inferred。这两处有什么差别？",
    "research": "我的解释是，休谟在此已经证明，从过去推向未来的推断全都不合理。这个解释成立吗？",
}


MILL_SOURCE = "https://www.gutenberg.org/files/34901/34901-h/34901-h.htm"
MILL_HASH = "3edeaa6f0cba29b9727ab5d39de5b8a854745e66267d2bd81837364885153222"
MILL_QUESTIONS = {
    "guide": "第一次读这段。密尔为什么要先假定通行意见为真？请带我读进去。",
    "close": "细读 Waiving, however, this possibility。this possibility 指什么？后面的假定让出了哪一步？",
    "research": "我的解释是，密尔要求自由讨论的唯一理由是防止真意见被轻率抛弃。这个解释成立吗？",
}


def mill_paragraph(path):
    raw = path.read_text(encoding="utf-8")
    body = " ".join(html.unescape(re.sub("<[^>]+>", "", raw)).split())
    start = body.index("Let us now pass to the second")
    end = body.find("If the intellect and judgment", start)
    text = " ".join(re.sub(r"\[Pg \d+\]", " ", body[start:end if end >= 0 else None]).split())
    if digest(text) != MILL_HASH:
        raise ValueError("Check the Mill edition before proceeding.")
    return text


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def paragraph(path):
    # Accept the saved public HTML or the exact normalized paragraph.
    text = path.read_text(encoding="utf-8")
    if 'id="16">' in text:
        segment = text.split('id="16">', 1)[1].split('id="17">', 1)[0]
        body = segment.split("<p>", 1)[1].split("</p>", 1)[0]
        body = re.sub(r"<sup>.*?</sup>", "", body, flags=re.S)
        text = html.unescape(re.sub(r"<[^>]+>", "", body).replace("|", ""))
    text = " ".join(text.split())
    if digest(text) != EXPECTED:
        raise ValueError("Not the evaluated E 4.16 text. Check source edition before proceeding.")
    return text


def run(text, output, modes, no_think, *, gemini_key=None):
    if digest(text) == MILL_HASH:
        title = "John Stuart Mill, On Liberty, Chapter II, Project Gutenberg 34901, single-page extract"
        questions, selection = MILL_QUESTIONS, "Waiving, however, this possibility"
    elif digest(text) == EXPECTED:
        title, questions, selection = TITLE, QUESTIONS, "The consequence"
    else:
        raise ValueError("Evaluation only accepts pinned public extracts")
    if gemini_key is not None:
        if not gemini_key.strip() or no_think:
            raise ValueError("Gemini requires an API key and does not use /no_think")
        provider, model = "gemini", "gemini-4-hydrogen"
        endpoint = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    else:
        provider, model = "ollama", MODEL
        endpoint = "http://127.0.0.1:11434/v1/chat/completions"
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    with ExitStack() as scope:
        scope.enter_context(patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]))
        scope.enter_context(patch.dict(os.environ))
        tmp = scope.enter_context(tempfile.TemporaryDirectory(prefix="scholium-eval-"))
        root = Path(tmp)
        work = root / "study"
        work.mkdir()
        scope.enter_context(chdir(work))
        for key in list(os.environ):
            if key.startswith("SCHOLIUM_") or key.upper().endswith(("_PROXY", "_API_KEY")):
                del os.environ[key]
        for key in ("DATA_DIR", "CLI_SANDBOX_DIR", "LIBRARY_DATA_DIR", "TERM_BANK_DIR",
                    "OBSIDIAN_VAULT_DIR", "FTS_DB_PATH"):
            os.environ["SCHOLIUM_" + key] = str(root / key)
        os.environ["SCHOLIUM_LLM_PROVIDER"] = provider
        from app.main import create_app
        from app.config import get_settings
        from app.storage.pack_store import PackStore

        from pydantic import SecretStr
        get_settings.cache_clear()
        scope.callback(get_settings.cache_clear)
        if gemini_key:
            get_settings().gemini_api_key = SecretStr(gemini_key)
        pdf = work / "public.pdf"
        with pymupdf.open() as doc:
            page = doc.new_page(width=630, height=1050)
            # WinAnsi substitution would silently turn Mill's em dashes into question marks.
            font = "tiro"
            if digest(text) == MILL_HASH:
                font = "Embedded"
                page.insert_font(fontname=font, fontbuffer=pymupdf.Font("tiro").buffer)
            unused = page.insert_textbox(pymupdf.Rect(48, 106, 582, 980), text,
                                         fontsize=11, fontname=font)
            assert unused > 0
            doc.save(pdf)
        captures = []
        send = httpx.AsyncClient.send

        async def audit(self, request, **kwargs):
            if str(request.url) != endpoint or self.follow_redirects:
                raise ValueError("Unexpected evaluation destination")
            payload = json.loads(request.content)
            if payload["model"] != model or len(payload["messages"]) != 2:
                raise ValueError("Unexpected request")
            system, user = [m["content"] for m in payload["messages"]]
            forbidden = ["/Users/", "/private/", str(root), "AGENTS.md"]
            if gemini_key:
                forbidden.append(gemini_key)
            if text not in " ".join(user.split()) or any(x in system + user for x in forbidden):
                raise ValueError("Source truncated or private context detected")
            captures.append({"system": system, "user_hash": digest(user), "source_hash": digest(text),
                             "temp": payload["temperature"]})
            return await send(self, request, **kwargs)

        with patch.object(httpx.AsyncClient, "send", audit), TestClient(create_app()) as client:
            imported = client.post("/api/v1/books/import", json={"abs_path": str(pdf), "title_override": title})
            imported.raise_for_status()
            bid = imported.json()["book_id"]
            pages = PackStore(get_settings()).get_pages(bid)
            assert " ".join(pages.pages[0].text.split()) == text
            for mode in modes:
                q = questions[mode] + " 请仅依据本段，用中文作答，约350字，必要时保留英文短语。"
                if no_think:
                    q += "\n/no_think"
                req = {"question": q, "reading_mode": mode, "mode": "fast",
                       "provider": provider, "model": model,
                       "selection": {"selected_text": selection, "page_num": 1}, "page_num": 1}
                start = time.monotonic()
                response = client.post(f"/api/v1/books/{bid}/qa/stream", json=req)
                response.raise_for_status()
                if "event: done" not in response.text:
                    raise RuntimeError(response.text[-400:])
                msg = json.loads(response.text.split("event: done\ndata: ")[1])["message"]
                assert msg["provider"] == provider and msg["context_manifest"]["reading_mode"] == mode
                assert not msg["context_manifest"]["history_turns"]
                result = {**captures[-1], "question": q, "text": msg["content"], "model": msg["model"],
                          "mode": mode, "seconds": round(time.monotonic() - start, 2),
                          "refs": [[c["verified"], c["phrase"] is not None] for c in msg["citations"]]}
                (output / f"{mode}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                                     encoding="utf-8")
                print(mode, result["seconds"], result["refs"], flush=True)


def read_key():
    if not sys.stdin.isatty():
        raise SystemExit("Use a local interactive terminal for the key")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass("Google Gemini API key (this run only): ").strip()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help=f"HTML saved from {SOURCE}")
    parser.add_argument("output", type=Path, help="New directory for the answers")
    parser.add_argument("--mode", choices=QUESTIONS, action="append")
    parser.add_argument("--no-think", action="store_true")
    parser.add_argument("--mill", action="store_true", help=f"Use Mill instead, from {MILL_SOURCE}")
    parser.add_argument("--gemini", action="store_true", help="Send the pinned public extract to Google (may incur costs)")
    args = parser.parse_args()
    text = (mill_paragraph if args.mill else paragraph)(args.source)
    key = read_key() if args.gemini else None
    run(text, args.output.resolve(), args.mode or list(QUESTIONS), args.no_think, gemini_key=key)
