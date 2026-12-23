import {
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Compass,
  Copy,
  Loader2,
  Plug,
  Plus,
  RotateCcw,
  Send,
  Square,
  Settings2,
  Trash2,
  X,
  Zap,
} from "lucide-react";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { api, offlineTrial, ModelChanged, streamQaRequest } from "../../api/client";
import { useReaderStore, type CitationTarget } from "../../store/readerStore";
import type {
  AiRuntimeConfig,
  AiTestResult,
  ContextManifest,
  EffortLevel,
  ModelTarget,
  HarnessModelFamily,
  ProviderKind,
  QaMessage,
  QaMode,
  ReadingChoice,
  ToolTraceItem,
} from "../../types/bookpack";
import { EditorialCheckbox, EditorialSelect } from "../common/EditorialControls";
import { Dictionary } from "./Dictionary";
import { PageSources } from "../common/EvidenceBadge";
import { ScholarlyMarkdown } from "../common/ScholarlyMarkdown";

import { usePageOcr } from "./usePageOcr";
import { flushPageNoteDraft, PageNotes } from "./PageNotes";
import { useImeCompositionGuard } from "../../utils/ime";
import { flushAllPendingNotes } from "../../utils/noteFlushRegistry";
import { endpoint as modelEndpoint, modelUse, serviceAdvice } from "./modelAdvice";
import { ModelAdvice, ModelAssignments, modelLabel, modelOptions, readingNames, resolveEffectiveQaModel } from "./ReadingModels";
import { HarnessModelPicker } from "./HarnessModelPicker";
const readingSources = { question: "提问指定", manual: "手动", auto: "自动", followup: "沿用上轮" };

type EngineCategory = "cli" | "cloud" | "ollama" | "mock";

const EFFORT_LABELS: Record<string, string> = {
  low: "低",
  medium: "中",
  high: "高",
  xhigh: "极高",
  max: "最强",
  none: "自动",
};

function categoryOfProvider(p: ProviderKind): EngineCategory | null {
  if (p === "disabled") return null;
  if (p === "claude_cli" || p === "codex_cli") return "cli";
  if (p === "gemini" || p === "deepseek" || p === "openai_compat") return "cloud";
  if (p === "ollama") return "ollama";
  return "mock";
}

function formatProviderShort(p: ProviderKind): string {
  const map: Record<ProviderKind, string> = {
    disabled: "旧入口已停用",
    gemini: "Gemini 官方 API",
    claude_cli: "Claude",
    codex_cli: "Codex",
    deepseek: "DeepSeek",
    openai_compat: "兼容 API",
    ollama: "Ollama",
    mock: "Mock",
  };
  return map[p] ?? p;
}

function resolveFamilyAndEffort(
  families: HarnessModelFamily[],
  rawModel: string,
  rawEffort?: EffortLevel | string | null
): {
  family: HarnessModelFamily | null;
  familyId: string;
  activeEffort: EffortLevel;
} {
  const m = (rawModel || "").trim();
  let matched: HarnessModelFamily | null = null;
  let embeddedSuffix: EffortLevel | null = null;

  for (const fam of families) {
    if (m === fam.id) {
      matched = fam;
      break;
    }
    if (fam.supports_suffix_slug && m.startsWith(`${fam.id}-`)) {
      const suf = m.slice(fam.id.length + 1) as EffortLevel;
      if (["low", "medium", "high", "xhigh"].includes(suf)) {
        matched = fam;
        embeddedSuffix = suf;
        break;
      }
    }
  }

  if (!matched) {
    matched = families[0] ?? null;
  }
  if (!matched) {
    return {
      family: null,
      familyId: m,
      activeEffort: (rawEffort as EffortLevel) || "medium",
    };
  }
  if (matched.efforts.length === 0) {
    return { family: matched, familyId: matched.id, activeEffort: "none" };
  }

  const candidate = (rawEffort as EffortLevel) || embeddedSuffix || matched.default_effort;
  const activeEffort = matched.efforts.includes(candidate)
    ? candidate
    : matched.default_effort;

  return { family: matched, familyId: matched.id, activeEffort };
}

const MCP_SNIPPET = `{
  "mcpServers": {
    "scholium": {
      "command": "python3",
      "args": [
        "<请替换为 scholium_mcp.py 的绝对路径>"
      ],
      "env": { "SCHOLIUM_API_URL": "http://127.0.0.1:8420" }
    }
  }
}`;

function HarnessModelControls({
  families,
  modelValue,
  effortValue,
  disabled = false,
  compact = false,
  placement = "auto",
  onChange,
}: {
  families: HarnessModelFamily[];
  modelValue: string;
  effortValue: EffortLevel;
  disabled?: boolean;
  compact?: boolean;
  placement?: "auto" | "up" | "down";
  onChange: (nextModelId: string, nextEffort: EffortLevel) => void;
}) {
  if (families.length === 0) return null;
  const { family, familyId, activeEffort } = resolveFamilyAndEffort(
    families,
    modelValue,
    effortValue
  );
  const efforts = family?.efforts ?? [];

  const selectOptions = families.map((fam) => ({
    value: fam.id,
    label: fam.label,
    meta:
      fam.efforts.length === 0
        ? "自动"
        : `${EFFORT_LABELS[fam.efforts[0]] ?? fam.efforts[0]}–${EFFORT_LABELS[fam.efforts[fam.efforts.length - 1]] ?? fam.efforts[fam.efforts.length - 1]}`,
  }));

  return (
    <div className="flex items-center gap-1.5 min-w-0 w-full">
      <EditorialSelect
        value={familyId}
        options={selectOptions}
        disabled={disabled}
        compact={compact}
        placement={placement}
        className="flex-1 min-w-0"
        title="切换原生 Harness 模型"
        onChange={(nextId) => {
          const nextFam = families.find((f) => f.id === nextId);
          if (!nextFam) return;
          const nextEff: EffortLevel =
            nextFam.efforts.length === 0
              ? "none"
              : nextFam.efforts.includes(activeEffort)
                ? activeEffort
                : nextFam.default_effort;
          onChange(nextFam.id, nextEff);
        }}
      />

      {efforts.length > 0 ? (
        <div
          className="inline-flex border rounded-[2px] overflow-hidden shrink-0"
          style={{ borderColor: "var(--border-hairline)" }}
          title="切换推理强度（Reasoning Effort）"
        >
          {efforts.map((eff, idx) => {
            const active = activeEffort === eff;
            return (
              <button
                key={eff}
                type="button"
                disabled={disabled}
                onClick={() => onChange(familyId, eff)}
                className={`px-1.5 py-0.5 text-[10px] font-index cursor-pointer disabled:opacity-40 whitespace-nowrap ${
                  idx > 0 ? "border-l" : ""
                }`}
                style={{
                  borderColor: "var(--border-hairline)",
                  backgroundColor: active ? "var(--accent-gold-soft)" : "var(--bg-canvas)",
                  color: active ? "var(--text-primary)" : "var(--text-muted)",
                  fontWeight: active ? 600 : 400,
                }}
              >
                {EFFORT_LABELS[eff] ?? eff}
              </button>
            );
          })}
        </div>
      ) : (
        <span
          className="border px-1.5 py-0.5 rounded-[2px] text-[10px] font-index shrink-0"
          style={{
            borderColor: "var(--border-hairline)",
            backgroundColor: "var(--bg-surface)",
            color: "var(--text-muted)",
          }}
        >
          自动
        </span>
      )}
    </div>
  );
}

export function QaSidebar() {
  const {
    activeBookId,
    threads,
    activeThreadId,
    activeRightTab,
    activeSelection,
    editions,
    activeEditionId,
    compareEditionId,
    panes,
    aiConfig,
    cloudPresets,
    geminiConfigured,
    cliStatus,
    harnessCatalog,
    qaMode,
    selectedQaModel,
    setSelectedQaModel,
    setActiveRightTab,
    setActiveThreadId,
    setActiveSelection,
    modelPresets,
    providerOverride,
    modelLoadError,
    loadModels,
    saveAiConfig,
    refreshThreads,
    jumpToPage,
    jumpToEditionPage,
  } = useReaderStore();

  const activeDoc = useReaderStore(s =>
    s.activeEditionId === "primary"
      ? s.manifest?.primary_doc
      : s.manifest?.editions?.find((e) => e.edition_id === s.activeEditionId)?.doc
  );
  const noText =
    activeDoc?.source_type !== "epub" &&
    activeDoc?.source_type !== "markdown" &&
    (activeDoc?.has_text_layer === false || !!activeDoc?.textless_pages?.includes(panes.primary.currentPage));
  const { record: pageOcr } = usePageOcr(noText ? activeBookId : null, panes.primary.currentPage, activeEditionId);
  const ocrRevision = activeSelection ? activeSelection.ocr_revision ?? undefined : pageOcr?.revision;
  const selectionEdition = activeSelection?.edition_id ?? activeEditionId;
  const { record: selectionOcr } = usePageOcr(
    activeSelection?.ocr_revision ? activeBookId : null,
    activeSelection?.page_num ?? panes.primary.currentPage,
    selectionEdition
  );
  const focusOcr = activeSelection ? selectionOcr : pageOcr;
  const low = activeDoc?.source_type !== "epub" && activeDoc?.source_type !== "markdown" && focusOcr?.quality === "low";
  const needOcr = activeDoc?.source_type !== "epub" && activeDoc?.source_type !== "markdown" && (low || (noText && !activeSelection && !ocrRevision));
  const [reviewedOnly, setReviewedOnly] = useState(false);
  const [includeOcr, setIncludeOcr] = useState(false);
  useEffect(() => setIncludeOcr(false), [activeBookId, activeThreadId]);
  const [readingChoice, setReadingChoice] = useState<ReadingChoice>("auto");
  const [showTools, setShowTools] = useState(false);
  useEffect(() => { if (activeRightTab !== "qa") setShowTools(false); }, [activeRightTab]);
  const [assigning, setAssigning] = useState(false);
  const [confirmation, setConfirmation] = useState<ModelChanged>();
  const [question, setQuestion] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [streamingText, setStreamingText] = useState("");
  const [streamingManifest, setStreamingManifest] = useState<ContextManifest | null>(null);
  const [streamingTools, setStreamingTools] = useState<ToolTraceItem[]>([]);
  const [streamingThinkingTokens, setStreamingThinkingTokens] = useState(0);
  const [streamingStatus, setStreamingStatus] = useState<string | null>(null);
  const [liveSessionId, setLiveSessionId] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // 星映式连接设置抽屉状态
  const [connOpen, setConnOpen] = useState(false);
  const [advancedConnOpen, setAdvancedConnOpen] = useState(false);
  const [applyGuide,setApplyGuide] = useState(false);
  const requested = useReaderStore(s=>s.connectionRequested);
  const [mcpOpen, setMcpOpen] = useState(false);
  const [copiedMcp, setCopiedMcp] = useState(false);
  const [draft, setDraft] = useState<AiRuntimeConfig | null>(null);
  const [savingConn, setSavingConn] = useState(false);
  const [testingConn, setTestingConn] = useState(false);
  const [testResult, setTestResult] = useState<AiTestResult | null>(null);
  const [saveNotice, setSaveNotice] = useState<string | null>(null);

  const abortRef = useRef<AbortController | null>(null);
  const connectionDialog = useRef<HTMLDialogElement>(null);
  const ime = useImeCompositionGuard();
  useEffect(()=>{
    if (offlineTrial || !requested || !aiConfig || streaming || activeRightTab!=="qa") return;
    const isCustom =
      aiConfig.qa_provider === "openai_compat" &&
      !cloudPresets.some((p) => p.provider === "openai_compat" && p.base_url === aiConfig.openai_base_url);
    setDraft(aiConfig);
    setAdvancedConnOpen(isCustom);
    setApplyGuide(false);
    setConnOpen(true);
    setTestResult(null);
    setSaveNotice(null);
    useReaderStore.setState({connectionRequested:false});
  },[requested,aiConfig,cloudPresets,streaming,activeRightTab]);
  const messagesRef = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const [paused, setPaused] = useState(false);
  const latest = () => {
    follow.current = true;
    setPaused(false);
    const el = messagesRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  };

  useEffect(() => {
    const dialog = connectionDialog.current;
    if (!connOpen || !dialog) return;
    dialog.showModal();
    return () => dialog.close();
  }, [connOpen]);

  const activeThread = threads.find((t) => t.thread_id === activeThreadId) ?? threads[0] ?? null;
  const lastAnswer = activeThread?.messages.slice().reverse().find(m => m.role === "assistant");
  const currentMode = streamingManifest?.reading_mode ?? lastAnswer?.context_manifest?.reading_mode;
  const assigned = readingChoice !== "auto" ? aiConfig?.reading_models[readingChoice] : undefined;
  const options = useMemo(() => aiConfig
    ? modelOptions(aiConfig, modelPresets, harnessCatalog)
    : new Map<string, ModelTarget>(), [aiConfig, modelPresets, harnessCatalog]);
  const effectiveQaModel = useMemo(
    () =>
      resolveEffectiveQaModel({
        aiConfig,
        selectedQaModel,
        assignedModel: assigned,
        geminiConfigured,
        cliStatus,
        providerOverride,
        harnessCatalog,
      }),
    [aiConfig, selectedQaModel, assigned, geminiConfigured, cliStatus, providerOverride, harnessCatalog]
  );
  const current: ModelTarget = {
    provider: effectiveQaModel.provider,
    model: effectiveQaModel.model,
  };
  const effectiveProvider = providerOverride ?? current.provider;
  const connection = aiConfig && modelEndpoint({ ...current, provider: effectiveProvider }, aiConfig);
  const offDevice = categoryOfProvider(effectiveProvider)==="cloud" ||
    categoryOfProvider(effectiveProvider)==="cli" ||
    (effectiveProvider==="ollama" && !connection?.local);
  const remoteNote = connection?.local ? "请确认本机服务不外传。" : "外部服务可能计费。";
  const effectiveSessionId = liveSessionId ?? (activeThread?.native_provider === effectiveProvider
    ? activeThread.native_session_id : null);
  const activeCliFamilies = harnessCatalog[effectiveProvider] ?? [];
  const autoWithChoices = !selectedQaModel && readingChoice === "auto" && aiConfig && Object.keys(aiConfig.reading_models).length > 0;
  const resetChoice = () => {
    setSelectedQaModel(null);
    setConfirmation(undefined);
  };
  useEffect(() => {
    setConfirmation(undefined);
    setErrorMsg(null);
  }, [activeBookId, activeThread?.thread_id]);

  useEffect(() => {
    setConfirmation(undefined);
  }, [readingChoice, question, activeSelection, aiConfig, selectedQaModel, panes.primary.currentPage, ocrRevision, includeOcr, reviewedOnly]);

  useEffect(() => {
    setTestResult(null);
  }, [draft]);

  useEffect(() => {
    setLiveSessionId(null);
  }, [activeThread?.thread_id]);

  useLayoutEffect(() => {
    // A newly created thread receives its ID while the first response is still streaming.
    if (!streaming) latest();
  }, [activeThread?.thread_id, activeBookId]);

  useLayoutEffect(() => {
    if (follow.current) latest();
  }, [activeThread?.messages.length, streaming, streamingText, streamingTools.length, streamingStatus, activeRightTab]);

  if (!activeBookId) return null;

  const openDrawer = () => {
    const nextOpen = !connOpen;
    setApplyGuide(false);
    setDraft(nextOpen ? aiConfig : null);
    if (nextOpen && aiConfig) {
      const isCustom =
        aiConfig.qa_provider === "openai_compat" &&
        !cloudPresets.some((p) => p.provider === "openai_compat" && p.base_url === aiConfig.openai_base_url);
      setAdvancedConnOpen(isCustom);
    }
    setSaveNotice(null);
    setTestResult(null);
    setConnOpen(nextOpen);
  };

  const handleSaveConfig = async () => {
    if (!draft || savingConn) return;
    setSavingConn(true);
    setSaveNotice(null);
    try {
      // Do not overwrite model assignments or a mode saved from the composer.
      const patch = Object.fromEntries(Object.entries(draft).filter(([key, value]) =>
        key !== "reading_models" && key !== "qa_mode" && value !== aiConfig?.[key as keyof AiRuntimeConfig]
      ));
      if (applyGuide) {
        patch.prelude_provider = draft.qa_provider;
        patch.prelude_model = draft.qa_model;
        patch.prelude_effort = draft.qa_effort;
      }
      await saveAiConfig(patch);
      setDraft(useReaderStore.getState().aiConfig);
      setSaveNotice("配置已保存");
      setTimeout(() => setSaveNotice(null), 2200);
    } catch (err) {
      setSaveNotice(err instanceof Error ? err.message : "保存失败");
    } finally {
      setSavingConn(false);
    }
  };

  const saveQuick = async (patch: Partial<AiRuntimeConfig>) => {
    if (savingConn) return;
    setSavingConn(true);
    try {
      await saveAiConfig(patch);
    } catch (error) {
      setErrorMsg(error instanceof Error ? error.message : "保存失败");
    } finally {
      setSavingConn(false);
    }
  };

  const handleTestConnection = async () => {
    if (!draft || testingConn) return;
    setTestingConn(true);
    setTestResult(null);
    const p = draft.qa_provider;
    let model = draft.qa_model;
    const effort = draft.qa_effort;
    let baseUrl: string | null = null;
    let apiKey: string | null = null;

    if (p === "deepseek") {
      baseUrl = draft.deepseek_base_url;
      apiKey = draft.deepseek_api_key;
    } else if (p === "openai_compat") {
      baseUrl = draft.openai_base_url;
      apiKey = draft.openai_api_key;
      model = draft.qa_model || draft.openai_model;
    } else if (p === "ollama") {
      baseUrl = draft.ollama_base_url;
      model = draft.qa_model || draft.ollama_model;
    }

    try {
      const res = await api.testAiConnection({
        provider: p,
        model,
        effort,
        base_url: baseUrl,
        api_key: apiKey,
      });
      setTestResult(res);
    } catch (err) {
      setTestResult({
        ok: false,
        provider: p,
        model,
        latency_ms: 0,
        reply: "",
        native_harness_supported: false,
        error: err instanceof Error ? err.message : "连通测试失败",
      });
    } finally {
      setTestingConn(false);
    }
  };

  const handleModeSwitch = (nextMode: QaMode) => {
    if (nextMode !== qaMode) void saveQuick({ qa_mode: nextMode });
  };

  const handleNewThread = async () => {
    const th = await api.createThread(activeBookId, "新伴读对话");
    await refreshThreads(activeBookId);
    setActiveThreadId(th.thread_id);
  };

  const handleDeleteThread = async (tid: string) => {
    await api.deleteThread(activeBookId, tid);
    await refreshThreads(activeBookId);
  };

  const handleResetNativeSession = async () => {
    if (!activeThread || streaming) return;
    await api.resetThreadSession(activeBookId, activeThread.thread_id);
    setLiveSessionId(null);
    await refreshThreads(activeBookId);
  };

  const handleCopyMcp = async () => {
    try {
      await navigator.clipboard.writeText(MCP_SNIPPET);
      setCopiedMcp(true);
      setTimeout(() => setCopiedMcp(false), 1800);
    } catch {
      // ignore clipboard errors
    }
  };

  const handleSend = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    const q = question.trim();
    if (!q || needOcr || streaming || savingConn || !aiConfig) return;
    const expected = confirmation?.target ?? (
      providerOverride === "mock" && current.provider !== "mock"
        ? { provider: "mock" as const, model: "mock-scholar" } : current
    );
    if (expected.provider === "disabled" && !autoWithChoices) {
      setErrorMsg("请先选择本次模型或设置伴读默认模型。");
      return;
    }

    setErrorMsg(null);
    setShowTools(false);
    setStreaming(true);
    setStreamingText("");
    setStreamingManifest(null);
    setStreamingTools([]);
    setStreamingThinkingTokens(0);
    setStreamingStatus(null);

    const controller = new AbortController();
    abortRef.current = controller;

    const currentPage = activeSelection?.page_num ?? panes.primary.currentPage;

    try {
      const flushRes = await flushAllPendingNotes(async () => {
        const flushedCurrent = await flushPageNoteDraft(activeBookId, currentPage, activeEditionId);
        if (panes.primary.currentPage !== currentPage) {
          const flushedView = await flushPageNoteDraft(
            activeBookId,
            panes.primary.currentPage,
            activeEditionId
          );
          return flushedCurrent || flushedView;
        }
        return flushedCurrent;
      });
      if (flushRes.failed > 0) {
        setErrorMsg(`部分未保存批注未能自动保存：${flushRes.errors[0] || "请稍后重试"}`);
      }

      await streamQaRequest(
        activeBookId,
        {
          thread_id: activeThread?.thread_id ?? null,
          question: q,
          page_num: currentPage,
          active_edition_id: activeEditionId !== "primary" ? activeEditionId : undefined,
          parallel_edition_id:
            compareEditionId && compareEditionId !== activeEditionId ? compareEditionId : undefined,
          selection: activeSelection,
          provider: selectedQaModel?.provider,
          model: selectedQaModel?.model,
          effort: effectiveQaModel.effort ?? undefined,
          expected_model: expected.provider === "disabled" ? null : expected,
          mode: ocrRevision || includeOcr ? "fast" : qaMode,
          include_ocr: includeOcr || undefined,
          reviewed_only: includeOcr && reviewedOnly || undefined,
          ocr_revision: ocrRevision,
          reading_mode: readingChoice,
        },
        {
          onContextManifest: (tid, m) => {
            latest();
            setActiveThreadId(tid);
            setStreamingManifest(m);
          },
          onSession: (payload) => {
            setActiveThreadId(payload.thread_id);
            setLiveSessionId(payload.native_session_id);
          },
          onStatus: (msg) => {
            setStreamingStatus(msg);
          },
          onThinking: (payload) => {
            if (payload.thinking_tokens > 0) {
              setStreamingThinkingTokens(payload.thinking_tokens);
            }
          },
          onToolStart: (tool) => {
            setStreamingTools((prev) => [...prev, tool]);
          },
          onToolDone: (tool) => {
            setStreamingTools((prev) => {
              const idx = prev.findIndex((t) => t.tool_id === tool.tool_id);
              if (idx === -1) return [...prev, tool];
              const copy = [...prev];
              copy[idx] = tool;
              return copy;
            });
          },
          onDelta: (delta) => {
            setStreamingText((prev) => prev + delta);
          },
          onCitationsVerified: () => {
            // 最终验证内容随 done 落盘
          },
          onDone: async (tid, _msg, nativeId) => {
            setActiveThreadId(tid);
            if (nativeId) setLiveSessionId(nativeId);
            setConfirmation(undefined);
            setQuestion(prev => prev.trim() === q ? "" : prev);
            await refreshThreads(activeBookId);
          },
          onError: (msg) => setErrorMsg(msg),
        },
        controller.signal
      );
    } catch (err) {
      if (err instanceof ModelChanged && !controller.signal.aborted) {
        setConfirmation(err);
      } else if ((err as Error).name !== "AbortError") {
        setErrorMsg(err instanceof Error ? err.message : "问答请求失败");
      }
    } finally {
      setStreaming(false);
      setStreamingText("");
      setStreamingManifest(null);
      setStreamingTools([]);
      setStreamingThinkingTokens(0);
      setStreamingStatus(null);
      abortRef.current = null;
    }
  };

  const draftCategory = draft ? categoryOfProvider(draft.qa_provider) : "cli";
  const endpoint = draft?.qa_provider === "deepseek" ? draft.deepseek_base_url : draft?.openai_base_url;
  const preset = cloudPresets.find(p => p.provider === draft?.qa_provider &&
    (p.provider === "gemini" || p.base_url === endpoint));
  const currentApiKey = draft
    ? (draft.qa_provider === "deepseek" ? draft.deepseek_api_key : draft.openai_api_key)
    : "";
  const isMaskedApiKey = currentApiKey.includes("••••");
  const isCustomCompat = draft?.qa_provider === "openai_compat" && !preset;
  const draftCliFamilies = draft ? harnessCatalog[draft.qa_provider] ?? [] : [];

  return (
    <aside
      className="h-full w-full min-w-0 flex flex-col border-l overflow-hidden"
      style={{
        borderColor: "var(--border-hairline)",
        backgroundColor: "var(--bg-elevated)",
      }}
    >
      {/* 顶部 Tab 栏 */}
      <div
        className="border-b flex items-center text-xs shrink-0 min-w-0"
        style={{ borderColor: "var(--border-hairline)", backgroundColor: "var(--bg-surface)" }}
      >
        {(
          [
            ["qa", "语境问答"],
            ["marginalia", noText ? "本页 OCR" : "笔记与 OCR"],
            ["glossary", "术语速查"],
          ] as ["qa" | "marginalia" | "glossary", string][]
        ).map(([k, label]) => {
          const active = activeRightTab === k;
          return (
            <button
              key={k}
              type="button"
              onClick={() => setActiveRightTab(k)}
              className="flex-1 py-2.5 border-b-2 transition-colors cursor-pointer truncate px-1"
              style={{
                borderBottomColor: active ? "var(--accent-gold)" : "transparent",
                color: active ? "var(--text-primary)" : "var(--text-secondary)",
                fontWeight: active ? 600 : 400,
              }}
            >
              {label}
            </button>
          );
        })}
      </div>

      {/* Tab 1: 全书语境伴读与原生 Harness */}
      {activeRightTab === "qa" ? (
        <>
          {assigning && aiConfig && (
            <ModelAssignments config={aiConfig} options={options} close={() => setAssigning(false)} />
          )}
          {/* 星映式可折叠 AI 连接配置抽屉 */}
          {connOpen && draft ? (
            <dialog ref={connectionDialog} aria-labelledby="connections-title"
              onCancel={e => { e.preventDefault(); if (!testingConn && !savingConn) openDrawer(); }}
              className="m-auto w-[470px] max-w-[94vw] max-h-[90vh] overflow-auto rounded-md border shadow-xl backdrop:bg-black/30"
              style={{ color: "var(--text-primary)", background: "var(--bg-elevated)", borderColor: "var(--border-hairline)" }}>
              <div className="flex items-center justify-between px-4 pt-3 pb-1">
                <h2 id="connections-title" className="font-editorial text-base font-semibold">连接设置</h2>
                <button type="button" className="p-1 cursor-pointer" aria-label="关闭连接设置"
                  disabled={testingConn || savingConn} onClick={openDrawer}><X size={16}/></button>
              </div>
            <fieldset disabled={testingConn || savingConn}
              className="p-4 space-y-3 text-xs min-w-0"
              style={{
                borderColor: "var(--border-hairline)",
                backgroundColor: "var(--bg-canvas)",
              }}
            >
              <p className="leading-relaxed">阅读、检索和批注无需 AI。想提问时，再选择已有账号的服务或本地模型。</p>
              {providerOverride === "mock" && <p className="text-[var(--accent-vermilion)]">当前环境仅模拟问答，请勿输入真实密钥。</p>}
              {/* 4 类引擎切换 */}
              <div className="grid grid-cols-4 gap-1 min-w-0">
                {(
                  [
                    ["cli", "CLI", "claude_cli"],
                    ["cloud", "云端 API", "gemini"],
                    ["ollama", "Ollama", "ollama"],
                    ["mock", "Mock", "mock"],
                  ] as [EngineCategory, string, ProviderKind][]
                ).map(([cat, label, defaultProv]) => {
                  const active = draftCategory === cat;
                  return (
                    <button
                      key={cat}
                      type="button"
                      onClick={() => {
                        setTestResult(null);
                        let nextModel = draft.qa_model;
                        let nextEffort: EffortLevel = draft.qa_effort;
                        if (cat === "cli") {
                          const fams = harnessCatalog[defaultProv] ?? [];
                          const resolved = resolveFamilyAndEffort(
                            fams,
                            "sonnet",
                            "medium"
                          );
                          nextModel = resolved.familyId;
                          nextEffort = resolved.activeEffort;
                        } else if (cat === "cloud") {
                          nextModel = "gemini-2.5-flash";
                          nextEffort = "none";
                        } else if (cat === "ollama") {
                          nextModel = draft.ollama_model || "qwen2.5:14b";
                          nextEffort = "none";
                        } else {
                          nextModel = "mock-scholar";
                          nextEffort = "none";
                        }
                        setDraft({
                          ...draft,
                          qa_provider: defaultProv,
                          qa_model: nextModel,
                          qa_effort: nextEffort,
                        });
                      }}
                      className="border py-1 px-1 rounded-[2px] text-center cursor-pointer font-index text-[10.5px] truncate"
                      style={{
                        borderColor: active ? "var(--accent-gold)" : "var(--border-hairline)",
                        backgroundColor: active ? "var(--accent-gold-soft)" : "var(--bg-surface)",
                        fontWeight: active ? 600 : 400,
                      }}
                    >
                      {label}
                    </button>
                  );
                })}
              </div>

              {/* CLI Harness 配置：原生模型家族下拉 + 推理强度分段药丸 */}
              {draftCategory === "cli" ? (
                <div className="space-y-2 min-w-0">
                  <div className="grid grid-cols-2 gap-1 min-w-0">
                    {(["claude_cli", "codex_cli"] as ProviderKind[]).map((cp) => {
                      const active = draft.qa_provider === cp;
                      const avail = cliStatus[cp];
                      return (
                        <button
                          key={cp}
                          type="button"
                          onClick={() => {
                            const fams = harnessCatalog[cp] ?? [];
                            const firstFam = fams[0];
                            setDraft({
                              ...draft,
                              qa_provider: cp,
                              qa_model: firstFam?.id ?? (cp === "claude_cli" ? "sonnet" : "default"),
                              qa_effort: firstFam?.default_effort ?? "medium",
                            });
                          }}
                          className="border py-1 px-1 rounded-[2px] flex items-center justify-center gap-1 cursor-pointer text-[10.5px] min-w-0 truncate"
                          style={{
                            borderColor: active ? "var(--accent-gold)" : "var(--border-hairline)",
                            backgroundColor: active ? "var(--accent-gold-soft)" : "var(--bg-surface)",
                          }}
                        >
                          <span
                            className="w-1.5 h-1.5 rounded-full shrink-0"
                            style={{ backgroundColor: avail ? "#2F6F4E" : "var(--text-muted)" }}
                          />
                          <span className="truncate">{formatProviderShort(cp)} CLI</span>
                        </button>
                      );
                    })}
                  </div>

                  <div className="space-y-1 min-w-0">
                    <div className="flex items-center justify-between text-[10px] font-index" style={{ color: "var(--text-muted)" }}>
                      <span>模型与推理强度（Harness）</span>
                    </div>
                    <HarnessModelControls
                      families={draftCliFamilies}
                      modelValue={draft.qa_model}
                      effortValue={draft.qa_effort}
                      placement="down"
                      onChange={(nextModelId, nextEffort) =>
                        setDraft({ ...draft, qa_model: nextModelId, qa_effort: nextEffort })
                      }
                    />
                  </div>
                </div>
              ) : null}

              {/* 云端兼容 API（星映一键预设条） */}
              {draftCategory === "cloud" ? (
                <div className="space-y-1.5 min-w-0">
                  <div className="flex flex-wrap gap-1">
                    {cloudPresets
                      .filter((cp) => cp.provider !== "ollama")
                      .map((cp) => (
                        <button
                          key={cp.id}
                          aria-pressed={preset?.id === cp.id}
                          type="button"
                          onClick={() => {
                            setTestResult(null);
                            setAdvancedConnOpen(false);
                            if (cp.provider === "gemini") {
                              setDraft({ ...draft, qa_provider: "gemini", qa_model: cp.default_model, qa_effort: "none" });
                            } else if (cp.provider === "deepseek") {
                              setDraft({
                                ...draft,
                                qa_provider: "deepseek",
                                qa_model: cp.default_model,
                                deepseek_api_key: draft.deepseek_base_url === cp.base_url ? draft.deepseek_api_key : "",
                                deepseek_base_url: cp.base_url,
                              });
                            } else {
                              setDraft({
                                ...draft,
                                qa_provider: "openai_compat",
                                qa_model: cp.default_model,
                                openai_api_key: draft.openai_base_url === cp.base_url ? draft.openai_api_key : "",
                                openai_base_url: cp.base_url,
                                openai_model: cp.default_model,
                              });
                            }
                          }}
                          className="border px-2 py-1 rounded-sm text-xs cursor-pointer aria-pressed:font-bold"
                          style={{
                            borderColor: preset?.id === cp.id ? "var(--accent-gold)" : "var(--border-hairline)",
                            backgroundColor: preset?.id === cp.id ? "var(--accent-gold-soft)" : "var(--bg-surface)",
                          }}
                        >
                          {cp.label}
                        </button>
                      ))}
                    <button
                      aria-pressed={isCustomCompat}
                      type="button"
                      onClick={() => {
                        setTestResult(null);
                        const matchesBuiltin = cloudPresets.some(
                          (cp) => cp.provider === "openai_compat" && cp.base_url === draft.openai_base_url
                        );
                        setDraft({
                          ...draft,
                          qa_provider: "openai_compat",
                          openai_base_url: matchesBuiltin ? "" : draft.openai_base_url,
                          openai_api_key: matchesBuiltin && draft.openai_api_key.includes("••••") ? "" : draft.openai_api_key,
                          qa_model: matchesBuiltin ? "" : (draft.openai_model || draft.qa_model),
                          openai_model: matchesBuiltin ? "" : (draft.openai_model || draft.qa_model),
                        });
                        setAdvancedConnOpen(true);
                      }}
                      className="border px-2 py-1 rounded-sm text-xs cursor-pointer aria-pressed:font-bold"
                      style={{
                        borderColor: isCustomCompat ? "var(--accent-gold)" : "var(--border-hairline)",
                        backgroundColor: isCustomCompat ? "var(--accent-gold-soft)" : "var(--bg-surface)",
                      }}
                    >
                      自定义兼容 API
                    </button>
                  </div>
                  {draft.qa_provider === "gemini" ? (
                    <div className="space-y-1.5">
                      <p>Google 官方接口 · {geminiConfigured ? "后端已配置密钥" : "未配置密钥。Windows 完整包请先退出星注，双击 Scholium-Gemini.cmd，按提示输入密钥。macOS 用 ./start.sh --gemini。离线测试包仅模拟问答。"}</p>
                      <p style={{ color: "var(--text-muted)" }}>
                        提问与相关原文、历史及检索片段将发往 Google，可能产生费用。请勿发送敏感材料。
                      </p>
                      <details>
                        <summary className="cursor-pointer">模型 · {draft.qa_model}</summary>
                      <input
                        aria-label="Gemini API 模型"
                        className="w-full border px-2 py-1 rounded-[2px] font-index"
                        value={draft.qa_model}
                        onChange={e => {
                          setTestResult(null);
                          setDraft({ ...draft, qa_model: e.target.value });
                        }}
                      />

                      </details>
                    </div>
                  ) : (
                    <>
                      <label className="block leading-relaxed">
                        <span className="flex items-center justify-between gap-2">
                          <span>{preset?.label ?? "自定义服务"} 的 API Key</span>
                          {isMaskedApiKey ? (
                            <span className="text-[11px] font-medium shrink-0" style={{ color: "#2F6F4E" }}>
                              已保存（脱敏显示，留空不改）
                            </span>
                          ) : null}
                        </span>
                        <input type="password" autoComplete="off" placeholder="粘贴服务商提供的密钥，留空保留已有密钥"
                          value={currentApiKey}
                          onChange={e => setDraft({ ...draft, [draft.qa_provider === "deepseek" ? "deepseek_api_key" : "openai_api_key"]: e.target.value })}
                          className="block mt-1 w-full border border-[var(--border-hairline)] rounded-sm px-2 py-2 bg-[var(--bg-elevated)]"/>
                      </label>
                      <p className="leading-relaxed break-all text-[var(--text-secondary)]">
                        {endpoint ? `密钥用于连接 ${endpoint}。` : "请先在下方填写兼容接口地址（Base URL）。"}
                        保存后写入本机书库，请勿同步含密钥的配置。
                        测试会发出请求，提问时会发送问题和相关原文，可能计费。
                      </p>
                      <details
                        open={advancedConnOpen}
                        onToggle={(e) => setAdvancedConnOpen(e.currentTarget.open)}
                      >
                        <summary className="cursor-pointer break-all">高级设置 · {draft.qa_model || "未填写模型"}</summary>
                        <label className="block mt-2">接口地址
                          <input type="text" value={endpoint} placeholder="https://dashscope.aliyuncs.com/compatible-mode/v1"
                            onChange={e => setDraft(draft.qa_provider === "deepseek"
                              ? {
                                  ...draft,
                                  deepseek_base_url: e.target.value,
                                  deepseek_api_key: draft.deepseek_api_key.includes("••••") ? "" : draft.deepseek_api_key,
                                }
                              : {
                                  ...draft,
                                  openai_base_url: e.target.value,
                                  openai_api_key: draft.openai_api_key.includes("••••") ? "" : draft.openai_api_key,
                                })}
                            className="w-full border px-2 py-1 font-index"/>
                        </label>
                        <label className="block mt-2">模型名称（英文 Model ID）
                          <input type="text" value={draft.qa_model} placeholder="例如 qwen-plus / deepseek-v4.1-flash-1214"
                            onChange={e => setDraft({ ...draft, qa_model: e.target.value,
                              openai_model: draft.qa_provider === "openai_compat" ? e.target.value : draft.openai_model })}
                            className="w-full border px-2 py-1 font-index"/>
                        </label>
                      </details>
                    </>
                  )}
                </div>
              ) : null}

              {/* 本地 Ollama */}
              {draftCategory === "ollama" ? (
                <div className="grid grid-cols-2 gap-1.5 min-w-0">
                  <input
                    type="text"
                    placeholder="Ollama Base URL"
                    value={draft.ollama_base_url}
                    onChange={(e) => setDraft({ ...draft, ollama_base_url: e.target.value })}
                    className="min-w-0 border px-2 py-1 rounded-[2px] font-index text-[10.5px]"
                    style={{
                      borderColor: "var(--border-hairline)",
                      backgroundColor: "var(--bg-elevated)",
                    }}
                  />
                  <input
                    type="text"
                    placeholder="Model (e.g. qwen2.5:14b)"
                    value={draft.qa_model}
                    onChange={(e) =>
                      setDraft({
                        ...draft,
                        qa_model: e.target.value,
                        ollama_model: e.target.value,
                      })
                    }
                    className="min-w-0 border px-2 py-1 rounded-[2px] font-index text-[10.5px]"
                    style={{
                      borderColor: "var(--border-hairline)",
                      backgroundColor: "var(--bg-elevated)",
                    }}
                  />
                </div>
              ) : null}

              <details className="text-[var(--text-secondary)]">
                <summary className="cursor-pointer">这个模型适合做什么？</summary>
                <p className="mt-2">{modelUse({provider:draft.qa_provider,model:draft.qa_model})}</p>
                <p className="break-words">{serviceAdvice({provider:draft.qa_provider,model:draft.qa_model}, draft, geminiConfigured, cliStatus)}</p>
              </details>
              <EditorialCheckbox label="导读也使用此模型（保留各模式单独设置）"
                checked={applyGuide} onChange={setApplyGuide}/>
              <details>
              <summary className="cursor-pointer mb-2">高级 · Agent 读取范围</summary>
              <div
                className="border p-2 space-y-1.5 rounded-[2px] min-w-0"
                style={{
                  borderColor: "var(--border-hairline)",
                  backgroundColor: "var(--bg-surface)",
                }}
              >
                <EditorialCheckbox
                  checked={draft.allow_bookpack_tools}
                  onChange={(checked) =>
                    setDraft({ ...draft, allow_bookpack_tools: checked })
                  }
                  label="Agent 只读挂载本书正文和目录，导读随语境提供"
                />
                <EditorialCheckbox
                  checked={draft.allow_library_mcp}
                  onChange={(checked) =>
                    setDraft({ ...draft, allow_library_mcp: checked })
                  }
                  label="允许调用已挂载的本地文献库 MCP 实查原典与词典"
                />
              </div>

              </details>
              <p className="leading-relaxed text-[var(--text-secondary)]">保存后用于伴读与选段翻译。测试会向所选服务发送简短请求，可能计费，不含书页。</p>
              <button type="button" className="cursor-pointer underline" onClick={openDrawer}>暂不连接，继续阅读</button>
              <div className="flex items-center justify-between gap-2 min-w-0">
                <div className="flex items-center gap-1.5 shrink-0">
                  <button
                    type="button"
                    onClick={() => void handleSaveConfig()}
                    disabled={savingConn}
                    className="px-2.5 py-1 rounded-[2px] cursor-pointer font-medium whitespace-nowrap"
                    style={{
                      backgroundColor: "var(--border-heavy)",
                      color: "var(--bg-canvas)",
                    }}
                  >
                    {savingConn ? "保存中…" : "保存配置"}
                  </button>
                  <button
                    type="button"
                    onClick={() => void handleTestConnection()}
                    disabled={testingConn}
                    className="border px-2.5 py-1 rounded-[2px] cursor-pointer whitespace-nowrap"
                    style={{
                      borderColor: "var(--border-hairline)",
                      backgroundColor: "var(--bg-surface)",
                    }}
                  >
                    {testingConn ? "测速中…" : "测试连通"}
                  </button>
                </div>
                {saveNotice ? (
                  <span className="font-index text-[10px] truncate" style={{ color: "#2F6F4E" }}>
                    {saveNotice}
                  </span>
                ) : null}
              </div>

              {testResult ? (
                <div
                  className="border p-1.5 rounded-[2px] font-index text-[10px] break-words"
                  style={{
                    borderColor: testResult.ok ? "#2F6F4E" : "var(--accent-vermilion)",
                    color: testResult.ok ? "#2F6F4E" : "var(--accent-vermilion)",
                    backgroundColor: "var(--bg-surface)",
                  }}
                >
                  {testResult.ok
                    ? `✓ ${testResult.model} · ${testResult.latency_ms}ms · ${testResult.reply || "OK"}${testResult.native_harness_supported ? "（原生 Harness）" : ""}`
                    : `✕ 连通失败：${testResult.error || "未知错误"}`}
                </div>
              ) : null}

              {/* 外部 Antigravity / Claude MCP 挂载代码折叠 */}
              <div className="pt-0.5 min-w-0">
                <button
                  type="button"
                  onClick={() => setMcpOpen((v) => !v)}
                  className="flex items-center gap-1 font-index text-[10px] hover:underline cursor-pointer"
                  style={{ color: "var(--text-secondary)" }}
                >
                  {mcpOpen ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
                  <span className="truncate">外部 Antigravity / Claude MCP 挂载（scholium_mcp.py）</span>
                </button>
                {mcpOpen ? (
                  <div className="mt-1 space-y-1">
                    <pre
                      className="border p-2 rounded-[2px] text-[9.5px] overflow-x-auto leading-snug"
                      style={{
                        borderColor: "var(--border-hairline)",
                        backgroundColor: "var(--bg-surface)",
                      }}
                    >
                      {MCP_SNIPPET}
                    </pre>
                    <button
                      type="button"
                      onClick={() => void handleCopyMcp()}
                      className="border px-2 py-0.5 rounded-[2px] inline-flex items-center gap-1 text-[10px] cursor-pointer"
                      style={{
                        borderColor: "var(--border-hairline)",
                        backgroundColor: "var(--bg-surface)",
                      }}
                    >
                      {copiedMcp ? <Check size={10} /> : <Copy size={10} />}
                      <span>{copiedMcp ? "已复制 JSON" : "复制 MCP 配置"}</span>
                    </button>
                  </div>
                ) : null}
              </div>
            </fieldset>
            </dialog>
          ) : null}

          {/* 会话选择与原生会话ID条 */}
          <div
            className="px-3 py-1.5 border-b flex items-center justify-between gap-2 text-xs shrink-0 min-w-0"
            style={{ borderColor: "var(--border-hairline)" }}
          >
            <div className="flex items-center gap-1 min-w-0 flex-1">
              <EditorialSelect
                value={activeThread?.thread_id ?? ""}
                options={
                  threads.length === 0
                    ? [{ value: "", label: "新伴读对话" }]
                    : threads.map((t) => ({
                        value: t.thread_id,
                        label: t.title,
                        meta: t.native_session_id
                          ? `#${t.native_session_id.slice(0, 6)}`
                          : undefined,
                      }))
                }
                disabled={streaming}
                onChange={(tid) => setActiveThreadId(tid || null)}
                compact
                placement="down"
                className="flex-1 min-w-0"
              />
              <button
                type="button"
                onClick={() => void handleNewThread()}
                disabled={streaming}
                title="新建对话"
                className="border p-1.5 rounded-md cursor-pointer shrink-0 transition-colors hover:bg-[var(--bg-hover)]"
                style={{ borderColor: "var(--border-subtle)" }}
              >
                <Plus size={13} />
              </button>
            </div>
            <button type="button" aria-expanded={showTools} aria-controls="qa-options"
              className="flex shrink-0 items-center gap-1 py-1 cursor-pointer hover:underline text-[var(--text-secondary)]"
              onClick={() => setShowTools(!showTools)}>
              <Settings2 size={14}/>伴读设置
            </button>
          </div>
          {showTools && <div id="qa-options" className="shrink-0 max-h-[30%] overflow-auto px-3 py-2 border-b border-[var(--border-hairline)] bg-[var(--bg-surface)] space-y-2 text-xs">
            <div className="flex items-center gap-3 flex-wrap">
            {offlineTrial ? <span>离线试读仅模拟问答，不需要设置连接。</span> : <>
            <button type="button" disabled={!aiConfig || streaming || savingConn}
              onClick={() => setAssigning(true)} className="cursor-pointer shrink-0 hover:underline">
              模型分配
            </button>
            <button
              type="button"
              disabled={!aiConfig || savingConn || streaming || testingConn}
              onClick={openDrawer}
              className="flex items-center gap-1 border px-2 py-1 rounded-md cursor-pointer shrink-0 font-index text-[10.5px] whitespace-nowrap transition-colors hover:bg-[var(--bg-hover)]"
              style={{
                borderColor: connOpen ? "var(--accent-gold)" : "var(--border-subtle)",
                backgroundColor: connOpen ? "var(--accent-gold-soft)" : "var(--bg-canvas)",
                color: "var(--text-primary)",
              }}
            >
              <Plug size={11} />
              <span>连接设置</span>
            </button></>}
              {activeThread ? (
                <button
                  type="button"
                  onClick={() => void handleDeleteThread(activeThread.thread_id)}
                  disabled={streaming}
                  title="删除当前对话"
                  className="border p-1 rounded-md cursor-pointer shrink-0 transition-colors hover:bg-[var(--bg-hover)]"
                  style={{ borderColor: "var(--border-subtle)", color: "var(--text-muted)" }}
                >
                  <Trash2 size={12} />
                </button>
              ) : null}

            {effectiveSessionId ? (
              <div className="flex items-center gap-1 shrink-0">
                <span
                  className="font-index text-[10px] px-2 py-0.5 border rounded-full"
                  style={{
                    borderColor: "var(--border-subtle)",
                    color: "var(--text-secondary)",
                    backgroundColor: "var(--bg-surface)",
                  }}
                  title={`原生会话 ID: ${effectiveSessionId}`}
                >
                  #{effectiveSessionId.slice(0, 8)}
                </span>
                <button
                  type="button"
                  onClick={() => void handleResetNativeSession()}
                  disabled={streaming}
                  title="重置原生 --resume 会话"
                  className="border p-1 rounded-md cursor-pointer disabled:opacity-40 transition-colors hover:bg-[var(--bg-hover)]"
                  style={{ borderColor: "var(--border-subtle)", color: "var(--text-muted)" }}
                >
                  <RotateCcw size={11} />
                </button>
              </div>
            ) : null}
            </div>

            {!!activeDoc?.textless_pages?.length && !needOcr &&
              <label className="flex gap-2 items-center text-[11px] cursor-pointer">
                <input type="checkbox" checked={includeOcr} disabled={streaming}
                  onChange={e => setIncludeOcr(e.target.checked)}/>允许检索全书已识别文字
              </label>}
            {includeOcr && !needOcr && <label className="flex gap-2 items-center text-[11px] cursor-pointer">
              <input type="checkbox" checked={reviewedOnly} disabled={streaming}
                onChange={e=>setReviewedOnly(e.target.checked)}/>扫描页只用人工校订版
            </label>}
            {!needOcr && !ocrRevision && !includeOcr && <>
            <div className="flex items-center justify-between gap-2 text-[11px] min-w-0">
              <div className="editorial-segment shrink-0">
                <button
                  type="button"
                  disabled={streaming || savingConn || connOpen}
                  onClick={() => handleModeSwitch("fast")}
                  className="px-2 py-0.5 flex items-center gap-1 cursor-pointer whitespace-nowrap"
                  style={{
                    backgroundColor:
                      qaMode === "fast" ? "var(--accent-gold-soft)" : "var(--bg-canvas)",
                    color: qaMode === "fast" ? "var(--text-primary)" : "var(--text-muted)",
                    fontWeight: qaMode === "fast" ? 600 : 400,
                  }}
                >
                  <Zap size={10.5} />
                  <span>快速伴读</span>
                </button>
                <button
                  type="button"
                  disabled={streaming || savingConn || connOpen}
                  onClick={() => handleModeSwitch("agent")}
                  className="px-2 py-0.5 flex items-center gap-1 border-l cursor-pointer whitespace-nowrap"
                  style={{
                    borderColor: "var(--border-hairline)",
                    backgroundColor:
                      qaMode === "agent" ? "var(--accent-gold-soft)" : "var(--bg-canvas)",
                    color: qaMode === "agent" ? "var(--text-primary)" : "var(--text-muted)",
                    fontWeight: qaMode === "agent" ? 600 : 400,
                  }}
                >
                  <Compass size={10.5} />
                  <span>Agent 深度</span>
                </button>
              </div>
              <span className="font-index text-[10px] truncate" style={{ color: "var(--text-muted)" }}>
                {qaMode === "agent" ? "按引擎能力执行" : "直接回答"}
              </span>
            </div>

            {/* 第二行：仿原生 Harness 模型家族 + 推理强度直切 */}
            {activeCliFamilies.length > 0 && !selectedQaModel && !assigned && !autoWithChoices && !providerOverride ? (
              <HarnessModelControls
                families={activeCliFamilies}
                modelValue={current.model}
                effortValue={aiConfig?.qa_effort ?? "medium"}
                disabled={streaming || savingConn || connOpen}
                compact
                placement="up"
                onChange={(qa_model, qa_effort) => void saveQuick({ qa_model, qa_effort })}
              />
            ) : null}

            </>}
          </div>}

          {/* 对话消息流 */}
          <div ref={messagesRef} aria-label="伴读消息" role="region"
            className="flex-1 min-h-0 overflow-y-auto overflow-x-hidden px-3.5 py-3 space-y-4 min-w-0"
            onScroll={event => {
              const el = event.currentTarget;
              follow.current = el.scrollHeight - el.scrollTop - el.clientHeight <= 16;
              setPaused(!follow.current);
            }}>
            {!activeThread || activeThread.messages.length === 0 ? (
              <div className="py-5 text-center space-y-2 text-xs" style={{ color: "var(--text-secondary)" }}>
                <p className="font-editorial text-sm font-semibold" style={{ color: "var(--text-primary)" }}>
                  {ocrRevision || needOcr ? "扫描页伴读" : "全书语境伴读"}
                </p>
                {ocrRevision || needOcr ? <p>
                  {low ? "本页识别置信度偏低，核对文字后再提问。" : needOcr ? "本页没有可用的文本层。可以在本机识别文字后提问。"
                    : "可直接提问，也可在原图划选句段后点「追问此段」。引文请对照扫描图核实。"}
                </p> : <div className="mx-auto max-w-[25em] text-left leading-6 space-y-1 px-2">
                  <p>划词看简释，划句点「笔记」记录想法。</p>
                  <p>在下方问第 {panes.primary.currentPage} 页的内容，也可选中原句点「追问此段」。</p>
                  {offlineTrial && <p className="text-[var(--accent-gold)]">离线试读仅演示问答流程，请回原文核对。</p>}
                </div>}
              </div>
            ) : (
              activeThread.messages.map((msg) => (
                <MessageBubble
                  key={msg.message_id}
                  msg={msg}
                  onJumpPage={(pg, bbox, citation, sourceEl, targetEditionId) => {
                    if (targetEditionId && targetEditionId !== activeEditionId) {
                      void jumpToEditionPage(targetEditionId, pg, citation, sourceEl);
                    } else {
                      jumpToPage(pg, bbox, "primary", citation, sourceEl);
                    }
                  }}
                />
              ))
            )}

            {streaming ? (
              <div
                className="border-l-2 pl-3 py-1 space-y-2 min-w-0"
                style={{ borderLeftColor: "var(--accent-gold)" }}
              >
                {streamingStatus ? (
                  <div
                    className="text-[11px] border px-2 py-1 rounded-[2px] break-words"
                    style={{
                      borderColor: "var(--border-hairline)",
                      backgroundColor: "var(--bg-surface)",
                      color: "var(--text-secondary)",
                    }}
                  >
                    {streamingStatus}
                  </div>
                ) : null}

                {streamingTools.length > 0 || streamingThinkingTokens > 0 ? (
                  <HarnessTracePanel
                    toolTraces={streamingTools}
                    thinkingTokens={streamingThinkingTokens}
                    defaultOpen
                  />
                ) : null}

                {streamingText ? (
                  <ScholarlyMarkdown
                    variant="qa"
                    streaming
                    content={streamingText}
                    onJumpPage={(pg, quote, sourceEl, editionLabel) => {
                      if (editionLabel) return;
                      const cit = quote ? { phrase: quote } : undefined;
                      const targetEd = streamingManifest?.active_edition_id ?? undefined;
                      if (targetEd && targetEd !== activeEditionId) {
                        void jumpToEditionPage(targetEd, pg, cit, sourceEl);
                      } else {
                        jumpToPage(pg, null, "primary", cit, sourceEl);
                      }
                    }}
                  />
                ) : (
                  <span className="text-xs flex items-center gap-1.5" style={{ color: "var(--text-muted)" }}>
                    <Loader2 size={12} className="animate-spin" />
                    <span>
                      {streamingManifest?.ocr_revision ? "正在阅读本页转写…" : qaMode === "agent"
                        ? "正在根据上下文作答…"
                        : "正在结合全书语境检索与思考…"}
                    </span>
                  </span>
                )}
                {streamingManifest ? (
                  <ContextManifestBar manifest={streamingManifest} />
                ) : null}
              </div>
            ) : null}

          </div>
          {paused && (
            <button type="button" className="shrink-0 py-1 text-xs cursor-pointer border-t"
              style={{ color: "var(--accent-gold)", borderColor: "var(--border-hairline)" }}
              onClick={latest}>↓ {streaming ? "继续跟随回答" : "回到最新回答"}</button>
          )}

          {/* 底部输入与原生 Harness 模型/推理强度直切区 */}
          <form
            onSubmit={handleSend}
            className="qa-composer border-t px-3 py-2.5 space-y-2 shrink-0 min-w-0 max-h-[68%] overflow-auto"
            style={{ borderColor: "var(--border-subtle)", backgroundColor: "var(--bg-surface)" }}
          >
            <div className="qa-selectors text-xs">
              <label className="flex shrink-0 items-center gap-1">
                <span className="sr-only">阅读方式</span>
                <select aria-label="阅读方式" title="阅读方式 · 自动根据问题选择，也可手动切换" value={readingChoice} disabled={streaming}
                  onChange={e => { setReadingChoice(e.target.value as ReadingChoice); setErrorMsg(null); }}
                  className="border rounded-lg px-2 py-1 cursor-pointer transition-colors"
                  style={{ background: "var(--bg-elevated)", borderColor: "var(--border-subtle)", boxShadow: "var(--shadow-card)" }}>
                  {Object.entries(readingNames).map(([value, label]) =>
                    <option key={value} value={value}>{value === "auto" ? "自动模式" : label}</option>)}
                </select>
              </label>
              {currentMode && readingChoice === "auto" && <span className="qa-last-mode text-[11px] text-[var(--text-secondary)]" aria-live="polite">
                {(streamingManifest ? "本轮 · " : "上轮 · ") + readingNames[currentMode]}
              </span>}
            {modelLoadError ? (
              <button type="button" onClick={() => void loadModels()} className="cursor-pointer">加载失败 · 重试</button>
            ) : (
              <HarnessModelPicker
                aiConfig={aiConfig}
                modelPresets={modelPresets}
                harnessCatalog={harnessCatalog}
                geminiConfigured={geminiConfigured}
                cliStatus={cliStatus}
                providerOverride={providerOverride}
                effectiveModel={effectiveQaModel}
                selectedOverride={selectedQaModel}
                assignedModel={assigned}
                disabled={offlineTrial || streaming || !aiConfig || savingConn}
                onSelect={(next) => {
                  setSelectedQaModel(next);
                  setConfirmation(undefined);
                  setErrorMsg(null);
                }}
                onResetDefault={() => {
                  resetChoice();
                  setErrorMsg(null);
                }}
                onSaveDefault={async (next) => {
                  await saveAiConfig({
                    qa_provider: next.provider,
                    qa_model: next.model,
                    ...(next.effort ? { qa_effort: next.effort } : {}),
                  });
                }}
                onOpenConnections={openDrawer}
              />
            )}
            {aiConfig && <ModelAdvice task={confirmation?.mode ?? readingChoice} target={confirmation?.target ?? current}
              automatic={!!autoWithChoices && !confirmation} options={options} ocr={!!ocrRevision || includeOcr}
              disabled={streaming || savingConn}
              select={item=>{setSelectedQaModel({ ...item, effort: undefined });setConfirmation(undefined);setErrorMsg(null);}}/>}
            </div>
            {(selectedQaModel || (providerOverride && providerOverride !== "mock") || (qaMode === "agent" && !ocrRevision && !includeOcr && !needOcr)) &&
              <div className="flex items-center flex-wrap gap-2 text-[11px] text-[var(--text-secondary)]">
                {selectedQaModel && <button type="button" disabled={streaming} className="cursor-pointer underline" onClick={resetChoice}>已切选 · 恢复默认</button>}
                {providerOverride && <span>环境指定服务 · {formatProviderShort(providerOverride)}</span>}
                {qaMode === "agent" && !ocrRevision && !includeOcr && !needOcr && <span>Agent 深度</span>}
              </div>}

            {aiConfig && effectiveProvider === "gemini" && !geminiConfigured && !autoWithChoices &&
              <div className="text-xs text-[var(--text-secondary)]">
                Gemini 尚未连接。<button type="button" className="cursor-pointer underline" onClick={openDrawer}>连接或换用其他服务</button>
              </div>}
            {needOcr ? <button type="button" className="text-xs cursor-pointer underline"
              onClick={() => {
                if (activeSelection) jumpToPage(activeSelection.page_num);
                setActiveRightTab("marginalia");
              }}>{low ? "低置信度 · 对照原图校订" : "打开本页 OCR"}</button>
            : ocrRevision || includeOcr ? <p className="text-[11px] leading-relaxed text-[var(--accent-slate)]" data-ocr-notice>
              {focusOcr?.corrected ? "人工校订" : ocrRevision ? "OCR 待核对" : "原生文字"} ·{" "}
              {includeOcr && reviewedOnly ? "全书检索仅用原生文字和人工校订，附相关对话。" : includeOcr ? "发送全书相关节选与对话，排除低置信度页。" : "仅发送本页节选与相关对话，不含图片。"}
              {offDevice && remoteNote}
            </p> :
            offDevice ?
              <p className="text-[11px] text-[var(--accent-slate)]">将向所选服务发送问题、相关原文与对话。{remoteNote}</p> : null}

            {activeSelection ? (
              <div
                className="border px-2.5 py-1.5 text-xs flex items-center justify-between gap-2 rounded-lg min-w-0"
                style={{
                  borderColor: "var(--accent-gold)",
                  backgroundColor: "var(--accent-gold-soft)",
                }}
              >
                <div className="min-w-0 flex items-baseline gap-2">
                  <div className="shrink-0 text-[10.5px]" style={{ color: "var(--accent-gold)" }}>
                    {activeSelection.edition_id && activeSelection.edition_id !== "primary"
                      ? `${editions.find((e) => e.edition_id === activeSelection.edition_id)?.short_label ?? activeSelection.edition_id} · `
                      : ""}
                    {ocrRevision ? "引用识别文字" : "引用划选句"} · p.{activeSelection.page_num}
                  </div>
                  <div className="line-clamp-2 italic break-words" title={activeSelection.selected_text}>
                    “{activeSelection.selected_text}”
                  </div>
                </div>
                <button
                  type="button"
                  aria-label="取消引用选段"
                  onClick={() => setActiveSelection(null)}
                  className="shrink-0 cursor-pointer"
                >
                  <X size={13} />
                </button>
              </div>
            ) : null}

            {errorMsg && (
              <div role="alert" className="flex gap-2 items-start rounded-lg border px-2.5 py-1.5 text-xs"
                style={{ color: "var(--accent-vermilion)", background: "var(--accent-vermilion-soft)" }}>
                <span className="break-words min-w-0 flex-1 max-h-16 overflow-auto">{errorMsg}</span>
                {!offlineTrial && <button type="button" onClick={openDrawer} className="cursor-pointer underline">检查连接</button>}
                <button type="button" aria-label="关闭错误提示" className="cursor-pointer" onClick={() => setErrorMsg(null)}><X size={14}/></button>
              </div>
            )}
            {confirmation && (
              <div role="status" className="text-xs border rounded-sm p-2 leading-relaxed break-words"
                style={{ borderColor: "var(--accent-gold)", backgroundColor: "var(--accent-gold-soft)" }}>
                本轮为{readingNames[confirmation.mode]}，将使用 {modelLabel(confirmation.target)}。
                {confirmation.target.provider !== "mock" && aiConfig && <span className="block">
                  {serviceAdvice(confirmation.target,aiConfig,geminiConfigured,cliStatus)}
                </span>}
                尚未调用模型，再次发送以确认。
                <button type="button" className="ml-1 cursor-pointer underline" onClick={() => setConfirmation(undefined)}>取消</button>
              </div>
            )}
            <div className="flex gap-2 items-end min-w-0">
              <textarea
                rows={2}
                disabled={needOcr}
                value={question}
                onChange={(e) => setQuestion(e.target.value)}
                onCompositionStart={ime.onCompositionStart}
                onCompositionEnd={ime.onCompositionEnd}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey && !ime.isComposingOrRecent(e)) {
                    e.preventDefault();
                    void handleSend();
                  }
                }}
                placeholder={`针对第 ${activeSelection?.page_num ?? panes.primary.currentPage} 页提问…`}
                title="Enter 发送，Shift+Enter 换行"
                className="qa-input flex-1 min-w-0 border px-3 py-2 rounded-lg resize-none outline-none transition-colors focus:border-[var(--accent-gold)]"
                style={{
                  borderColor: "var(--border-subtle)",
                  backgroundColor: "var(--bg-elevated)",
                  color: "var(--text-primary)",
                  boxShadow: "var(--shadow-card)",
                }}
              />
              {streaming ? (
                <button
                  type="button"
                  onClick={() => abortRef.current?.abort()}
                  title="停止生成"
                  className="border px-3 py-2 rounded-lg cursor-pointer shrink-0 transition-colors hover:bg-[var(--accent-vermilion-soft)]"
                  style={{
                    borderColor: "var(--accent-vermilion)",
                    color: "var(--accent-vermilion)",
                    backgroundColor: "var(--bg-canvas)",
                  }}
                >
                  <Square size={14} />
                </button>
              ) : (
                <button
                  type="submit"
                  aria-label={confirmation ? "确认发送" : "发送提问"}
                  disabled={needOcr || !question.trim() || savingConn || !aiConfig}
                  className="px-3 py-2 rounded-lg cursor-pointer disabled:opacity-40 shrink-0 transition-opacity hover:opacity-90"
                  style={{
                    backgroundColor: "var(--border-heavy)",
                    color: "var(--bg-canvas)",
                    boxShadow: "var(--shadow-card)",
                  }}
                >
                  {confirmation ? <span className="text-xs">确认</span> : <Send size={14} />}
                </button>
              )}
            </div>
          </form>
        </>
      ) : null}

      {activeRightTab === "marginalia" && (
        <PageNotes
          key={`${activeBookId}:${activeEditionId}`}
          book={activeBookId}
          editionId={activeEditionId}
          page={panes.primary.currentPage}
          noText={noText}
        />
      )}

      {activeRightTab === "glossary" && <Dictionary book={activeBookId}/>}
    </aside>
  );
}

function HarnessTracePanel({
  toolTraces,
  thinkingTokens,
  cacheReadTokens,
  defaultOpen = false,
}: {
  toolTraces: ToolTraceItem[];
  thinkingTokens: number;
  cacheReadTokens?: number;
  defaultOpen?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const runningTool = toolTraces.find((t) => t.status === "running");

  const summaryParts: string[] = [];
  if (thinkingTokens > 0) summaryParts.push(`思考 ${thinkingTokens} tok`);
  if (toolTraces.length > 0) summaryParts.push(`工具 ${toolTraces.length} 次`);
  if (cacheReadTokens && cacheReadTokens > 0) {
    summaryParts.push(`缓存 ${Math.round(cacheReadTokens / 1000)}k`);
  }

  return (
    <div className="text-[11px] min-w-0" style={{ color: "var(--text-secondary)" }}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="hover:underline cursor-pointer font-index inline-flex items-center gap-1 max-w-full truncate"
      >
        {runningTool ? (
          <Loader2 size={10.5} className="animate-spin shrink-0" style={{ color: "var(--accent-gold)" }} />
        ) : open ? (
          <ChevronDown size={11} className="shrink-0" />
        ) : (
          <ChevronRight size={11} className="shrink-0" />
        )}
        <span className="truncate">
          {runningTool
            ? `正在调用 ${runningTool.tool_name}…`
            : `Agent 轨迹（${summaryParts.join(" · ") || "原生会话"}）`}
        </span>
      </button>

      {open && toolTraces.length > 0 ? (
        <div
          className="mt-1 border p-2 space-y-1.5 rounded-[2px] font-index text-[10.5px] min-w-0"
          style={{
            borderColor: "var(--border-hairline)",
            backgroundColor: "var(--bg-surface)",
          }}
        >
          {toolTraces.map((t) => (
            <div key={t.tool_id} className="space-y-0.5 min-w-0">
              <div className="flex items-center justify-between gap-2 min-w-0">
                <span className="inline-flex items-center gap-1 font-medium min-w-0 truncate">
                  {t.status === "running" ? (
                    <Loader2 size={10} className="animate-spin shrink-0" style={{ color: "var(--accent-gold)" }} />
                  ) : (
                    <CheckCircle2 size={10} className="shrink-0" style={{ color: "#2F6F4E" }} />
                  )}
                  <span className="truncate">{t.tool_name}</span>
                </span>
                {t.duration_seconds != null ? (
                  <span className="shrink-0" style={{ color: "var(--text-muted)" }}>
                    {t.duration_seconds.toFixed(2)}s
                  </span>
                ) : null}
              </div>
              {t.args_preview ? (
                <div className="truncate pl-3.5 text-[10px]" style={{ color: "var(--text-muted)" }}>
                  入参：{t.args_preview}
                </div>
              ) : null}
              {t.output_preview ? (
                <div className="line-clamp-2 pl-3.5 text-[10px] break-words" style={{ color: "var(--text-secondary)" }}>
                  结果：{t.output_preview}
                </div>
              ) : null}
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}

function citationTarget(ref?: QaMessage["citations"][number], ctx?: ContextManifest | null): CitationTarget | undefined {
  const phrase = ref?.requested_quote ?? ref?.phrase;
  const meta = ref && ctx?.ocr_sources?.[ref.page_num];
  const revision = meta?.revision ?? ctx?.ocr_revision;
  if ((ref?.tier === "ocr" || ref?.tier === "reviewed") && phrase && revision) {
    return { phrase, ocrRevision: revision, quality: meta?.quality, unverified: !ref.phrase };
  }
  return ref && phrase ? { phrase, segments: ref.segments, unverified: !ref.verified } : undefined;
}

function MessageBubble({
  msg,
  onJumpPage,
}: {
  msg: QaMessage;
  onJumpPage: (
    pg: number,
    bbox?: number[] | null,
    citation?: CitationTarget,
    sourceEl?: HTMLElement | null,
    targetEditionId?: string
  ) => void;
}) {
  const [showCitations, setShowCitations] = useState(false);
  const many = msg.citations.length > 3;
  const unverified = msg.citations.filter(c => !c.verified).length;
  if (msg.role === "user") {
    return (
      <div className="space-y-1 min-w-0">
        {msg.selection ? (
          <div
            className="text-[11px] border-l-2 pl-2 italic break-words"
            style={{ borderLeftColor: "var(--accent-gold)", color: "var(--text-secondary)" }}
          >
            {msg.ocr_revision && "OCR · "}[p.{msg.selection.page_num}] “{msg.selection.selected_text}”
          </div>
        ) : null}
        <div
          className="qa-question border px-3 py-2 rounded-[2px] break-words"
          style={{
            borderColor: "var(--border-hairline)",
            backgroundColor: "var(--bg-surface)",
          }}
        >
          {msg.content}
        </div>
      </div>
    );
  }

  const hasTrace =
    (msg.tool_traces && msg.tool_traces.length > 0) ||
    (msg.thinking_tokens ?? 0) > 0 ||
    msg.mode === "agent";

  return (
    <div
      className="border-l-2 pl-3 py-0.5 space-y-2 min-w-0"
      style={{ borderLeftColor: "var(--accent-gold)" }}
    >
      {msg.provider && msg.model && (
        <div className="text-[10.5px] font-index break-words" data-answer-model={msg.model} style={{ color: "var(--text-muted)" }}>
          {msg.context_manifest?.book_ocr ? "全书检索 · " : msg.context_manifest?.ocr_sources?.[msg.context_manifest.focus_page]?.quality === "reviewed"
            ? "人工校订 · " : msg.context_manifest?.ocr_revision && "OCR 转写 · 待核对 · "}{formatProviderShort(msg.provider as ProviderKind)} · {msg.model}
        </div>
      )}
      {hasTrace ? (
        <HarnessTracePanel
          toolTraces={msg.tool_traces ?? []}
          thinkingTokens={msg.thinking_tokens ?? 0}
          cacheReadTokens={msg.usage?.cache_read_tokens}
        />
      ) : null}
      <PageSources.Provider value={msg.context_manifest?.ocr_sources}>
      <ScholarlyMarkdown
        variant="qa"
        content={msg.content}
        onJumpPage={(pg, quote, sourceEl, editionLabel) => {
          const refs = editionLabel
            ? msg.citations.filter(
                (c) =>
                  c.edition_short_label?.toLowerCase() === editionLabel.toLowerCase() &&
                  (c.printed_page_label === String(pg) || c.page_num === pg)
              )
            : msg.citations.filter((c) => c.page_num === pg && !c.edition_short_label);
          const candidateRefs = editionLabel
            ? refs
            : refs.length
              ? refs
              : msg.citations.filter((c) => c.page_num === pg && !c.edition_id);
          const hit =
            candidateRefs.find((c) => (c.requested_quote ?? c.phrase ?? undefined) === quote) ??
            candidateRefs[0];
          if (editionLabel && !hit) {
            return;
          }
          const targetPage = hit?.page_num ?? pg;
          const targetEdition = hit?.edition_id ?? msg.context_manifest?.active_edition_id ?? undefined;
          onJumpPage(
            targetPage,
            hit?.bbox,
            citationTarget(hit, msg.context_manifest),
            sourceEl,
            targetEdition
          );
        }}
      />
      </PageSources.Provider>
      {msg.citations.length > 0 ? (
        <div className="flex flex-wrap items-center gap-1">
          {many ? <button type="button" aria-expanded={showCitations}
            onClick={() => setShowCitations(!showCitations)} className="text-[11px] w-full text-left cursor-pointer"
            style={{ color: unverified ? "var(--accent-vermilion)" : "var(--text-secondary)" }}>
            {showCitations ? "▾" : "▸"} 引文定位 · {msg.citations.length} 处
            {unverified > 0 && " · " + unverified + " 处未核实"}
          </button> : <span className="text-[11px]" style={{ color: "var(--text-secondary)" }}>页码定位</span>}
          {(!many || showCitations) && msg.citations.map((c, i) => (
            <button
              key={i}
              type="button"
              title={c.requested_quote ?? c.phrase ?? c.snippet}
              data-qa-phrase={c.requested_quote ?? c.phrase}
              onClick={(e) =>
                onJumpPage(
                  c.page_num,
                  c.bbox,
                  citationTarget(c, msg.context_manifest),
                  e.currentTarget,
                  c.edition_id ?? msg.context_manifest?.active_edition_id ?? undefined
                )
              }
              className="font-index text-[10.5px] border px-1.5 py-0.5 rounded-[2px] cursor-pointer"
              style={{
                borderColor: c.verified ? "var(--accent-vermilion)" : "var(--border-hairline)",
                color: c.verified ? "var(--accent-vermilion)" : "var(--text-muted)",
                backgroundColor: c.verified ? "var(--accent-vermilion-soft)" : "transparent",
              }}
            >
              {c.edition_short_label ? `${c.edition_short_label} ` : ""}p.{c.printed_page_label ?? c.page_num}
              {c.segments && (!c.printed_page_label ? `–${c.page_num + 1}` : " 跨页")}
              {c.tier === "reviewed" ? (c.phrase ? " · 人工校订" : " · 校订仅页码") : c.tier === "ocr" ? (c.phrase ? " · OCR 待核对" : " · OCR 仅页码") : !c.verified && " · 未核实"}
              {c.phrase && msg.citations.some(other => other !== c && other.page_num === c.page_num && other.edition_id === c.edition_id)
                ? <span className="ml-1 inline-block max-w-32 truncate align-bottom">{c.phrase}</span>
                : null}
            </button>
          ))}
        </div>
      ) : null}
      {msg.context_manifest ? (
        <ContextManifestBar manifest={msg.context_manifest} />
      ) : null}
    </div>
  );
}

function ContextManifestBar({ manifest }: { manifest: ContextManifest }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="text-[11px] min-w-0" style={{ color: "var(--text-muted)" }}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="hover:underline cursor-pointer font-index"
      >
        {open ? "▾" : "▸"} 本次语境装配（~{manifest.estimated_input_tokens}/
        {manifest.budget_tokens} tok · {manifest.layers_summary.length} 层）
      </button>
      {open ? (
        <div
          className="mt-1 border p-2 space-y-0.5 font-index text-[10.5px] break-words"
          style={{
            borderColor: "var(--border-hairline)",
            backgroundColor: "var(--bg-surface)",
          }}
        >
          {manifest.reading_mode && <div>阅读方式 · {readingNames[manifest.reading_mode]}
            {manifest.mode_source && `（${readingSources[manifest.mode_source]}）`}</div>}
          {manifest.parallel_edition_label ? (
            <div>
              • 并行对照版本：{manifest.parallel_edition_label}
              {manifest.parallel_low_confidence ? "（含低置信对齐提醒）" : ""}
            </div>
          ) : null}
          {manifest.layers_summary.map((line, i) => (
            <div key={i}>• {line}</div>
          ))}
          {manifest.injected_terms.length > 0 ? (
            <div>• 术语命中：{manifest.injected_terms.join(", ")}</div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
