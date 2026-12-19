import { Check, ChevronDown, ChevronRight, RotateCcw, Settings2 } from "lucide-react";
import { createPortal } from "react-dom";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { SelectedQaModel } from "../../store/readerStore";
import type {
  AiRuntimeConfig,
  EffortLevel,
  HarnessCatalog,
  ModelPreset,
  ModelTarget,
  ProviderKind,
} from "../../types/bookpack";
import {
  checkModelReadiness,
  EFFORT_DESCRIPTIONS,
  EFFORT_LABELS,
  modelKey,
  modelLabel,
} from "./ReadingModels";

interface PickerEntry {
  key: string;
  provider: ProviderKind;
  model: string;
  label: string;
  group: "cli" | "api";
  efforts: EffortLevel[];
  defaultEffort: EffortLevel | null;
  ready: boolean;
  reason: string;
}

function defaultPopoverRect(triggerEl: HTMLElement | null) {
  const vw = typeof window !== "undefined" ? window.innerWidth : 1200;
  const vh = typeof window !== "undefined" ? window.innerHeight : 800;
  const width = Math.min(416, Math.max(296, vw - 16));
  const estHeight = Math.min(368, vh - 24);
  if (!triggerEl) {
    return {
      left: Math.max(8, vw - width - 16),
      top: Math.max(8, vh - estHeight - 64),
      width,
      maxHeight: estHeight,
    };
  }
  const rect = triggerEl.getBoundingClientRect();
  const spaceAbove = rect.top - 12;
  const spaceBelow = vh - rect.bottom - 12;
  const openAbove = spaceAbove >= Math.min(300, estHeight) || spaceAbove >= spaceBelow;
  const maxHeight = Math.max(220, Math.min(388, openAbove ? spaceAbove : spaceBelow));
  const left = Math.max(8, Math.min(vw - width - 8, rect.right - width));
  const top = openAbove
    ? Math.max(8, rect.top - maxHeight - 6)
    : Math.min(vh - maxHeight - 8, rect.bottom + 6);
  return { left, top, width, maxHeight };
}

export function HarnessModelPicker({
  aiConfig,
  modelPresets,
  harnessCatalog,
  geminiConfigured,
  cliStatus,
  providerOverride,
  effectiveModel,
  selectedOverride,
  assignedModel,
  disabled,
  onSelect,
  onResetDefault,
  onSaveDefault,
  onOpenConnections,
}: {
  aiConfig: AiRuntimeConfig | null;
  modelPresets: ModelPreset[];
  harnessCatalog: HarnessCatalog;
  geminiConfigured: boolean;
  cliStatus: Record<string, boolean>;
  providerOverride: ProviderKind | null;
  effectiveModel: {
    provider: ProviderKind;
    model: string;
    effort: EffortLevel | null;
    ready: boolean;
    reason: string;
  };
  selectedOverride: SelectedQaModel | null;
  assignedModel?: ModelTarget;
  disabled?: boolean;
  onSelect: (next: SelectedQaModel) => void;
  onResetDefault: () => void;
  onSaveDefault?: (next: SelectedQaModel) => Promise<void> | void;
  onOpenConnections: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [savingDefault, setSavingDefault] = useState(false);
  const [focusedKey, setFocusedKey] = useState<string>(() =>
    modelKey({ provider: effectiveModel.provider, model: effectiveModel.model })
  );
  const [pos, setPos] = useState(() => defaultPopoverRect(null));
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);

  const entries = useMemo<PickerEntry[]>(() => {
    const out: PickerEntry[] = [];
    const seen = new Set<string>();

    const pushEntry = (
      target: ModelTarget,
      group: "cli" | "api",
      efforts: EffortLevel[] = [],
      defaultEffort: EffortLevel | null = null,
      customLabel?: string
    ) => {
      if (target.provider === "disabled" || !target.model.trim()) return;
      const k = modelKey(target);
      if (seen.has(k)) return;
      seen.add(k);
      const { ready, reason } = checkModelReadiness(
        target,
        aiConfig,
        geminiConfigured,
        cliStatus,
        providerOverride
      );
      out.push({
        key: k,
        provider: target.provider,
        model: target.model,
        label: customLabel || modelLabel(target),
        group,
        efforts,
        defaultEffort,
        ready,
        reason,
      });
    };

    // 1. Native CLI Harnesses first (matching Claude / Codex families)
    for (const prov of ["claude_cli", "codex_cli"] as const) {
      const prefix = prov === "claude_cli" ? "Claude" : "Codex";
      const list = harnessCatalog[prov] ?? [];
      for (const fam of list) {
        pushEntry(
          { provider: prov, model: fam.id },
          "cli",
          fam.efforts,
          fam.default_effort,
          `${prefix} · ${fam.label.replace(/^Claude\s+|^Codex\s+/i, "")}`
        );
      }
    }

    // 2. Current configured & preset API models
    if (aiConfig) {
      if (aiConfig.qa_provider !== "claude_cli" && aiConfig.qa_provider !== "codex_cli") {
        pushEntry({ provider: aiConfig.qa_provider, model: aiConfig.qa_model }, "api");
      }
      if (aiConfig.openai_model && aiConfig.openai_base_url) {
        pushEntry({ provider: "openai_compat", model: aiConfig.openai_model }, "api");
      }
      if (aiConfig.ollama_model) {
        pushEntry({ provider: "ollama", model: aiConfig.ollama_model }, "api");
      }
    }
    for (const preset of modelPresets) {
      if (preset.provider === "claude_cli" || preset.provider === "codex_cli") continue;
      pushEntry({ provider: preset.provider, model: preset.model }, "api");
    }

    return out;
  }, [aiConfig, cliStatus, geminiConfigured, harnessCatalog, modelPresets, providerOverride]);

  const cliEntries = useMemo(() => entries.filter((e) => e.group === "cli"), [entries]);
  const apiEntries = useMemo(() => entries.filter((e) => e.group === "api"), [entries]);

  const activeKey = modelKey({
    provider: effectiveModel.provider,
    model: effectiveModel.model,
  });

  useEffect(() => {
    if (open) {
      setFocusedKey(activeKey);
    }
  }, [open, activeKey]);

  useLayoutEffect(() => {
    if (!open) return;
    const syncPos = () => setPos(defaultPopoverRect(triggerRef.current));
    syncPos();
    window.addEventListener("resize", syncPos);
    window.addEventListener("scroll", syncPos, true);
    return () => {
      window.removeEventListener("resize", syncPos);
      window.removeEventListener("scroll", syncPos, true);
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const handlePointerDown = (e: PointerEvent) => {
      const target = e.target as Node | null;
      if (
        target &&
        !triggerRef.current?.contains(target) &&
        !popoverRef.current?.contains(target)
      ) {
        setOpen(false);
      }
    };
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        triggerRef.current?.focus();
      }
    };
    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [open]);

  const focusedEntry =
    entries.find((e) => e.key === focusedKey) ??
    entries.find((e) => e.key === activeKey) ??
    entries[0];

  const triggerEffortText =
    effectiveModel.effort && effectiveModel.effort !== "none"
      ? EFFORT_LABELS[effectiveModel.effort] ?? effectiveModel.effort
      : null;

  const isDefaultModel =
    !selectedOverride &&
    !assignedModel &&
    aiConfig?.qa_provider === effectiveModel.provider &&
    aiConfig?.qa_model === effectiveModel.model;

  const handleSaveAsDefault = async () => {
    if (!onSaveDefault || savingDefault || !effectiveModel.ready) return;
    setSavingDefault(true);
    try {
      await onSaveDefault({
        provider: effectiveModel.provider,
        model: effectiveModel.model,
        effort: effectiveModel.effort ?? undefined,
      });
      setOpen(false);
    } finally {
      setSavingDefault(false);
    }
  };

  return (
    <div className="qa-model-picker-wrap min-w-0">
      <button
        ref={triggerRef}
        type="button"
        data-harness-model-trigger="true"
        aria-expanded={open}
        aria-label="选择伴读与核查模型"
        disabled={disabled}
        onClick={() => setOpen((v) => !v)}
        className="harness-picker-trigger"
        title={
          effectiveModel.ready
            ? `当前模型：${modelLabel({
                provider: effectiveModel.provider,
                model: effectiveModel.model,
              })}${triggerEffortText ? `（推理强度：${triggerEffortText}）` : ""}`
            : `当前模型未就绪：${effectiveModel.reason}`
        }
      >
        <span
          className="harness-status-dot"
          data-ready={effectiveModel.ready ? "true" : "false"}
        />
        <span className="flex-1 min-w-0 text-left truncate font-medium">
          {providerOverride === "mock"
            ? "离线模拟"
            : modelLabel({
                provider: effectiveModel.provider,
                model: effectiveModel.model,
              })}
        </span>
        {triggerEffortText ? (
          <span className="harness-effort-badge">{triggerEffortText}</span>
        ) : null}
        {!effectiveModel.ready ? (
          <span className="harness-warn-badge">未就绪</span>
        ) : null}
        <ChevronDown
          size={13}
          className={`shrink-0 transition-transform ${open ? "rotate-180" : ""}`}
        />
      </button>

      {open &&
        createPortal(
          <div
            ref={popoverRef}
            data-harness-model-popover="true"
            role="dialog"
            aria-label="模型与推理强度选择"
            className="harness-picker-popover"
            style={{
              left: `${pos.left}px`,
              top: `${pos.top}px`,
              width: `${pos.width}px`,
              maxHeight: `${pos.maxHeight}px`,
            }}
          >
            <div className="harness-picker-columns">
              <div data-harness-model-list="true" className="harness-model-col">
                <div className="harness-col-title">CLI Harness</div>
                {cliEntries.map((item) => {
                  const isFocused = focusedEntry?.key === item.key;
                  const isCurrent = activeKey === item.key;
                  return (
                    <button
                      key={item.key}
                      type="button"
                      data-harness-model-item={`${item.provider}:${item.model}`}
                      data-focused={isFocused || undefined}
                      data-selected={isCurrent || undefined}
                      onClick={() => setFocusedKey(item.key)}
                      className="harness-model-row"
                    >
                      <span
                        className="harness-status-dot"
                        data-ready={item.ready ? "true" : "false"}
                      />
                      <span className="truncate flex-1 text-left">{item.label}</span>
                      {isCurrent ? (
                        <Check size={12} className="shrink-0 text-[var(--accent-gold)]" />
                      ) : null}
                      <ChevronRight size={12} className="shrink-0 opacity-60" />
                    </button>
                  );
                })}

                <div className="harness-col-title mt-2">云端与本地接口</div>
                {apiEntries.map((item) => {
                  const isFocused = focusedEntry?.key === item.key;
                  const isCurrent = activeKey === item.key;
                  return (
                    <button
                      key={item.key}
                      type="button"
                      data-harness-model-item={`${item.provider}:${item.model}`}
                      data-focused={isFocused || undefined}
                      data-selected={isCurrent || undefined}
                      onClick={() => {
                        setFocusedKey(item.key);
                        if (item.ready) {
                          onSelect({
                            provider: item.provider,
                            model: item.model,
                            effort: null,
                          });
                          setOpen(false);
                        }
                      }}
                      className="harness-model-row"
                    >
                      <span
                        className="harness-status-dot"
                        data-ready={item.ready ? "true" : "false"}
                      />
                      <span className="truncate flex-1 text-left">{item.label}</span>
                      {!item.ready ? (
                        <span className="text-[10px] text-[var(--accent-vermilion)] shrink-0">
                          待配
                        </span>
                      ) : isCurrent ? (
                        <Check size={12} className="shrink-0 text-[var(--accent-gold)]" />
                      ) : null}
                    </button>
                  );
                })}
              </div>

              <div data-harness-effort-pane="true" className="harness-effort-col">
                {focusedEntry ? (
                  focusedEntry.efforts.length > 0 ? (
                    <>
                      <div className="harness-col-title">
                        推理强度 · {focusedEntry.label}
                      </div>
                      {!focusedEntry.ready ? (
                        <p className="text-[11px] text-[var(--accent-vermilion)] px-1.5 py-1">
                          {focusedEntry.reason}
                        </p>
                      ) : null}
                      <div className="space-y-1">
                        {focusedEntry.efforts.map((eff) => {
                          const isEffortActive =
                            activeKey === focusedEntry.key &&
                            (effectiveModel.effort ?? focusedEntry.defaultEffort) === eff;
                          return (
                            <button
                              key={eff}
                              type="button"
                              data-harness-effort-option={eff}
                              disabled={!focusedEntry.ready}
                              data-selected={isEffortActive || undefined}
                              onClick={() => {
                                onSelect({
                                  provider: focusedEntry.provider,
                                  model: focusedEntry.model,
                                  effort: eff,
                                });
                                setOpen(false);
                              }}
                              className="harness-effort-row"
                            >
                              <div className="flex items-center justify-between gap-1.5">
                                <span className="font-medium">
                                  {EFFORT_LABELS[eff] ?? eff}
                                  <span className="ml-1 font-index text-[10px] opacity-65">
                                    {eff}
                                  </span>
                                </span>
                                {isEffortActive ? (
                                  <Check size={12} className="text-[var(--accent-gold)]" />
                                ) : null}
                              </div>
                              <div className="text-[10.5px] text-[var(--text-secondary)] leading-snug">
                                {EFFORT_DESCRIPTIONS[eff] ?? ""}
                              </div>
                            </button>
                          );
                        })}
                      </div>
                    </>
                  ) : (
                    <div className="space-y-2 text-[11px]">
                      <div className="harness-col-title">{focusedEntry.label}</div>
                      {focusedEntry.ready ? (
                        <>
                          <p className="text-[var(--text-secondary)] leading-relaxed">
                            该接口使用标准请求模式，无需单独调节推理强度。
                          </p>
                          <button
                            type="button"
                            onClick={() => {
                              onSelect({
                                provider: focusedEntry.provider,
                                model: focusedEntry.model,
                                effort: null,
                              });
                              setOpen(false);
                            }}
                            className="w-full px-2 py-1.5 rounded-sm border cursor-pointer text-center"
                            style={{
                              borderColor: "var(--accent-gold)",
                              backgroundColor: "var(--accent-gold-soft)",
                              color: "var(--accent-gold)",
                            }}
                          >
                            切换到此模型
                          </button>
                        </>
                      ) : (
                        <>
                          <p className="text-[var(--accent-vermilion)] leading-relaxed">
                            {focusedEntry.reason}
                          </p>
                          <button
                            type="button"
                            onClick={() => {
                              setOpen(false);
                              onOpenConnections();
                            }}
                            className="w-full px-2.5 py-1.5 rounded-lg border cursor-pointer text-center font-medium transition-colors hover:bg-[var(--bg-hover)]"
                            style={{
                              borderColor: "var(--border-subtle)",
                              backgroundColor: "var(--bg-elevated)",
                              color: "var(--text-primary)",
                              boxShadow: "var(--shadow-card)",
                            }}
                          >
                            前往连接设置填写
                          </button>
                        </>
                      )}
                    </div>
                  )
                ) : null}
              </div>
            </div>

            <div className="harness-picker-footer">
              <button
                type="button"
                onClick={() => {
                  setOpen(false);
                  onOpenConnections();
                }}
                className="inline-flex items-center gap-1 cursor-pointer text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
              >
                <Settings2 size={12} />
                连接设置
              </button>
              <div className="flex items-center gap-2 ml-auto">
                {selectedOverride ? (
                  <button
                    type="button"
                    onClick={() => {
                      onResetDefault();
                      setOpen(false);
                    }}
                    className="inline-flex items-center gap-1 cursor-pointer text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                  >
                    <RotateCcw size={11} />
                    恢复默认
                  </button>
                ) : null}
                {onSaveDefault && effectiveModel.ready && !isDefaultModel ? (
                  <button
                    type="button"
                    disabled={savingDefault}
                    onClick={() => void handleSaveAsDefault()}
                    className="px-2 py-0.5 rounded-[2px] border cursor-pointer disabled:opacity-50"
                    style={{
                      borderColor: "var(--accent-gold)",
                      backgroundColor: "var(--accent-gold-soft)",
                      color: "var(--accent-gold)",
                    }}
                  >
                    {savingDefault ? "保存中…" : "设为默认"}
                  </button>
                ) : null}
              </div>
            </div>
          </div>,
          document.body
        )}
    </div>
  );
}
