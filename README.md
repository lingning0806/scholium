<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/scholium_lockup_gold.svg" />
    <img src="docs/brand/scholium_lockup_paper.svg" alt="Konstellation · Scholium（星丛 · 星注）" width="680" />
  </picture>
</p>

# Konstellation · Scholium（星丛 · 星注）

> Local-first academic PDF reading, parallel multi-edition alignment, local OCR, and glossary auditing workbench.  
> 本地优先（Local-first）的学术文献精读、多版本对照、本地 OCR 与术语核查工作台。

**状态：`v0.1.0-alpha.6`（公开预览 / 轻量内测版）** · **下载：[GitHub Releases](https://github.com/lingning0806/scholium/releases)** · **协议：[MIT](LICENSE)**

星丛 · 星注（Konstellation · Scholium）面向人文社科与哲学文献深度阅读场景，在不改动原始 PDF 的前提下，将原图精读、连续重排阅读、多语言/多版本段落对照、本地 OCR 与校订、零 AI 术语一致性体检，以及可核验页码的 AI 伴读集中到一个本机运行的工作台。

---

## 界面预览

<p align="center">
  <img src="docs/images/demo_overview.gif" alt="Konstellation · Scholium 实机演示（重排阅读 → 多版本对照 → Harness 双栏模型选择器 → 夜间书房 → 零 AI 整书术语体检）" width="900" />
</p>

| 纸感浅色主题：多版本对照精读 + Harness 双栏模型/推理强度选择器 | 深色主题：整书零 AI 术语一致性体检面板 |
| :---: | :---: |
| ![Scholium 多版本对照与模型选择器](docs/images/reader-parallel-harness.png) | ![Scholium 整书术语体检面板](docs/images/term-audit-dark.png) |

---

## 核心特性

1. **无损 `.bookpack` 伴生包与书库管理**
   - 路径导入只读挂载原件，拖入/选择文件按 SHA-256 去重保存本地副本，绝不修改原始 PDF；支持**同名源 PDF 校订后原位同步刷新 / 上传替换**（保留批注与既有工作流）。
   - 所有提取文本、坐标、OCR 历史版本、前置导读、批注与对话统一存储在 `~/.local/share/scholium/bookpacks/<book_id>.bookpack/`（可通过 `SCHOLIUM_DATA_DIR` 修改），并支持书包备份导出/导入与免密钥离线试读样书《两只钟》。
2. **原图精读、连续重排与 Markdown 精排覆盖层**
   - 支持 PDF 原图与几何重排视图无缝切换、跨页连续阅读与阅读位置持久化、全文检索与原页高亮回跳、划词高亮与行内/全书笔记、脚注与尾注面板。
   - **段下原地夹批（Scholia / 古籍疏注）与中文 IME 保护**：重排视图支持段落级与划词级原地夹批，提供暖金 / 朱砂 / 黛青三色标注、默认展开与安静折叠（滚动锚点零漂移）、与多版本对照边槽独立共存，以及从夹批一键带引文追问；划词工具栏支持 `Escape` 快捷收起，编辑框与问答框均具备中文输入法（IME）组合态防误关与未保存草稿二次确认。
   - 提供纸感浅色 / 夜间深色双主题、字号与宽边距调节、沉浸模式（`F8`）以及左右侧栏对称可缩放布局；支持 Markdown 直导与精排覆盖层（含无页码/跨版本页码重排、`ignore_page_markers` 开关与虚拟目录）。
   - 针对德文学术文献与考订版加固解析：变音符/软连字符/悬空复合词断词、AA/GA/GW/B 及右侧带点原稿边码豁免、水平线检测、`sup` 上标与符号脚注锚定、连续缩进长脚注与页底校勘记行号重排、多列学术对照表/续页无表头独立横滚、双栏论文分栏重排以及总标题/小节标题层次分离；重排跨远页跳转采用 DOM 元素级滚动锚点保持位置稳定。
3. **多版本挂载、跨版本 N:M 对齐与「原图叠译」**
   - 支持为同一本书挂载多个译本或外语原版（如中/英/德），自动进行跨版本段落 N:M 对齐，也支持在精读卡片上手动「重锚」。
   - 支持段下原地展开/收起对照、「仅看当前版本」切换、中-外双语对照与中-中多译本比对；PDF 原图视图内置「原图叠译」开关，保留原图纹理与文字层并叠加半透明对照卡。
4. **本地 OCR、逐行校订与扫描版印刷目录重建**
   - macOS 支持 Apple Vision 与 Tesseract，Windows / Linux 支持 Tesseract；提供单页识别、后台整本识别、断点续跑、逐行人工校订与识别版本切换。
   - 双层扫描 PDF 统一有效文本来源口径，支持显式指定页范围重扫；纯扫描 PDF 目录自动重建 **[Experimental]** 优先解析无书签 PDF 的印刷目录（自适应缩进、罗马+阿拉伯双段众数偏移与折行/`Part` 层级合并），同时支持已识别标题聚合、跨版本目录投影与侧栏显式目录重识别入口。
5. **离线词典、术语反查与零 AI 术语一致性体检**
   - 内置 150 条哲学/学术常用简释词典，支持个人词库 JSON 导入导出、TSV 术语主库与可分享术语包 DLC（`scholium.term-pack.v1`）。
   - **术语第一层零 AI 反查**：在对齐语境下点译文术语即可零 AI 反查原词、词形与本书跨页例句。
   - **零 AI 确定性术语体检 + 单段 AI 译文核查**：无需调用模型即可按语种隔离核对单段或整书术语对齐情况，支持中-中异译对比与 Markdown 报告导出；也可对已对齐段落按需发起单段 AI 译文核查（按模型与推理强度隔离缓存）。
6. **Harness 风格双栏模型选择器与可核验 AI 伴读**
   - 左侧按 **CLI Harness**（`claude_cli`、`codex_cli`）与 **云端/本地接口**（`gemini`、`deepseek`、`openai_compat`、`ollama`、离线 `mock`）分组，右侧按需展开推理强度选项，并全局同步「语境问答」与「核查译文」。
   - **可跳过 AI 纯离线阅读**：未配置密钥时仍可完整使用阅读、批注、检索、离线词典与零 AI 术语体检；前置导读与语境问答的所有原书引文均经核验并标注来源类型，点击 `[[p:N]]` 即可跳回原页高亮。
   - **问答前自动落盘与个人笔记来源隔离**：发起语境问答前自动保存（Flush）尚未手动落盘的页笔记与段下夹批草稿，按优先级将个人批注注入语境，并严格区分 `[个人笔记]` 与 `[原书页码实证]` 来源徽章，防止将个人想法误标为原书正文。
7. **大部头专著导读稳健性与应用内更新提醒**
   - 针对 500+ 页专著自动放宽 DeepSeek 输出上限（含 `deepseek-reasoner`），统一识别输出截断并具备拆单章逐节重试、论文模式两步降级与断连友好提示。
   - 书库页支持每 24 小时静默检查 GitHub Releases 新版本（并在「书库管理 → 版本与更新」提供手动检查，按平台与架构自动匹配安装包），零遥测，离线试读模式不发任何外网请求。

---

## 下载与安装（Windows / macOS 开箱即用）

前往 [GitHub Releases](https://github.com/lingning0806/scholium/releases) 或直接查看 [`v0.1.0-alpha.6`](https://github.com/lingning0806/scholium/releases/tag/v0.1.0-alpha.6) 下载对应平台安装包：

- **Windows 一键安装包（推荐）**：`Scholium-v0.1.0-alpha.6-Setup-win-x64.exe` — NSIS 图形化安装向导，自动创建桌面与开始菜单快捷方式；后续升级直接运行新版安装器覆盖即可，本地书包与 AI 配置不受影响。当前安装包尚未做商业代码签名，若 Windows Defender SmartScreen 弹出提示，请点击「更多信息 → 仍要运行」。
- **Windows 免安装便携版**：`Scholium-v0.1.0-alpha.6-win-x64.zip` — **请务必先完整解压到本地短路径（如 `C:\Scholium`），切勿在压缩包内直接双击运行**；解压后双击 `Scholium.cmd` 即可启动。
- **macOS（Apple Silicon, macOS 14+）**：`Scholium-v0.1.0-alpha.6-macos-arm64.dmg` — 打开后将 `Scholium.app` 拖入「应用程序」并双击启动（后台启动并自动打开浏览器）。当前安装包尚未做 Apple Developer 公证，首次打开若弹出 Gatekeeper 提示，请在「系统设置 → 隐私与安全性」中点击「仍要打开」。

> 启动后可在书架右上角「书库管理 → 版本与更新」随时手动检查新版本（自动按平台与架构匹配安装包）。

---

## 源码运行（macOS / Linux / Windows 开发环境）

### 前置依赖
- Python **3.12+** 与 [`uv`](https://docs.astral.sh/uv/)
- Node.js **18+** 与 `npm`
- 可选（仅本地 OCR 需要）：macOS 可直接使用系统 Apple Vision；跨平台可选装 [Tesseract](https://tesseract-ocr.github.io/tessdoc/Installation.html)

### 3 步运行

```bash
# 1. 克隆仓库并进入目录
git clone https://github.com/lingning0806/scholium.git
cd scholium

# 2. 安装前后端依赖（首次运行）
(cd backend && uv sync --frozen)
(cd frontend && npm install)

# 3. 启动本地服务（默认后端 :8420，前端 :5178）
./start.sh
```

启动后在浏览器打开 `http://127.0.0.1:5178/` 即可使用。

> **免密钥离线试读**：打开书架后直接点击「试读《两只钟》」，无需配置任何 API Key 即可体验原图定位、引文回跳、离线查词与零 AI 流程。

### 模型配置（按需）

复制 [.env.example](.env.example) 为 `.env` 后按需填写，或直接在阅读器右上角「伴读设置 → 连接设置」里配置：

- **Google Gemini 官方 API**（默认预设 `gemini-2.5-flash` / `gemini-2.5-pro`）：推荐运行 `./start.sh --gemini` 在终端隐藏输入本次密钥，避免明文落盘。
- **DeepSeek / OpenAI 兼容接口**：填入对应 `API Key` 与 `Base URL`（支持 SiliconFlow、OpenRouter、LM Studio 等）。
- **Ollama 本地模型**：启动本机 Ollama（默认 `http://127.0.0.1:11434/v1`）后直接选择本地模型。
- **Claude Code / Codex CLI**：本机已登录对应 CLI 后，可在双栏模型选择器中直接切换并调节推理强度。

### Windows 开发与验收说明

- 开发环境可直接运行根目录的 `start.cmd`。
- 打包免安装目录与离线验收说明请查阅 [windows/ACCEPTANCE.md](windows/ACCEPTANCE.md) 与 [详细使用指南](docs/DETAILED_GUIDE.md#windows-本地启动与验收)。

---

## 已知边界（v0.1.0-alpha.6）

- **纯扫描 PDF 目录自动识别仍属实验性能力（Experimental）**：已支持前言罗马数字 + 正文阿拉伯数字双段偏移、折行目录合并及 `Part` / 章层级识别，已完成 184 页扫描考订版（《〈蒂迈欧〉札记》）与 550 页真实扫描专著前段抽样实测；尚未在更多版式复杂的 500 页以上扫描专著上完成全量长测，欢迎反馈边界样例。
- **打包与平台支持**：现已提供 Windows `.exe`/`.zip` 与 macOS Apple Silicon `arm64 .dmg`（均尚未做商业代码签名/公证，首次打开可能出现 SmartScreen / Gatekeeper 提示）；Intel Mac 与 Linux 当前仍通过源码脚本启动。
- **无自动整本翻译 / 听书 / 云同步**：数据完全留在本地设备，跨设备迁移请通过「导出书包备份」与个人词库 JSON 手动完成。
- **外部文献库挂载为可选能力**：未配置 `SCHOLIUM_LIBRARY_DATA_DIR` / `SCHOLIUM_TERM_BANK_DIR` / `SCHOLIUM_FTS_DB_PATH` 时，核心功能不受影响。

---

## 进阶文档

- 完整功能说明、备份迁移、OCR 引擎选择与验收记录：[docs/DETAILED_GUIDE.md](docs/DETAILED_GUIDE.md)
- 后续研发路线图（`v0.1.x → v0.2.0`）：[docs/ROADMAP.md](docs/ROADMAP.md)
- Windows 验收步骤与试读题：[windows/ACCEPTANCE.md](windows/ACCEPTANCE.md) · [windows/READING-TRIAL.md](windows/READING-TRIAL.md)
- 历史评测记录：[evaluations/](evaluations/)

---

## 反馈与参与

当前处于 `v0.1.0-alpha.6` 轻量内测阶段。欢迎通过 GitHub Issues 提交复现步骤、OCR / 目录识别边界样例或体验建议；提交时请勿附带受版权保护的整本书 PDF 或个人 API Key。

## License

[MIT](LICENSE)
