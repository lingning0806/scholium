"""An original two-page reading exercise. No model, network or external assets."""
from pathlib import Path
import pymupdf

TITLE = "两只钟 · 星注试读"
GUIDE = """## 哪只钟更值得信赖？

老师傅问哪只钟更准。先别忙着回答。按今天中午那一次读数，停走的钟分秒不差，天天有人校时的钟却慢了十五秒。要是你在场，会把哪只钟交给赶火车的人？

疑点藏在「恰好是正午」[[p:1]] 这几个字里。我们已经知道正确时间，才看得出这一次谁答对了。赶车的人偏偏还不知道几点。这时，他拿什么挑钟？

第二页把条件稍稍改了改。试着点击「不知道来客何时会进门」[[p:2]]，回到原页看一看。为什么只改了提问的时刻，你就可能改变判断？

*这是随样书附带的导读。点击页码核对原句，在第二页选中“知道”，即可查看词典简释。试读无需连接模型。*"""

PAGES = [
    ("正午的钟表铺", [
        "钟表铺里摆着两只钟。一只每天走慢一分钟，",
        "另一只已经停了，指针停在十二点。",
        "",
        "每天早晨六点，学徒都照着报时台校准慢钟。",
        "这天，老师傅带着一位客人走进店里。",
        "",
        "那时恰好是正午。停钟指着十二点，",
        "慢钟却还差十五秒。",
        "",
        "老师傅问，哪只钟更准？",
    ]),
    ("明天的来客", [
        "第二天，老师傅要学徒给一位赶车的客人挑钟。",
        "这次，学徒不知道来客何时会进门。",
        "",
        "他拿起那只慢钟。",
        "",
        "师傅笑道，昨天你明明说另一只钟更准。",
        "学徒想了想说，昨天我知道几点，",
        "今天来客却要靠它才知道几点。",
        "",
        "如果学徒今天忘了校时，你还会选同一只吗？",
    ]),
]


def write_sample(path: Path) -> None:
    with pymupdf.open() as pdf:
        for number, (heading, lines) in enumerate(PAGES, 1):
            page = pdf.new_page(width=480, height=620)
            page.insert_font(fontname="sample", fontbuffer=pymupdf.Font("cjk").buffer)
            page.insert_text((42, 50), f"星注   /   阅读练习                                  0{number}",
                             fontname="sample", fontsize=11, color=(.53, .36, .13))
            page.draw_line((42, 65), (438, 65), color=(.53, .36, .13), width=.6)
            page.insert_text((42, 126), heading, fontname="sample", fontsize=24)
            for index, line in enumerate(lines):
                if line:
                    page.insert_text((42, 184 + 29 * index), line, fontname="sample", fontsize=15)
        pdf.set_toc([[1, heading, n] for n, (heading, _) in enumerate(PAGES, 1)])
        pdf.save(path, no_new_id=True, garbage=4, deflate=True)
