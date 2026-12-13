"""Local OCR probe on synthetic raster pages only. Reports mismatches without claiming accuracy."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unicodedata

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.pipelines import page_ocr


def normalize(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def samples():
    yield "italic", "Original passage and critical judgment", "tiit", None
    yield "han", "知性与经验 判断与推理", "china-s", None
    yield "mixed", "知性 Reason 与经验 1781", "china-s", None
    fonts = Path(os.getenv("WINDIR", "C:/Windows")) / "Fonts" if os.name == "nt" else Path("/System/Library/Fonts/Supplemental")
    times = fonts / ("times.ttf" if os.name == "nt" else "Times New Roman.ttf")
    script = fonts / ("gabriola.ttf" if os.name == "nt" else "Apple Chancery.ttf")
    for path, items in [
        (times, [("ligature", "ofﬁce ﬁle ﬂow"),("long-s","Senſe and reaſon"),("german","Über die Ästhetik der Vernunft"),
                 ("greek","λόγος ἀλήθεια ἐπιστήμη")]),
        (script,[("script","Knowledge and experience 1781")]),
    ]:
        if not path.is_file() or getattr(path.stat(),"st_flags",0) & 0x40000000:
            print("SKIP font",path.name)
            continue
        font = pymupdf.Font(fontfile=str(path))
        for name,text in items:
            if not all(font.has_glyph(ord(c)) for c in text):
                print("SKIP missing glyph",name)
                continue
            yield name,text,"sample",str(path)


def run(root):
    configured = os.getenv("SCHOLIUM_TESSERACT_BIN","")
    available = page_ocr.engines(configured)
    assert available, "No local OCR engine"
    print("Engines",available)
    for name,text,font,path in samples():
        pdf = root / (name+".pdf")
        with pymupdf.open() as src, pymupdf.open() as out:
            pg = src.new_page(width=680,height=240)
            pg.insert_text((36,105),text,fontsize=29,fontname=font,fontfile=path)
            bitmap = pg.get_pixmap(matrix=pymupdf.Matrix(2,2)).tobytes()
            scan = out.new_page(width=680,height=240)
            scan.insert_image(scan.rect,stream=bitmap)
            assert not scan.get_text().strip()
            out.save(pdf)
        for engine, langs in available.items():
            language = "auto" if engine == "vision" else {
                "mixed":"chi_sim+eng","han":"chi_sim","greek":"grc","german":"deu"
            }.get(name,"eng")
            fallback = language not in langs
            if fallback:
                if "eng" not in langs:
                    print("SKIP",name,engine,language)
                    continue
                language = "eng"
            try:
                lines = page_ocr.recognize(pdf,1,engine,language,configured)
            except page_ocr.OcrError as error:
                print(name, engine, "error", error)
                continue
            result = " ".join(row.text for row in lines)
            info = dict(name=name,engine=engine,lang=language,fallback=fallback,expected=text,
                        result=result,match=normalize(text)==normalize(result))
            if lines:
                record = page_ocr.PageOcr(version=1,page_num=1,source_sha256="synthetic",engine=engine,
                                          language=language,created_at="sample",lines=lines)
                info.update(quality=record.quality,score=record.confidence)
            print(json.dumps(info,ensure_ascii=False),flush=True)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="ocr-samples-") as tmp:
        run(Path(tmp))
