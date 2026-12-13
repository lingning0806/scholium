# 查词与整句翻译的离线对照 · 2026-12-13

## 范围

取哲启明思公开仓库的 [offlineTranslator.ts](https://github.com/dadafeiGeorge/zheqimingsi/blob/main/web/src/services/offlineTranslator.ts) 和 [translateService.ts](https://github.com/dadafeiGeorge/zheqimingsi/blob/main/web/src/services/translateService.ts)。本次两份文件的 Git blob 分别为 6db0cbfcfcecda76a14788a389338f3620664168 和 85d6c187a02c9966f5debc3fbc3989d29679aff0。

在临时目录用 Node 24 擦除离线模块的 TypeScript 类型，在受限环境中把平台读表函数接到对应的公开 383 条索引。关闭离线本地服务，按自动检测语言、目标 zh-CN，逐条调用 offlineTranslate。未安装对方客户端。对方源码和词表均未并入星注。

另一组直接在本机 Ollama 调用 qwen3:8b，每条独立请求，think=false，temperature=0.2，seed=42，num_predict=160。基础系统提示为「你负责哲学学术翻译。译成简体中文，只给出译文。」第二次追加「在康德语境中 Verstand 译为知性，Vernunft 译为理性，Anschauung 译为直观，Begriff 译为概念。注意保留否定的范围、让步和必要与充分的方向。根据句中搭配决定多义词的含义。」用户消息仅含下表单项。两轮均未发送私人文本。

## 四个词与六个自拟短句

| 输入 | 对方内置离线引擎的表现 | 本机基础译文 | 本机加提示译文 |
|---|---|---|---|
| Anschauung | 直观 | 直观 | 直观 |
| Verstand | 知性 | 理解 | 知性 |
| Aufhebung | 扬弃 | 扬弃 | 扬弃 |
| transzendental | 先验的 | 先验的 | 先验的 |
| Die Anschauung ist kein Begriff. | 译成「直观是无概念」，改变了否定的对象 | 直观不是一个概念。 | 直观不是概念。 |
| Not every judgment is a judgment of experience. | 逐词拼接，否定范围难读 | 并非每一个判断都是经验判断。 | 并非每个判断都是经验判断。 |
| A necessary condition need not be a sufficient condition. | 留下多个英文残词，无法判断蕴含方向 | 必要条件不一定是充分条件。 | 一个必要条件不一定是充分条件。 |
| Although the clock is right at noon, it is not reliable. | 把 right 理解成权利，且有残词 | 虽然钟表正好是中午十二点，但它不可靠。 | 虽然钟在中午准确，但它不可靠。 |
| Le doute ne prouve pas que tout soit faux. | 拆散法语否定结构，留下法语残词 | 怀疑并不能证明一切都是假的。 | 怀疑并不能证明一切都是假的。 |
| Verstand und Vernunft sind nicht dasselbe. | 两个词译对，句末未译完 | 理解与理性不是同一件事。 | 知性与理性不是同一个。 |

## 判断与产品取舍

- 查词时，四个单项都命中预设的常用译法。整句时，六条中四条残留外文，另外两条也有语义或可读性问题。代码先匹配短语和词表，再做词形回退和拼接。这适合给出候选词义。对方也允许优先使用自建本地翻译服务。
- 对方的 AI 路径把翻译指令与当前文本交给用户选择的模型。本次检查的翻译函数没有单独传入前段或本书术语表。缓存键包含引擎、语种和原文，未见模型标识或术语版本。若星注实现此能力，缓存还要区分模型、提示版本、语境和术语修订。
- Qwen 基础提示保留了几个逻辑关系，但把钟走得准误作时间恰好是十二点。组合提示改善了这个例子和康德术语，末句仍宜译成「知性与理性并非一回事」。四个术语已写进第二轮提示，不能用它们证明模型有独立识别能力。
- 本次为小样本、非盲、未重复采样。未测在线翻译、对方 AI 客户端、整章连贯性或本机 LibreTranslate。星注当前只提供查词、语境检索和既有伴读，不会把查词拼接作为整句译文。
