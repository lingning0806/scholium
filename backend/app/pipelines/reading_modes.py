"""Provider-independent reading intent and prompt fragments. No workspace files are read."""
import re

from app.schemas.qa import ReadingChoice, ReadingMode

NAMES: dict[ReadingMode, str] = {"guide": "导读", "close": "精读", "research": "研究讨论"}
EXPLICIT = re.compile(
    r"^\s*(?:【(?:(?:阅读)?模式[：:])?\s*(导读|精读|研究讨论)】|"
    r"(?:请|这次请|本轮请)?(?:切换[到为]|改为|改用|采用|使用|按|用|进入|做一次)?"
    r"(导读|精读|研究讨论)(?:模式(?!是什么|一词|指什么)|方式|视角|(?=$|[：:，,。\s]|这[一段句章节]|来|回答|分析)))"
)
_RESEARCH = re.compile(
    r"(?:检验|验证|反驳|挑战|评估|评判|比较|对比|辨析|推翻|支持|反证|证伪).{0,28}"
    r"(?:假[说设]|猜想|主张|学派|解释|诠释|读法|解读|观点|立场|论点|判断|我的理解)|"
    r"(?:解释|诠释|解读|读法|观点|立场|主张|假[说设]|猜想|论点|理解|学派|我认为|我的看法).{0,32}"
    r"(?:成立|站得住|合理吗|错在哪|行得通|说得通|反例|反驳|证伪|更强|更有说服力|如何评价|争论|分歧|之争|争议|能否支持)|"
    r"(?:哪种|哪一种|谁的).{0,12}(?:读法|解释|诠释|主张).{0,12}(?:更|对|可信|可靠)|"
    r"(?:哪一派|两派|不同学派|各派|两种解读).{0,20}(?:如何|怎样|为什么|之争|争论|分歧)|"
    r"(?:最强|寻找|给出|提出|构造).{0,5}反例|(?:我这样理解|这么读|如此理解).{0,10}(?:可以吗|对吗|行吗)|"
    r"\b(?:test|challenge|evaluate|compare) (?:my |the |these )?(?:hypothes[ie]s|readings?|interpretations?)\b", re.I
)
_LOCAL = re.compile(
    r"(?:指代|指向|指的是|指什么|指谁|回指|先行词|怎么译|如何翻译|译成|原词|原文是|句法|异文|限定词|"
    r"省略了什么|隐含前提|推论缺口|如何推出|怎么推出|能否推出|何以推出|逻辑跳跃|逐句|逐字)"
)
_GUIDE = re.compile(
    r"(?:第一次读|初读).{0,12}(?:这段|这一段|本段|这篇|这个章节)|请带我读进去|"
    r"(?:本[书节章篇]|这[本篇章节]|这一[章节篇]|全[书章节文篇]|整[个章篇体]|第.{1,6}[章节]|论文|全文).{0,36}"
    r"(?:脉络|主线|路线|路径|在讲什么|主要讲|怎么读|如何读|从哪|读起|切入|入手|结构|布局|思路|论证线索|怎么展开|"
    r"推进|转折|串联|问题意识|解决什么|为何突然|为什么突然|为什么要在|为何在此|何以引入|为何引入|为什么引入|为何插入)|"
    r"(?:带我|帮我|梳理|概括|概览|纵览|串起|导读|快筛|勾勒|通读|概述|初读|初看|读懂).{0,18}"
    r"(?:一章|本章|全章|本书|全书|这章|这本|这篇|论文|全文|脉络|思路|阅读路线|论证结构|研究传统)|"
    r"(?:为何|为什么).{0,12}(?:突然|岔开|引入|插入|转而|在这里引|谈到)|"
    r"(?:如何|怎样|怎么|从哪里).{0,8}(?:进入|读|把握|理解).{0,6}(?:这本书|全书|这一章|这篇论文)|"
    r"(?:如何|怎样|怎么).{0,5}(?:推进|展开|串联).{0,8}(?:论证|全章|本章)|"
    r"(?:阅读|论证|思想).{0,4}(?:路径|入口|脉络|主线)|\b(?:overview of|guide me through)\b", re.I
)


def choose_mode(question: str, choice: ReadingChoice = "auto", previous: ReadingMode | None = None):
    explicit = EXPLICIT.match(question)
    if explicit:
        name = explicit.group(1) or explicit.group(2)
        return next(key for key, value in NAMES.items() if value == name), "question"
    if choice != "auto":
        return choice, "manual"
    # Do not treat the words of the quoted author as instructions.
    intent = re.sub(r'「[^」]*」|“[^”]*”|"[^"]*"|《[^》]*》', "…", question)
    if _RESEARCH.search(intent):
        return "research", "auto"
    if _LOCAL.search(intent):
        return "close", "auto"
    if _GUIDE.search(intent):
        return "guide", "auto"
    if previous and re.fullmatch(
        r"\s*请?(?:再说说|继续展开|继续|展开|接着说|接着讲|然后呢|还有呢|再展开)"
        r"(?:一点|一下|说说|讲讲)?[吧呢吗？。！!?\s]*", intent
    ):
        return previous, "followup"
    return "close", "auto"


COMMON = (
    "只回答本轮问题，尊重篇幅和材料范围。用自然段推进，去掉标题、清单、寒暄和总结套话。"
    "句中用【原文】指作者明说，用【解释】注明谁在重构，用【推断】标出补入的前提或假说。"
    "这些是行内标记，不是三栏模板。证据不足时写“待核实”并说缺什么。"
    "只依据选段时，不将篇外学说、后文答案或设想的动机写成作者在这里的结论。"
)

GUIDE_COMMON = (
    "只依据提供的文本与材料，尊重篇幅和材料范围。去掉寒暄和总结套话，保持自然可读的 Markdown 排版与分段换行。"
    "句中用【原文】指作者明说，用【解释】注明谁在重构，用【推断】标出补入的前提或假说。"
    "这些是行内标记，不是三栏模板。证据不足时写“待核实”并说缺什么。"
    "只依据选段时，不将篇外学说、后文答案或设想的动机写成作者在这里的结论。"
)


def source_rules(*, terms: bool, library: bool, personal_notes: bool = False) -> str:
    rules = [
        "来源标记紧随相关判断，勿另起一段列标签，不必凑齐。"
        "原文依据用[原书页码实证]，你的阐释用[外部背景/模型解释]。"
    ]
    if terms:
        rules.append("仅实际引用给出的术语条目时用[术语库命中]。")
    if library:
        rules.append("仅实际引用给出的本地工具书或批判版摘录时用[本地库原典实查]。")
    if personal_notes:
        rules.append(
            "读者本人的批注/夹批属于个人阅读记录，不是作者原文证据；"
            "引用或回应读者的想法、疑问或假说时必须标注[个人笔记]，严禁将[个人笔记]当作[原书页码实证]。"
        )
    if not (library or terms):
        rules.append("本轮无术语或馆藏命中，严禁宣称查过。")
    rules.append(
        "回读时至少选一处可核实的原文短语，逐字复制连续的几个词，保留大小写及标点，"
        "格式为「原文短语」[[p:N]]。N 只填材料 [PAGE N] 的物理页码。"
        "翻译和转述不用引号，只标页码。不要编造引句或页码。"
    )
    return "".join(rules)


GUIDE = (
    "把思想困境写成一段读者能亲历的思考。先让一个自然的误读有说服力，"
    "读到原文的转折才发现它在哪一步走不通。此时再说明概念、例子或看似岔题的引文为何出场。"
    "写得像当面带读，句子前后相接，不编造场景、动机或思想史。"
    "作者若提出有条件的挑战，保留其前提、对象和限度。收在一个紧贴原句的回读问题上。"
)
INSTRUCTIONS = {
    "guide": GUIDE,
    "close": (
        "直接回答疑点。把关键原词放回完整句子，检查主句、让步、条件、否定、指代如何改变推论。"
        "比较有文本根据的读法，再用原句裁定。还原前提、结论和缺口。只见译文时注明据译文，不反推原词。"
    ),
    "research": (
        "先把争点写成可反驳的命题。给出同一比较层次的竞争解释，各引文本依据，分别交代解释收益和代价。"
        "用最强反例检验自己的首选读法。给出暂定判断、成立范围与可改变判断的核查路径。"
        "若有字句争议先核句，不虚构对手、学派或对称争论。"
    ),
}


def turn_focus(mode: ReadingMode) -> str:
    # Keep the immediate task next to the focal excerpt, after any long context.
    focus = {
        "guide": (
            "请用平常、克制的现代汉语写三小段连贯的话。先用第二人称，从原文例子里最有把握的判断起笔。"
            "让读者先答，替他把最好的理由说够。暂时不点出作者和结论。"
            "再让读者遭遇原文中那一点变化，给他一次用原理由回答的机会，"
            "直到这个回答刚好说不下去，才引出作者的问题。"
            "全篇只用原文这个例子，不虚构细节，不描写读者心理。"
            "最后回读原文中的转折：作者允许了什么，仍要求什么人给出什么理由？"
            "只写该段能支持的部分。"
        ),
        "close": (
            "先用一句话回应疑点。问指代时，沿前句寻找先行项，核对后句是新增假设还是重述。"
            "逐字核准让步的宾语，分清承认一项判断和接受对它的某种解释。"
            "辨认限定的作用范围。若比较删词读法，先检查剩余的动词和语气，允许只改变语气或句子不再成立。删词本身不能推出必然性。别把频率当作必然性。"
            "只引支配词等局部证据，不抄整句，不写词条。"
        ),
        "research": (
            "先替读者的主张找最强原文依据，并点出要使它成立还需补哪条前提。"
            "再给同层次的另一读法。不要偷换争点：一事是否发生、是否必然、是否正当是不同问题。"
            "读者的措辞不等于作者的原话。每种读法各引一个短语，分别说明最难解释的反证和代价。"
            "判明本段究竟能支持到哪一步，明确什么具体证据会迫使你改判。"
        ),
    }[mode]
    return (
        f"本轮写作约束（{NAMES[mode]}）：{focus}\n"
        "除非读者指定其他格式，写成相互承接的短段。用行内标记分清原文、解释、推断。"
        "回读请嵌入一两处原文短引「连续几个原词」[[p:N]]，N 用实际页码，保留大小写、不拼接。"
        "材料没有给的答案就留作待核实。"
    )


def mode_label(mode: ReadingMode, previous: ReadingMode | None) -> str:
    if previous and previous != mode:
        return f"【模式切换：{NAMES[previous]} → {NAMES[mode]}】"
    return f"【模式：{NAMES[mode]}】"


def qa_instruction(mode: ReadingMode, previous: ReadingMode | None) -> str:
    return (
        f"本轮阅读模式：{NAMES[mode]}。界面已标注{mode_label(mode, previous)}，回答中不重复模式标签。"
        "仅按本轮模式作答，切换时沿用选段、术语和未决问题，旧回答不构成原文证据。"
        "以当前选段、页码和相邻正文为锚，区分读者提问与被引材料。"
        + COMMON + "把可继续追问的线索和先读何处融入收尾，不另附栏目。" + INSTRUCTIONS[mode]
    )


def guide_instruction(stage: str) -> str:
    target = {
        "article": (
            "论文的 reading_map_md 要带读者经历核心论题的形成；"
            "reading_map_md 与 context_memo_md 用清晰的二级标题（##）划分阶段或维度，"
            "每个自然段控制在约 120-240 字并用空行分段，必要时用短列表或引用块突出关键转折。"
            "逐节微导读说明转折的必要性，末步给出具体回读问题。"
        ),
        "chapter": (
            "把章内核心难题和关键转折精炼写入 core_thesis（120-260 字，1-2 个短自然段并用空行分段，"
            "避免把全章细节都塞进 core_thesis）；逐步推进写入 argument_steps 数组，末步给出回读问题。"
        ),
        "reduce": (
            "reading_map_md 应沿同一难题贯穿章节，交代后章怎样回应前章的遗留问题；"
            "reading_map_md 与 context_memo_md 用清晰的二级标题（##）划分阶段或维度，"
            "每个自然段控制在约 120-240 字并用空行分段，必要时用短列表或引用块突出跨章呼应与关键转折。"
            "微导读是二次概括，未见原句不要当成直接引语。"
        ),
    }[stage]
    return (
        "\n本轮阅读模式：导读。" + GUIDE_COMMON + GUIDE + target
        + "仅在既定 JSON 字段内写作，不加外层模式标签或新字段。"
        "直接引语请用「原文短语」[[p:N]]，意译只标页码。不足以确认的语境线索明确标为待核实。"
    )


# Remove local filesystem identifiers from the textual provider payload. CLI
# working directories and access grants remain separate process arguments.
_PATH_PREFIX = (
    r"(?:file://)?(?:/(?:Users|home|root|private|tmp|Volumes|var|mnt|opt|Applications|Library|etc)/"
    r"|[A-Za-z]:[\\/]|~/)"
)
# Match the URL first, including /Users/ in web paths. A drive must start a
# token, not the last letter of a URI scheme. Leave JSON delimiters intact.
_LOCAL_PATH = re.compile(
    r"""(?P<url>https?://[^\s"'<>`，。；]+)"""
    rf"""|(?P<delimiter>["'`]){_PATH_PREFIX}[^\r\n"'\[\]`]+(?P=delimiter)"""
    rf"""|(?<![A-Za-z0-9_./]){_PATH_PREFIX}[^\s"'`\[\]{{}}()<>，。；！？：、,;「」『』《》（）]+""",
    re.IGNORECASE,
)


def prompt_text(text: str) -> str:
    def redact(match: re.Match[str]) -> str:
        if match["url"]:
            return match[0]
        delimiter = match["delimiter"] or ""
        return f"{delimiter}〔本地路径已省略〕{delimiter}"

    return _LOCAL_PATH.sub(redact, text)
