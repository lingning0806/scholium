import type { AiRuntimeConfig, ModelTarget, ReadingChoice } from "../../types/bookpack";

export type Purpose = ReadingChoice | "prelude" | "translation";

export const tasks: Record<Purpose, { title: string; tip: string }> = {
  auto: { title:"日常伴读", tip:"只想查一个词，先用离线词典。问一句话可用轻量模型。自动模式会按问题选择阅读方式，若各模式分配了不同模型，请核对发送前的确认提示。" },
  prelude: { title:"前置导读", tip:"读论文或梳理整章，选能处理长文、跟踪多步论证的模型。专著会分多次处理，可先试一个章节的伴读，再决定是否生成全书导读。" },
  guide: { title:"导读", tip:"想知道作者为什么在这里引入一个概念，选擅长连贯解释的模型。先让它讲清原先的回答卡在哪里，再回到正文。" },
  close: { title:"精读", tip:"词义和短句可先用本机模型。长难句、让步和多重否定，选能辨析语法的模型，逐句核对指代与否定范围。" },
  research: { title:"研究讨论", tip:"检验假说或比较解释，选推理能力强、能追踪多段证据的模型。要求给出反例和待核查之处，回看引文是否真的支持判断。" },
  translation: { title:"选段翻译", tip:"查单词先用词典。短句可先试本机多语模型，段落选擅长原文语种的模型。先确认译名，再检查否定、让步与注号。" },
};

export function endpoint(target: ModelTarget, config: AiRuntimeConfig) {
  const address = target.provider === "ollama" ? config.ollama_base_url :
    target.provider === "openai_compat" ? config.openai_base_url :
    target.provider === "deepseek" ? config.deepseek_base_url : "";
  try {
    const url = new URL(address);
    if (url.protocol === "http:" || url.protocol === "https:") {
      return { origin: url.origin, local: ["localhost", "127.0.0.1", "[::1]"].includes(url.hostname) };
    }
  } catch { /* No configured HTTP service. */ }
  return null;
}

// Availability here is deliberately limited to local configuration. No probing or model calls.
export function serviceAdvice(target:ModelTarget, config:AiRuntimeConfig, geminiKey:boolean, cli:Record<string,boolean>) {
  const {provider}=target;
  if (provider==="disabled" || !target.model.trim()) return "尚未选好模型。阅读、查词和笔记可直接使用。";
  if (provider==="mock") return "离线模拟只演示流程，不提供真实的学术判断或译文。";
  if (provider==="claude_cli" || provider==="codex_cli") {
    return (cli[provider] ? "已检测到命令，登录状态未验证。" : "本机未检测到此命令。")+
      "已有对应 CLI 环境时可使用。终端在本机运行，模型服务仍可能联网和计费。";
  }
  if (provider==="gemini") return (geminiKey ? "已配置密钥，模型权限未验证。" : "尚未配置 Gemini 密钥。")+
    "Google 官方接口会接收所选材料，可能计费。";
  const address = endpoint(target, config);
  if (!address) return "无法确认服务地址，使用前请检查连接设置。";
  const keyMissing = provider==="deepseek" && !config.deepseek_api_key || provider==="openai_compat" && !config.openai_api_key;
  return address.origin+" · "+(address.local ?
    "本机地址。请确认模型已加载、服务不向外转发，再处理私人文献。" :
    "非本机回环地址。材料将发往该服务，可能计费。")+
    (keyMissing ? "当前没有密钥，请确认服务是否需要。" : "");
}

export function modelUse({ provider, model }: ModelTarget) {
  if (provider==="mock" || provider==="disabled") return "";
  if (provider==="gemini" && model==="gemini-4-hydrogen")
    return "休谟、密尔两段试读中，比较适合梳理问题形成过程。遇到让步句，仍要复核推断。";
  if (provider==="gemini" && model==="gemini-4-neon")
    return "星注的前置导读预设。可从论文或章节结构开始试用，尚未做整本专著的实文对照。";
  if (provider==="ollama" && model.toLowerCase()==="qwen3:8b")
    return "可试短句翻译，先指定术语。既往试读曾把指代读反，复杂论证请逐句核对。";
  if (provider==="ollama") return "适合已有 Ollama 环境的读者。先用短段试速度和译名，再决定是否交给它一整章。";
  if (provider==="claude_cli" || provider==="codex_cli")
    return "普通问题先用快速伴读。确需多步核查时，再查看 Agent 模式的读取权限和推理强度。";
  if (provider==="deepseek") return "可从单段解释或论点整理试起。研究讨论时先核对版本和推理能力。";
  return "兼容接口支持多种模型。请按具体模型的语种、上下文长度和推理能力选择。";
}
