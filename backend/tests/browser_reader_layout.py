"""Isolated small-format monograph with nested bookmarks and overlapping chapter ranges."""
import hashlib
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time

import pymupdf

ROOT = Path(__file__).resolve().parents[2]


def make_book(pdf):
    parts = ["第一编　问题与经验", "第二编　知觉与时间", "第三编　证据与推论", "第四编　规则与反例"]
    topics = ["问题的起点", "经验的次序", "从记录到解释", "判断的条件", "理由与证据",
              "观察者的位置", "重复与规律", "确定性的限度", "反例的作用", "解释的边界"]
    toc = []
    for n, title in enumerate(parts):
        first = n*132 + 1
        toc.append([1, title, first])
        for j in range(40):
            toc.append([2, f"{j+1:02d}　{topics[j%10]}", first + j*132//40])
    paragraphs = [
        "　　一个人在河边看见一叶小舟顺流而下，便在纸上记下它先后经过的两座桥。如果另一位观察者先望向下游，又回头望向上游，他会把同一次航行写成相反的次序吗？",
        "　　让我们把两份记录放在一起。第一份记录的是目光移动的次序，第二份记录的却是船经过桥的次序。目光可以折回，已经发生的事情却不能靠回望来改变。",
        "　　这一区分还没有回答最困难的问题。即使两个人恰好写下同样的先后关系，判断的根据又在哪里？仅凭记录相同，还不能说明他们为什么会同意。",
        "　　如果把两座桥换成一座房屋的门窗，我们可以从左读到右，也可以从右读到左。此时判断的根据是否仍与先前一样？我们必须重新考察观察对象究竟发生了什么变化。",
        "　　回到河岸，先把能够直接观察的事实写下来。剩下的那一步，才是这里要讨论的推论。"
    ]
    font = pymupdf.Font("cjk").buffer
    with pymupdf.open() as doc:
        for n in range(1,529):
            # Three inserts near the end exercise A5, B5 and A4 in the same reader.
            w,h = {510:(420,595),515:(499,709),520:(595,842)}.get(n,(390,574))
            page = doc.new_page(width=w,height=h)
            page.insert_font(fontname="reader",fontbuffer=font)
            page.insert_text((38,31),parts[(n-1)//132],fontname="reader",fontsize=9,color=(.38,.34,.28))
            page.insert_text((330,31),str(n),fontname="reader",fontsize=9)
            page.draw_line((38,40),(352,40),color=(.68,.64,.55),width=.45)
            title = next(item[1] for item in reversed(toc) if item[2]<=n)
            page.insert_text((38,77),title,fontname="reader",fontsize=16)
            # Use the bundled CJK font and keep punctuation off the start of each line.
            y = 111
            for paragraph in paragraphs:
                while paragraph:
                    end = 28
                    if len(paragraph)>end and paragraph[end] in "，。？！：":
                        end -= 1
                    page.insert_text((38,y),paragraph[:end],fontname="reader",fontsize=11)
                    paragraph = paragraph[end:]
                    y += 19
                y += 6
        doc.set_toc(toc)
        doc.save(pdf,garbage=4,deflate=True)


def run(root):
    work = root/"work"
    work.mkdir()
    os.chdir(work)
    shots = Path(os.environ.get("READER_SHOTS",root/"shots")).resolve()
    shots.mkdir(parents=True,exist_ok=True)
    for key in list(os.environ):
        if key.upper().startswith("SCHOLIUM_") or key.upper().endswith(("_API_KEY","_TOKEN")):
            del os.environ[key]
    for key in ("DATA_DIR","LIBRARY_DATA_DIR","TERM_BANK_DIR","OBSIDIAN_VAULT_DIR","CLI_SANDBOX_DIR","FTS_DB_PATH"):
        os.environ["SCHOLIUM_"+key] = str(root/key)
    os.environ["SCHOLIUM_LLM_PROVIDER"] = "mock"
    sys.path.insert(0,str(ROOT/"backend"))
    import uvicorn
    from fastapi.staticfiles import StaticFiles
    from app.config import get_settings
    from app.ingest.book_import import import_pdf, local_digest
    from app.ingest.pdf_extractor import flatten_toc
    from app.main import create_app
    from app.schemas.prelude import ChapterBrief
    from app.storage.pack_store import PackStore

    pdf=work/"判断与经验.pdf"
    make_book(pdf)
    before = local_digest(pdf),pdf.stat().st_mtime_ns
    store=PackStore(get_settings())
    book,_=import_pdf(store,pdf,before[0],"monograph","判断与经验：从观察的次序到客观的时间关系",starter_guide="先回看「判断的根据」[[p:280]]。")
    nodes=flatten_toc(store.get_toc(book.book_id).nodes)
    assert len(nodes)==164
    briefs=[]
    for node in nodes:
        pg=280 if node.start_page<=280<=node.end_page else node.start_page
        briefs.append(ChapterBrief(node_id=node.node_id,title=node.title,start_page=node.start_page,end_page=node.end_page,
            core_thesis=f"先回到「判断的根据」[[p:{pg}]]。如果两个人记下相同的事情，就一定有同样的理由吗？\n\n"
            "观察者可以自由选择先看哪一座桥，但船的行程不能倒转。作者在这里把两种先后关系分开，让我们看清记录与解释之间还缺哪一步。\n\n"
            "读到门窗的例子，先别急着同意。试着给它换一个条件，再问自己，上一段的结论是否还能成立。",
            argument_steps=["比较两份记录各自在描述什么。","回看门窗的例子，指出可逆的究竟是什么。"],
            key_terms=["判断","经验"],key_pages=[pg]))
    store.save_chapter_briefs(book.book_id,briefs)
    frontend=ROOT/"frontend"
    subprocess.run(["node","node_modules/vite/bin/vite.js","build","--outDir",root/"dist"],cwd=frontend,check=True)
    app=create_app()
    app.mount("/",StaticFiles(directory=root/"dist",html=True))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        server=uvicorn.Server(uvicorn.Config(app,log_level="warning"))
        thread=threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
        thread.start()
        try:
            for _ in range(250):
                if server.started: break
                time.sleep(.025)
            assert server.started
            subprocess.run(["node",frontend/"tests/readerLayout.cjs",f"http://127.0.0.1:{sock.getsockname()[1]}/",shots],
                           check=True,timeout=180,cwd=frontend)
        finally:
            server.should_exit=True
            thread.join(timeout=12)
    assert before==(hashlib.sha256(pdf.read_bytes()).hexdigest(),pdf.stat().st_mtime_ns)


if __name__=="__main__":
    origin=Path.cwd()
    with tempfile.TemporaryDirectory(prefix="scholium-reader-") as folder:
        try:
            run(Path(folder).resolve())
        finally:
            os.chdir(origin)
