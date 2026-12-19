import { useEffect, useRef, useState } from "react";
import { Pencil, X } from "lucide-react";
import { ChoiceHelp } from "../common/ChoiceHelp";
import { endpoint, modelUse, serviceAdvice, tasks, type Purpose } from "./modelAdvice";
import type {
  AiRuntimeConfig,
  EffortLevel,
  HarnessCatalog,
  ModelPreset,
  ModelTarget,
  ProviderKind,
  ReadingMode,
} from "../../types/bookpack";
import { useReaderStore } from "../../store/readerStore";

export const readingNames = { auto: "自动", guide: "导读", close: "精读", research: "研究讨论" };
const modes: ReadingMode[] = ["guide", "close", "research"];

export const EFFORT_LABELS: Record<EffortLevel, string> = {
  none: "关闭",
  low: "低",
  medium: "中",
  high: "高",
  xhigh: "极高",
  max: "极致",
};

export const EFFORT_DESCRIPTIONS: Record<EffortLevel, string> = {
  none: "不启用额外推理",
  low: "轻量快速响应",
  medium: "日常均衡推荐",
  high: "复杂辨析与深度推导",
  xhigh: "超长疑难论证",
  max: "最高推理预算",
};

export function isLocalEndpointUrl(address?: string | null): boolean {
  if (!address) return false;
  try {
    const u = new URL(address);
    return ["localhost", "127.0.0.1", "::1", "[::1]"].includes(u.hostname);
  } catch {
    return false;
  }
}

export function checkModelReadiness(
  target: ModelTarget | null,
  aiConfig: AiRuntimeConfig | null,
  geminiConfigured: boolean,
  cliStatus: Record<string, boolean>,
  providerOverride: ProviderKind | null
): { ready: boolean; reason: string } {
  if (!aiConfig) {
    return { ready: false, reason: "正在读取模型配置" };
  }
  if (!target || target.provider === "disabled" || !target.model.trim()) {
    return { ready: false, reason: "尚未选择可用模型" };
  }
  if (providerOverride && providerOverride !== target.provider) {
    return { ready: false, reason: `环境变量强制指定了 ${providerOverride}` };
  }
  if (target.provider === "gemini" && !geminiConfigured) {
    return { ready: false, reason: "未配置 GEMINI_API_KEY" };
  }
  if (
    (target.provider === "claude_cli" || target.provider === "codex_cli") &&
    !cliStatus[target.provider]
  ) {
    return {
      ready: false,
      reason: `本机未检测到 ${target.provider === "claude_cli" ? "claude" : "codex"} 命令`,
    };
  }
  if (target.provider === "deepseek" && !aiConfig.deepseek_api_key.trim()) {
    return { ready: false, reason: "未配置 DeepSeek API Key" };
  }
  if (
    target.provider === "openai_compat" &&
    !aiConfig.openai_api_key.trim() &&
    !isLocalEndpointUrl(aiConfig.openai_base_url)
  ) {
    return { ready: false, reason: "兼容接口缺少 API Key" };
  }
  return { ready: true, reason: "" };
}

export function resolveEffectiveQaModel({
  aiConfig,
  selectedQaModel,
  assignedModel,
  geminiConfigured,
  cliStatus,
  providerOverride,
  harnessCatalog,
}: {
  aiConfig: AiRuntimeConfig | null;
  selectedQaModel: (ModelTarget & { effort?: EffortLevel | null }) | null;
  assignedModel?: ModelTarget;
  geminiConfigured: boolean;
  cliStatus: Record<string, boolean>;
  providerOverride: ProviderKind | null;
  harnessCatalog: HarnessCatalog;
}): {
  provider: ProviderKind;
  model: string;
  effort: EffortLevel | null;
  ready: boolean;
  reason: string;
  isOverridden: boolean;
} {
  if (providerOverride === "mock") {
    return {
      provider: "mock",
      model: "mock-scholar",
      effort: null,
      ready: true,
      reason: "",
      isOverridden: true,
    };
  }

  const baseTarget: ModelTarget = selectedQaModel
    ? { provider: selectedQaModel.provider, model: selectedQaModel.model }
    : assignedModel ?? {
        provider: aiConfig?.qa_provider ?? "disabled",
        model: aiConfig?.qa_model ?? "",
      };

  const families = harnessCatalog[baseTarget.provider] ?? [];
  const family = families.find((f) => f.id === baseTarget.model);

  let effort: EffortLevel | null = null;
  if (selectedQaModel && selectedQaModel.effort !== undefined) {
    effort = selectedQaModel.effort;
  } else if (family) {
    const fallbackEff = aiConfig?.qa_effort;
    effort =
      fallbackEff && family.efforts.includes(fallbackEff)
        ? fallbackEff
        : family.default_effort;
  } else if (baseTarget.provider === "claude_cli" || baseTarget.provider === "codex_cli") {
    effort = aiConfig?.qa_effort ?? "medium";
  }

  const { ready, reason } = checkModelReadiness(
    baseTarget,
    aiConfig,
    geminiConfigured,
    cliStatus,
    providerOverride
  );
  return {
    provider: baseTarget.provider,
    model: baseTarget.model,
    effort,
    ready,
    reason,
    isOverridden: Boolean(selectedQaModel),
  };
}

export function pickQuickSwitchModel(
  cliStatus: Record<string, boolean>,
  aiConfig: AiRuntimeConfig | null,
  geminiConfigured: boolean
): (ModelTarget & { effort?: EffortLevel | null }) | null {
  if (cliStatus.claude_cli) {
    return { provider: "claude_cli", model: "sonnet", effort: "medium" };
  }
  if (cliStatus.codex_cli) {
    return { provider: "codex_cli", model: "default", effort: "medium" };
  }
  if (geminiConfigured) {
    return { provider: "gemini", model: "gemini-4-hydrogen", effort: null };
  }
  if (aiConfig?.deepseek_api_key.trim()) {
    return { provider: "deepseek", model: "deepseek-chat", effort: null };
  }
  return null;
}
export const modelKey = (target: ModelTarget) => JSON.stringify([target.provider, target.model]);
export const modelLabel = ({ provider, model }: ModelTarget) => {
  const name = { gemini: "Gemini", claude_cli: "Claude", codex_cli: "Codex", deepseek: "DeepSeek",
    ollama: "Ollama", mock: "离线", openai_compat: "兼容 API", disabled: "未设置" }[provider];
  if (provider === "disabled") return name;
  return name + " · " + (provider === "gemini" ? model.replace(/^gemini-/, "") : model);
};

export function modelOptions(config: AiRuntimeConfig, presets: ModelPreset[], catalog: HarnessCatalog) {
  const models = new Map<string, ModelTarget>();
  function add({ provider, model }: ModelTarget) {
    if (provider !== "disabled" && model) models.set(modelKey({ provider, model }), { provider, model });
  }
  add({ provider: config.qa_provider, model: config.qa_model });
  add({ provider: config.prelude_provider, model: config.prelude_model });
  Object.values(config.reading_models).forEach(add);
  add({ provider: "ollama", model: config.ollama_model });
  if (config.openai_model && config.openai_base_url && (config.openai_api_key || endpoint({provider:"openai_compat",model:config.openai_model},config)?.local))
    add({ provider: "openai_compat", model: config.openai_model });
  presets.forEach(add);
  for (const provider of ["claude_cli", "codex_cli"] as const)
    catalog[provider]?.forEach(item => add({ provider, model: item.id }));
  return models;
}

type Options = ReturnType<typeof modelOptions>;

export function ModelSelect({ label, value, options, fallback, onChange, disabled }: {
  label: string;
  value?: ModelTarget;
  options: Options;
  fallback?: string;
  onChange: (target?: ModelTarget) => void;
  disabled?: boolean;
}) {
  return (
    <select aria-label={label} value={value ? modelKey(value) : ""}
      title={value ? modelLabel(value) : fallback}
      onChange={e => onChange(options.get(e.target.value))} disabled={disabled}
      className="min-w-0 w-full truncate rounded-sm border px-1.5 py-1.5 cursor-pointer disabled:opacity-60"
      style={{ color: "var(--text-primary)", background: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}>
      {fallback && <option value="">{fallback}</option>}
      {value && !options.has(modelKey(value)) && <option value={modelKey(value)}>{modelLabel(value)}</option>}
      {Array.from(options, ([key, item]) => <option value={key} key={key}>{modelLabel(item)}</option>)}
    </select>
  );
}

export function ModelAdvice({ task, target, ocr, automatic, options, select, disabled }: {
  task: Purpose;
  target: ModelTarget;
  ocr?: boolean;
  automatic?: boolean;
  options?: Options;
  select?: (target:ModelTarget)=>void;
  disabled?: boolean;
}) {
  return <ChoiceHelp title="模型怎么选">{close=>
    <AdviceBody key={modelKey(target)+task} task={task} target={target} ocr={ocr} automatic={automatic}
      options={options} select={select && !disabled ? t=>{select(t);close();} : undefined}/>
  }</ChoiceHelp>;
}

function AdviceBody({task,target,ocr,automatic,options,select}: {
  task: Purpose; target:ModelTarget; ocr?:boolean; automatic?:boolean;
  options?:Options; select?:(target:ModelTarget)=>void;
}) {
  const { aiConfig, geminiConfigured, cliStatus, providerOverride } = useReaderStore();
  const [candidate,setCandidate] = useState(target);
  const selected = modelKey(candidate)===modelKey(target);
  const fixed = providerOverride && providerOverride!==target.provider;
  const usage = modelUse(candidate);
  const canPick = candidate.provider !== "disabled" &&
    (candidate.provider !== "gemini" || geminiConfigured) &&
    (candidate.provider !== "claude_cli" && candidate.provider !== "codex_cli" || cliStatus[candidate.provider]) &&
    (candidate.provider !== "deepseek" || aiConfig?.deepseek_api_key);
  return <>
    <div>
      <h3 className="font-medium text-[var(--accent-gold)]">{tasks[task].title}</h3>
      <p className="mt-1">{tasks[task].tip}</p>
      {ocr && <p className="mt-2 text-xs">扫描转写可能出错。先核对原图上的字形、读序和脚注，再用模型解释。</p>}
    </div>
    <div className="border-y border-[var(--border-hairline)] py-3 space-y-2">
      <p className="text-xs">{providerOverride==="mock" ? "本次运行 · 离线模拟" :
        (automatic ? "伴读默认" : "当前选择")+" · "+modelLabel(target)}</p>
      {automatic && aiConfig && modes.map(m=>
        <p key={m} className="text-xs">{readingNames[m]} · {aiConfig.reading_models[m] ?
          modelLabel(aiConfig.reading_models[m]) : "跟随伴读默认"}</p>)}
      {providerOverride && <p className="text-xs text-[var(--accent-vermilion)]">
        {providerOverride==="mock" ? "只可查看其他模型的用途，不会连接真实服务。" :
          "环境指定 "+providerOverride+"。"+(fixed ? "与当前选择不同，请核实后再发送。" : "")}
      </p>}
      {options && <label className="block space-y-1">
        <span className="text-xs font-medium">比较模型用途</span>
        <ModelSelect label="比较模型用途" value={candidate} options={options}
          onChange={t=>t && setCandidate(t)} />
      </label>}
      {usage && <p>{usage}</p>}
      {aiConfig && <p className="text-xs text-[var(--text-secondary)]">{serviceAdvice(candidate,aiConfig,geminiConfigured,cliStatus)}</p>}
      {!selected && select && canPick && (!providerOverride || providerOverride===candidate.provider) &&
        <button type="button" className="px-3 py-1.5 rounded-sm cursor-pointer bg-[var(--border-heavy)] text-[var(--bg-canvas)]"
          onClick={()=>select({provider:candidate.provider,model:candidate.model})}>选作{task==="translation"?"本次翻译":task==="prelude"?"本次导读":"本次提问"}模型</button>}
      {options && <p className="text-xs text-[var(--text-secondary)]">比较不会发送材料、测试连接或保存偏好。列表含预设，请核对本机配置。</p>}
    </div>
    <div className="space-y-2 text-xs text-[var(--text-secondary)]">
      <p><b>材料须保密</b>　优先用离线词典、页内检索或经确认不外传的本机模型。</p>
      <p><b>想梳理问题</b>　材料可外发时可试 Gemini 4 Hydrogen。短段翻译可试本机 Qwen3 8B，先指定译名。</p>
      <p><b>要检验论证</b>　用同一段比较候选模型能否给出反例、区分原说与推断。引文能定位，不保证解释成立。</p>
      <p>示例依据星注少量选段的试读与翻译记录，未覆盖所有模型或整书。</p>
    </div>
  </>;
}

function AssignmentRow({ name, label, value, onChange, options, fallback, disabled }: {
  name: string;
  label: string;
  value?: ModelTarget;
  onChange: (item?: ModelTarget) => void;
  options: Options;
  fallback?: string;
  disabled: boolean;
}) {
  const [editing, setEditing] = useState(false);
  const editable = value && ["ollama", "gemini", "deepseek", "openai_compat"].includes(value.provider);
  return (
    <div className="grid grid-cols-[4.5rem_minmax(0,1fr)] items-center gap-2">
      <span>{name}</span>
      <div className="flex gap-1 items-center">
        <ModelSelect label={label} value={value} options={options} fallback={fallback}
          disabled={disabled} onChange={item => { setEditing(false); onChange(item); }} />
        {editable && <button aria-label={"自定义" + label} title="自定义模型 ID" aria-expanded={editing}
          disabled={disabled} className="shrink-0 p-1.5 cursor-pointer" onClick={() => setEditing(!editing)}>
          <Pencil size={13}/>
        </button>}
      </div>
      {editing && editable && value && (
        <input autoFocus aria-label={label + " ID"} value={value.model} maxLength={200}
          disabled={disabled} placeholder="输入此服务的模型 ID" onChange={e => onChange({ ...value, model: e.target.value })}
          className="col-start-2 font-index rounded-sm border px-2 py-1.5 min-w-0"
          style={{ background: "var(--bg-canvas)", borderColor: "var(--border-hairline)" }}/>
      )}
    </div>
  );
}

export function ModelAssignments({ config, options, close }: {
  config: AiRuntimeConfig;
  options: Options;
  close: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [prelude, setPrelude] = useState<ModelTarget>({ provider: config.prelude_provider, model: config.prelude_model });
  const [choices, setChoices] = useState(config.reading_models);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const { saveAiConfig, providerOverride, geminiConfigured } = useReaderStore();
  const current = { provider: config.qa_provider, model: config.qa_model };

  useEffect(() => {
    const el = dialog.current!;
    el.showModal();
    return () => el.close();
  }, []);

  async function save() {
    if ([prelude, ...Object.values(choices)].some(item => item.provider !== "disabled" &&
        (!item.model.trim() || (item.provider === "gemini" && !item.model.trim().startsWith("gemini-"))))) {
      setError("请填写模型 ID，Gemini 模型须以 gemini- 开头。");
      return;
    }
    setSaving(true);
    setError("");
    try {
      await saveAiConfig({
        reading_models: choices, prelude_provider: prelude.provider, prelude_model: prelude.model.trim(),
      });
      close();
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存失败，请重试");
      setSaving(false);
    }
  }

  const usesGemini = [prelude, ...modes.map(mode => choices[mode] ?? current)]
    .some(target => target.provider === "gemini");
  return (
    <dialog ref={dialog} aria-labelledby="assign-title" onCancel={e => { e.preventDefault(); if (!saving) close(); }}
      className="m-auto w-[440px] max-w-[94vw] max-h-[88vh] overflow-auto rounded-md border shadow-xl backdrop:bg-black/30"
      style={{ color: "var(--text-primary)", background: "var(--bg-elevated)", borderColor: "var(--border-hairline)" }}>
      <div className="p-5 space-y-4 text-xs">
        <div className="flex items-center justify-between">
          <h2 id="assign-title" className="font-editorial text-lg font-semibold">模型分配</h2>
          <button aria-label="关闭模型分配" disabled={saving} className="cursor-pointer p-1" onClick={close}><X size={16}/></button>
        </div>
        <details className="leading-relaxed text-[var(--text-secondary)]">
          <summary className="cursor-pointer text-[var(--accent-gold)]">如何分配模型</summary>
          {(["prelude",...modes] as Purpose[]).map(key=><p className="mt-2" key={key}>
            <strong>{tasks[key].title}</strong>　{tasks[key].tip}</p>)}
        </details>
        <AssignmentRow name="前置导读" label="前置导读模型" value={prelude.provider === "disabled" ? undefined : prelude}
          fallback={prelude.provider === "disabled" ? "请选择模型" : undefined} options={options}
          disabled={saving} onChange={item => item && setPrelude(item)} />
        <div className="border-t pt-3 space-y-2" style={{ borderColor: "var(--border-hairline)" }}>
          <p className="break-words" style={{ color: "var(--text-secondary)" }}>伴读默认 · {modelLabel(current)}</p>
          {modes.map(mode => (
            <AssignmentRow key={mode} name={readingNames[mode]} label={readingNames[mode] + "伴读模型"} value={choices[mode]} options={options}
                fallback="跟随伴读默认" disabled={saving} onChange={item => {
                  const next = { ...choices };
                  if (item) next[mode] = item;
                  else delete next[mode];
                  setChoices(next);
                }} />
          ))}
        </div>
        <div className="space-y-1 leading-relaxed" style={{ color: "var(--text-secondary)" }}>
          <p>设置对所有书目生效，已有导读和问答保持原样。</p>
          <p>云端模型会收到问题、原文和相关上下文，可能计费。</p>
          {providerOverride && <p>当前环境指定服务为 {providerOverride}，优先于以上选择。</p>}
          {usesGemini && !geminiConfigured && <p style={{ color: "var(--accent-vermilion)" }}>Gemini 尚未配置密钥，使用前请在本机配置。</p>}
        </div>
        {error && <p role="alert" style={{ color: "var(--accent-vermilion)" }}>{error}</p>}
        <div className="flex items-center gap-3">
          <button disabled={saving} className="cursor-pointer mr-auto hover:underline" onClick={() => setChoices({})}>重置三种伴读方式</button>
          <button disabled={saving} className="cursor-pointer" onClick={close}>取消</button>
          <button disabled={saving} className="px-3 py-2 rounded-sm cursor-pointer"
            style={{ background: "var(--border-heavy)", color: "var(--bg-canvas)" }}
            onClick={() => void save()}>{saving ? "保存中…" : "保存分配"}</button>
        </div>
      </div>
    </dialog>
  );
}
