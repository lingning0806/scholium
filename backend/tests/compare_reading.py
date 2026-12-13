"""Run pinned public cases with one engine, or prepare blinded pairs offline."""
import argparse
import json
import secrets
from pathlib import Path

from real_reading import QUESTIONS, mill_paragraph, paragraph, read_key, run


def pairs(root):
    blinded, labels = [], {}
    for case in ("hume", "mill"):
        for mode in QUESTIONS:
            variants = [json.loads((root / f"{engine}-{case}" / f"{mode}.json").read_text())
                        for engine in ("qwen", "gemini")]
            for field in ("source_hash", "question", "mode", "system", "user_hash", "temp"):
                if variants[0][field] != variants[1][field]:
                    raise ValueError(f"Cannot compare different {field} for {case}/{mode}")
            if variants[0]["model"] == variants[1]["model"]:
                raise ValueError("Expected two distinct models")
            secrets.SystemRandom().shuffle(variants)
            name = f"{case}-{mode}"
            labels[name] = {tag: v["model"] for tag, v in zip("AB", variants)}
            blinded.append({"id": name, "question": variants[0]["question"],
                            "A": variants[0]["text"], "B": variants[1]["text"]})
    out = root / "comparison"
    out.mkdir()
    for filename, data in [("blind", blinded), ("labels", labels)]:
        (out / f"{filename}.json").write_text(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["qwen", "gemini", "blind"])
    parser.add_argument("directory", type=Path, help="Contains hume.html and mill.html")
    args = parser.parse_args()
    root = args.directory.resolve()
    if args.action == "blind":
        pairs(root)
    else:
        sources = {"hume": paragraph(root / "hume.html"), "mill": mill_paragraph(root / "mill.html")}
        key = None
        if args.action == "gemini":
            print("将向 Google Gemini API 发送休谟、密尔公开选段和三种阅读指令，共 6 次请求，可能计费。按 Ctrl+C 取消。")
            key = read_key()
        for case, text in sources.items():
            run(text, root / f"{args.action}-{case}", list(QUESTIONS), False, gemini_key=key)
