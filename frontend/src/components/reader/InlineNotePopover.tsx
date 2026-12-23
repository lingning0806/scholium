import { Maximize2, Trash2, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "../../api/client";
import { useReaderStore } from "../../store/readerStore";
import type { HighlightItem, SelectionContext, StudyNote } from "../../types/bookpack";
import { useImeCompositionGuard } from "../../utils/ime";
import { registerNoteFlusher } from "../../utils/noteFlushRegistry";
import type { StudyDraftPrefill } from "./StudyTools";

export interface InlineNoteAnchor {
  x: number;
  y: number;
  below: boolean;
  width: number;
}

export function anchorNotePopover(rect: DOMRect, estimatedHeight = 290): InlineNoteAnchor {
  const width = Math.min(352, window.innerWidth - 24);
  const x = Math.max(
    width / 2 + 12,
    Math.min(window.innerWidth - width / 2 - 12, rect.left + rect.width / 2)
  );
  const spaceAbove = rect.top - 56;
  const spaceBelow = window.innerHeight - rect.bottom - 16;
  const below = spaceAbove < estimatedHeight && spaceBelow >= spaceAbove;
  const y = below
    ? Math.min(window.innerHeight - 24, rect.bottom + 8)
    : Math.max(56, rect.top - 8);
  return { x, y, below, width };
}

const NOTE_KINDS: StudyNote["kind"][] = ["解释", "疑问", "反例", "假说", "待核查", "摘录"];

const COLOR_OPTIONS: { value: HighlightItem["color"]; label: string; dot: string }[] = [
  { value: "gold", label: "暖金高亮", dot: "#b28735" },
  { value: "vermilion", label: "朱砂高亮", dot: "#9e3e2d" },
  { value: "slate", label: "黛青高亮", dot: "#43566d" },
];

const IS_MAC = typeof navigator !== "undefined" && /Mac|iPhone|iPad/i.test(navigator.platform || navigator.userAgent);
const SUBMIT_HINT = IS_MAC ? "⌘↵ 保存" : "Ctrl+↵ 保存";

type InlineNotePopoverProps =
  | {
      mode: "create";
      bookId: string;
      anchor: InlineNoteAnchor;
      selection: SelectionContext;
      pageLabel?: string;
      onClose: () => void;
      onExpandToModal?: (draft: StudyDraftPrefill) => void;
      onDirtyChange?: (dirty: boolean) => void;
    }
  | {
      mode: "inspect";
      bookId: string;
      anchor: InlineNoteAnchor;
      highlight: HighlightItem;
      pageLabel?: string;
      onClose: () => void;
      onDirtyChange?: (dirty: boolean) => void;
    };

export function InlineNotePopover(props: InlineNotePopoverProps) {
  const { bookId, anchor, pageLabel, onClose, onDirtyChange } = props;
  const { activeEditionId, refreshHighlights } = useReaderStore();

  const isCreate = props.mode === "create";
  const inspectHl = props.mode === "inspect" ? props.highlight : null;

  const [editing, setEditing] = useState(isCreate);
  const [draft, setDraft] = useState(() => (inspectHl ? inspectHl.note : ""));
  const [quickNote, setQuickNote] = useState("");
  const [color, setColor] = useState<HighlightItem["color"]>(() => inspectHl?.color ?? "gold");
  const [kind, setKind] = useState<StudyNote["kind"] | null>(() =>
    inspectHl?.study?.kind && inspectHl.study.kind !== "译文" ? inspectHl.study.kind : null
  );
  const [locator, setLocator] = useState(() => inspectHl?.study?.locator ?? "");
  const [showLocator, setShowLocator] = useState(() => Boolean(inspectHl?.study?.locator));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [confirmDiscard, setConfirmDiscard] = useState(false);

  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const quickRef = useRef<HTMLTextAreaElement>(null);
  const savingRef = useRef(false);
  const ime = useImeCompositionGuard();
  savingRef.current = saving;

  useEffect(() => {
    if (props.mode === "inspect" && !editing) {
      setColor(props.highlight.color);
      setDraft(props.highlight.note);
      setLocator(props.highlight.study?.locator ?? "");
      setShowLocator(Boolean(props.highlight.study?.locator));
      setKind(
        props.highlight.study?.kind && props.highlight.study.kind !== "译文"
          ? props.highlight.study.kind
          : null
      );
    }
  }, [props.mode, inspectHl, editing]);

  const initialKind = inspectHl?.study?.kind && inspectHl.study.kind !== "译文" ? inspectHl.study.kind : null;
  const initialLocator = inspectHl?.study?.locator ?? "";
  const isDirty = isCreate
    ? Boolean(draft.trim() || locator.trim())
    : editing
    ? draft.trim() !== (inspectHl?.note ?? "") ||
      kind !== initialKind ||
      locator.trim() !== initialLocator
    : Boolean(quickNote.trim());

  useEffect(() => {
    onDirtyChange?.(isDirty);
    return () => onDirtyChange?.(false);
  }, [isDirty, onDirtyChange]);

  useEffect(() => {
    if (isCreate || editing) {
      requestAnimationFrame(() => textareaRef.current?.focus({ preventScroll: true }));
    } else if (inspectHl && !inspectHl.note) {
      requestAnimationFrame(() => quickRef.current?.focus({ preventScroll: true }));
    }
  }, [isCreate, editing, inspectHl?.highlight_id, inspectHl?.note]);

  const attemptClose = () => {
    if (saving) return;
    if (!isDirty || confirmDiscard) {
      onClose();
    } else {
      setConfirmDiscard(true);
    }
  };

  useEffect(() => {
    const onPointerDown = (e: PointerEvent) => {
      if (e.target instanceof Element) {
        if (e.target.closest("[data-inline-note-popover='true']")) return;
        const hitMark = e.target.closest<HTMLElement>("[data-highlight-id]");
        if (!isDirty && inspectHl && hitMark?.dataset.highlightId === inspectHl.highlight_id) return;
      }
      attemptClose();
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      if (ime.isComposingOrRecent(e)) return;
      e.preventDefault();
      e.stopPropagation();
      attemptClose();
    };
    document.addEventListener("pointerdown", onPointerDown, true);
    document.addEventListener("keydown", onKeyDown, true);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown, true);
      document.removeEventListener("keydown", onKeyDown, true);
    };
  });

  async function handleCreateSave() {
    if (saving || props.mode !== "create") return;
    const cleaned = draft.trim();
    if (!cleaned && kind && kind !== "摘录") {
      setError("请输入想法，或点「摘录」保存纯高亮。");
      return;
    }
    setSaving(true);
    setError("");
    try {
      const resolvedKind: StudyNote["kind"] = kind ?? (cleaned ? "解释" : "摘录");
      await api.addHighlight(bookId, {
        doc_slot: props.selection.doc_slot,
        edition_id:
          props.selection.edition_id ??
          (activeEditionId !== "primary" ? activeEditionId : undefined),
        block_id: props.selection.block_id ?? undefined,
        segment_id: props.selection.segment_id ?? undefined,
        page_num: props.selection.page_num,
        text: props.selection.selected_text,
        rects: props.selection.rects,
        ocr_revision: props.selection.ocr_revision,
        note: cleaned,
        color,
        study: {
          kind: resolvedKind,
          locator: locator.trim().slice(0, 160),
          page_label: (pageLabel || "").slice(0, 160),
          translation: "",
          translated_by: "",
          target: "",
        },
      });
      await refreshHighlights(bookId);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存失败，请重试。");
    } finally {
      setSaving(false);
    }
  }

  async function handleEditSave() {
    if (saving || props.mode !== "inspect") return;
    const hl = props.highlight;
    const cleaned = draft.trim();
    if (!cleaned && !hl.text.trim()) {
      setError("页批注内容不能为空。");
      return;
    }
    setSaving(true);
    setError("");
    try {
      const resolvedKind: StudyNote["kind"] | undefined =
        hl.study?.kind === "译文" ? undefined : kind ?? (cleaned ? "解释" : "摘录");
      await api.reviseNote(bookId, hl, cleaned, {
        color,
        ...(resolvedKind ? { kind: resolvedKind } : {}),
        locator: locator.trim().slice(0, 160),
      });
      await refreshHighlights(bookId);
      setEditing(false);
      setConfirmDiscard(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "修改失败，请重试。");
    } finally {
      setSaving(false);
    }
  }

  async function handleQuickAppendSave() {
    if (saving || props.mode !== "inspect") return;
    const cleaned = quickNote.trim();
    if (!cleaned) return;
    setSaving(true);
    setError("");
    try {
      await api.reviseNote(bookId, props.highlight, cleaned, {
        color,
        kind: props.highlight.study?.kind && props.highlight.study.kind !== "译文"
          ? props.highlight.study.kind
          : "解释",
      });
      setQuickNote("");
      await refreshHighlights(bookId);
      setConfirmDiscard(false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存失败，请重试。");
    } finally {
      setSaving(false);
    }
  }

  async function handleColorSwitch(nextColor: HighlightItem["color"]) {
    setColor(nextColor);
    if (props.mode !== "inspect" || editing || saving) return;
    if (nextColor === props.highlight.color) return;
    setSaving(true);
    setError("");
    try {
      await api.reviseNote(bookId, props.highlight, props.highlight.note, { color: nextColor });
      await refreshHighlights(bookId);
    } catch (err) {
      setColor(props.highlight.color);
      setError(err instanceof Error ? err.message : "换色失败，请重试。");
    } finally {
      setSaving(false);
    }
  }

  async function handleDelete() {
    if (saving || props.mode !== "inspect") return;
    setSaving(true);
    setError("");
    try {
      await api.deleteHighlight(bookId, props.highlight.highlight_id);
      await refreshHighlights(bookId);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "删除失败，请重试。");
    } finally {
      setSaving(false);
    }
  }

  const flushRef = useRef<() => Promise<boolean>>(async () => false);
  flushRef.current = async () => {
    if (savingRef.current) return false;
    if (props.mode === "create") {
      if (!draft.trim()) return false;
      await handleCreateSave();
      return true;
    }
    if (editing) {
      const cleaned = draft.trim();
      const changed =
        cleaned !== (props.highlight.note ?? "") ||
        kind !== initialKind ||
        locator.trim() !== initialLocator;
      if (!changed || (!cleaned && !props.highlight.text.trim())) return false;
      await handleEditSave();
      return true;
    }
    if (quickNote.trim()) {
      await handleQuickAppendSave();
      return true;
    }
    return false;
  };

  useEffect(() => registerNoteFlusher(() => flushRef.current()), []);

  const handleShortcut = (e: React.KeyboardEvent, action: () => void) => {
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && !ime.isComposingOrRecent(e)) {
      e.preventDefault();
      e.stopPropagation();
      action();
    }
  };

  const categoryLabel = inspectHl
    ? inspectHl.study?.kind || (inspectHl.note ? "批注" : "高亮")
    : "批注";
  const quoteText = isCreate ? props.selection.selected_text : inspectHl?.text ?? "";

  return (
    <div
      data-inline-note-popover="true"
      role="dialog"
      aria-label="批注卡片"
      className={
        "fixed z-50 -translate-x-1/2 rounded-[2px] border p-3 shadow-md text-xs space-y-2 " +
        (anchor.below ? "" : "-translate-y-full")
      }
      style={{
        left: anchor.x,
        top: anchor.y,
        width: anchor.width,
        borderColor: "var(--border-heavy)",
        backgroundColor: "var(--bg-elevated)",
        color: "var(--text-primary)",
      }}
    >
      {/* 顶栏 */}
      <div className="flex items-center justify-between gap-2 border-b pb-1.5 border-[var(--border-hairline)]">
        <div className="flex items-center gap-1.5 min-w-0">
          {isCreate ? (
            <span className="font-index font-medium text-[11px]" style={{ color: "var(--accent-gold)" }}>
              p.{props.selection.page_num} · 随手记
            </span>
          ) : (
            <>
              <span
                className="px-1.5 py-0.5 text-[10.5px] rounded-[2px] bg-[var(--bg-surface)] font-medium shrink-0"
                style={{ color: "var(--accent-vermilion)" }}
              >
                {categoryLabel}
              </span>
              {inspectHl?.study?.locator ? (
                <span className="font-index text-[10.5px] truncate text-[var(--text-secondary)]">
                  {inspectHl.study.locator}
                </span>
              ) : (
                <span className="font-index text-[10.5px] text-[var(--text-muted)]">
                  p.{inspectHl?.page_num}
                </span>
              )}
            </>
          )}
        </div>

        <div className="flex items-center gap-1.5 shrink-0">
          {/* 色点切换 */}
          <div className="flex items-center gap-1 mr-1" role="group" aria-label="高亮色标">
            {COLOR_OPTIONS.map((opt) => {
              const active = color === opt.value;
              return (
                <button
                  key={opt.value}
                  type="button"
                  aria-label={opt.label}
                  aria-pressed={active}
                  disabled={saving}
                  onClick={() => void handleColorSwitch(opt.value)}
                  className="w-3 h-3 rounded-full cursor-pointer transition-transform"
                  style={{
                    backgroundColor: opt.dot,
                    boxShadow: active ? "0 0 0 1.5px var(--bg-elevated), 0 0 0 3px var(--text-primary)" : "none",
                    opacity: active ? 1 : 0.55,
                  }}
                />
              );
            })}
          </div>

          {isCreate && props.onExpandToModal ? (
            <button
              type="button"
              title="在完整研读弹窗中展开长写"
              aria-label="展开长写"
              disabled={saving}
              onClick={() =>
                props.onExpandToModal?.({
                  note: draft,
                  kind: kind ?? (draft.trim() ? "解释" : "摘录"),
                  locator: locator.trim(),
                })
              }
              className="p-0.5 text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
            >
              <Maximize2 size={12} />
            </button>
          ) : null}

          {!isCreate && !editing ? (
            <>
              <button
                type="button"
                disabled={saving}
                onClick={() => {
                  setDraft(inspectHl?.note ?? "");
                  setLocator(inspectHl?.study?.locator ?? "");
                  setShowLocator(Boolean(inspectHl?.study?.locator));
                  setKind(
                    inspectHl?.study?.kind && inspectHl.study.kind !== "译文"
                      ? inspectHl.study.kind
                      : null
                  );
                  setConfirmDelete(false);
                  setConfirmDiscard(false);
                  setError("");
                  setEditing(true);
                }}
                className="px-1.5 py-0.5 text-[11px] rounded-[2px] border border-[var(--border-hairline)] hover:bg-[var(--bg-surface)] cursor-pointer"
              >
                编辑
              </button>
              {confirmDelete ? (
                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    disabled={saving}
                    onClick={() => void handleDelete()}
                    className="px-1.5 py-0.5 text-[10.5px] rounded-[2px] cursor-pointer text-[var(--bg-canvas)]"
                    style={{ backgroundColor: "var(--accent-vermilion)" }}
                  >
                    确认删除
                  </button>
                  <button
                    type="button"
                    disabled={saving}
                    onClick={() => setConfirmDelete(false)}
                    className="px-1 py-0.5 text-[10.5px] text-[var(--text-secondary)] cursor-pointer"
                  >
                    取消
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  aria-label="删除高亮与笔记"
                  title="删除"
                  disabled={saving}
                  onClick={() => setConfirmDelete(true)}
                  className="p-0.5 text-[var(--text-secondary)] hover:text-[var(--accent-vermilion)] cursor-pointer"
                >
                  <Trash2 size={12} />
                </button>
              )}
            </>
          ) : null}

          <button
            type="button"
            aria-label="关闭批注卡片"
            onClick={attemptClose}
            className="cursor-pointer p-0.5 text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
          >
            <X size={13} />
          </button>
        </div>
      </div>

      {/* 选段摘录预览 */}
      {quoteText ? (
        <blockquote className="border-l-2 border-[var(--accent-gold)] pl-2 text-[11.5px] text-[var(--text-secondary)] line-clamp-2 break-words">
          {quoteText}
        </blockquote>
      ) : null}

      {/* 新建 / 编辑态 */}
      {isCreate || editing ? (
        <div className="space-y-2">
          <textarea
            ref={textareaRef}
            aria-label={isCreate ? "我的判断" : "修订笔记"}
            rows={3}
            disabled={saving}
            placeholder={isCreate ? "随手记一句想法、疑问或反例…" : "修订批注内容…"}
            value={draft}
            onChange={(e) => {
              setDraft(e.target.value);
              setConfirmDiscard(false);
              setError("");
            }}
            onCompositionStart={ime.onCompositionStart}
            onCompositionEnd={ime.onCompositionEnd}
            onKeyDown={(e) => handleShortcut(e, () => void (isCreate ? handleCreateSave() : handleEditSave()))}
            className="w-full rounded-[2px] border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-2 py-1.5 text-xs leading-relaxed resize-y focus:outline-none focus:border-[var(--accent-gold)]"
          />

          {/* 轻量类型胶囊 + 可选定位 */}
          <div className="flex flex-wrap items-center gap-1">
            {NOTE_KINDS.map((k) => {
              const active = kind === k;
              return (
                <button
                  key={k}
                  type="button"
                  aria-pressed={active}
                  disabled={saving}
                  onClick={() => {
                    setKind(active ? null : k);
                    setError("");
                  }}
                  className="px-1.5 py-0.5 text-[10.5px] rounded-[2px] border cursor-pointer"
                  style={{
                    borderColor: active ? "var(--accent-gold)" : "var(--border-hairline)",
                    backgroundColor: active ? "var(--accent-gold-soft)" : "var(--bg-canvas)",
                    color: active ? "var(--text-primary)" : "var(--text-secondary)",
                    fontWeight: active ? 600 : 400,
                  }}
                >
                  {k}
                </button>
              );
            })}
            <button
              type="button"
              onClick={() => setShowLocator((v) => !v)}
              className="ml-auto text-[10.5px] underline cursor-pointer text-[var(--text-secondary)]"
            >
              {showLocator ? "收起页码" : "+ 标页码"}
            </button>
          </div>

          {showLocator ? (
            <input
              type="text"
              aria-label="原书定位"
              maxLength={160}
              disabled={saving}
              placeholder="原书页码或标准编号（选填，如 A51 / B75）"
              value={locator}
              onChange={(e) => {
                setLocator(e.target.value);
                setConfirmDiscard(false);
              }}
              onCompositionStart={ime.onCompositionStart}
              onCompositionEnd={ime.onCompositionEnd}
              className="w-full rounded-[2px] border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-2 py-1 text-[11.5px] focus:outline-none focus:border-[var(--accent-gold)]"
            />
          ) : null}

          {error ? <p role="alert" className="text-[11px] text-[var(--accent-vermilion)]">{error}</p> : null}

          <div className="flex items-center justify-between gap-2 pt-1">
            {confirmDiscard ? (
              <div className="flex items-center gap-2 text-[11px] text-[var(--accent-vermilion)]">
                <span>有未保存内容，再按 Esc 放弃</span>
                <button type="button" className="underline cursor-pointer" onClick={onClose}>
                  放弃
                </button>
              </div>
            ) : (
              <span className="font-index text-[10.5px] text-[var(--text-muted)]">{SUBMIT_HINT}</span>
            )}
            <div className="flex items-center gap-1.5 ml-auto">
              {!isCreate ? (
                <button
                  type="button"
                  disabled={saving}
                  onClick={() => {
                    setEditing(false);
                    setConfirmDiscard(false);
                    setError("");
                  }}
                  className="px-2 py-1 text-[11px] rounded-[2px] border border-[var(--border-hairline)] cursor-pointer"
                >
                  取消
                </button>
              ) : null}
              <button
                type="button"
                disabled={saving}
                onClick={() => void (isCreate ? handleCreateSave() : handleEditSave())}
                className="px-2.5 py-1 text-[11px] rounded-[2px] cursor-pointer disabled:opacity-50"
                style={{ backgroundColor: "var(--border-heavy)", color: "var(--bg-canvas)" }}
              >
                {saving ? "保存中…" : isCreate ? "保存" : "保存修改"}
              </button>
            </div>
          </div>
        </div>
      ) : (
        /* 查看态 */
        <div className="space-y-2">
          {inspectHl?.study?.translation ? (
            <div className="text-[11.5px] text-[var(--text-secondary)] max-h-24 overflow-y-auto whitespace-pre-wrap break-words bg-[var(--bg-surface)] px-2 py-1.5 rounded-[2px]">
              <span className="font-index text-[10px] mr-1">译文</span>
              {inspectHl.study.translation}
            </div>
          ) : null}

          {inspectHl?.note ? (
            <div className="max-h-44 overflow-y-auto leading-relaxed whitespace-pre-wrap break-words text-[var(--text-primary)]">
              {inspectHl.note}
            </div>
          ) : (
            <div className="space-y-1.5">
              <textarea
                ref={quickRef}
                aria-label="补写高亮笔记"
                rows={2}
                disabled={saving}
                placeholder="为这条高亮补写一句笔记…"
                value={quickNote}
                onChange={(e) => {
                  setQuickNote(e.target.value);
                  setConfirmDiscard(false);
                  setError("");
                }}
                onCompositionStart={ime.onCompositionStart}
                onCompositionEnd={ime.onCompositionEnd}
                onKeyDown={(e) => handleShortcut(e, () => void handleQuickAppendSave())}
                className="w-full rounded-[2px] border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-2 py-1.5 text-xs leading-relaxed resize-y focus:outline-none focus:border-[var(--accent-gold)]"
              />
              {confirmDiscard ? (
                <div className="flex items-center justify-between text-[11px] text-[var(--accent-vermilion)]">
                  <span>有未保存内容，再按 Esc 放弃</span>
                  <button type="button" className="underline cursor-pointer" onClick={onClose}>
                    放弃
                  </button>
                </div>
              ) : (
                <div className="flex items-center justify-between">
                  <span className="font-index text-[10.5px] text-[var(--text-muted)]">{SUBMIT_HINT}</span>
                  <button
                    type="button"
                    disabled={saving || !quickNote.trim()}
                    onClick={() => void handleQuickAppendSave()}
                    className="px-2.5 py-1 text-[11px] rounded-[2px] cursor-pointer disabled:opacity-45"
                    style={{ backgroundColor: "var(--border-heavy)", color: "var(--bg-canvas)" }}
                  >
                    {saving ? "保存中…" : "保存笔记"}
                  </button>
                </div>
              )}
            </div>
          )}

          {error ? <p role="alert" className="text-[11px] text-[var(--accent-vermilion)]">{error}</p> : null}
        </div>
      )}
    </div>
  );
}
