import { ChevronUp, Maximize2, MessageSquareText, Plus, Trash2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "../../api/client";
import { useReaderStore } from "../../store/readerStore";
import type { HighlightItem, SelectionContext, StudyNote } from "../../types/bookpack";
import { useImeCompositionGuard } from "../../utils/ime";
import { registerNoteFlusher } from "../../utils/noteFlushRegistry";
import type { StudyDraftPrefill } from "./StudyTools";

const NOTE_KINDS: StudyNote["kind"][] = ["解释", "疑问", "反例", "假说", "待核查", "摘录"];

const COLOR_OPTIONS: { value: HighlightItem["color"]; label: string; dot: string }[] = [
  { value: "gold", label: "暖金高亮", dot: "var(--accent-gold)" },
  { value: "vermilion", label: "朱砂高亮", dot: "var(--accent-vermilion)" },
  { value: "slate", label: "黛青高亮", dot: "var(--accent-slate)" },
];

const IS_MAC =
  typeof navigator !== "undefined" &&
  /Mac|iPhone|iPad/i.test(navigator.platform || navigator.userAgent);
const SUBMIT_HINT = IS_MAC ? "⌘↵ 保存" : "Ctrl+↵ 保存";

export interface ScholiaDraftContext {
  selection: SelectionContext | null;
}

interface ParagraphScholiaProps {
  bookId: string;
  pageNum: number;
  pageLabel?: string;
  editionId: string;
  blockId: string;
  segmentId?: string | null;
  items: HighlightItem[];
  composerOpen: boolean;
  composerContext: ScholiaDraftContext | null;
  onRequestAdd: () => void;
  onCloseComposer: () => void;
  onCollapse: () => void;
  onAskScholium: (hl: HighlightItem) => void;
  onExpandToModal?: (selection: SelectionContext, draft: StudyDraftPrefill) => void;
}

/**
 * Paragraph-level inline scholia (古籍疏注 / 段下夹批).
 * IMPORTANT DOM contract: intentionally uses only `<div>` and `<span>` (never `<p>`, `<blockquote>`,
 * or `<h2>`-`<h4>`) so document prose selectors in existing reflow regression tests stay pure.
 */
export function ParagraphScholia({
  bookId,
  pageNum,
  pageLabel,
  editionId,
  blockId,
  segmentId,
  items,
  composerOpen,
  composerContext,
  onRequestAdd,
  onCloseComposer,
  onCollapse,
  onAskScholium,
  onExpandToModal,
}: ParagraphScholiaProps) {
  const { refreshHighlights } = useReaderStore();
  const ime = useImeCompositionGuard();

  // Create composer state
  const [draft, setDraft] = useState("");
  const [draftColor, setDraftColor] = useState<HighlightItem["color"]>("gold");
  const [draftKind, setDraftKind] = useState<StudyNote["kind"] | null>(null);
  const [draftLocator, setDraftLocator] = useState("");
  const [showDraftLocator, setShowDraftLocator] = useState(false);
  const [confirmDiscardCreate, setConfirmDiscardCreate] = useState(false);
  const [createError, setCreateError] = useState("");
  const [createSaving, setCreateSaving] = useState(false);

  // Per-item edit / delete state
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editDraft, setEditDraft] = useState("");
  const [editColor, setEditColor] = useState<HighlightItem["color"]>("gold");
  const [editKind, setEditKind] = useState<StudyNote["kind"] | null>(null);
  const [editLocator, setEditLocator] = useState("");
  const [showEditLocator, setShowEditLocator] = useState(false);
  const [confirmDiscardEdit, setConfirmDiscardEdit] = useState(false);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [itemBusyId, setItemBusyId] = useState<string | null>(null);
  const [itemError, setItemError] = useState("");

  const createTextareaRef = useRef<HTMLTextAreaElement>(null);
  const editTextareaRef = useRef<HTMLTextAreaElement>(null);
  const createSavingRef = useRef(false);
  const editSavingRef = useRef(false);
  createSavingRef.current = createSaving;
  editSavingRef.current = itemBusyId !== null;

  useEffect(() => {
    if (composerOpen) {
      setDraft("");
      setDraftColor("gold");
      setDraftKind(null);
      setDraftLocator("");
      setShowDraftLocator(false);
      setConfirmDiscardCreate(false);
      setCreateError("");
      requestAnimationFrame(() => createTextareaRef.current?.focus({ preventScroll: true }));
    }
  }, [composerOpen, composerContext]);

  useEffect(() => {
    if (editingId) {
      requestAnimationFrame(() => editTextareaRef.current?.focus({ preventScroll: true }));
    }
  }, [editingId]);

  const activeSelection = composerContext?.selection ?? null;
  const hasSelectionText = Boolean(activeSelection?.selected_text?.trim());
  const createDirty = Boolean(draft.trim() || draftLocator.trim());

  const editingItem = editingId ? items.find((i) => i.highlight_id === editingId) ?? null : null;
  const initialEditKind =
    editingItem?.study?.kind && editingItem.study.kind !== "译文"
      ? editingItem.study.kind
      : null;
  const initialEditLocator = editingItem?.study?.locator ?? "";
  const editDirty = Boolean(
    editingItem &&
      (editDraft.trim() !== (editingItem.note ?? "") ||
        editKind !== initialEditKind ||
        editLocator.trim() !== initialEditLocator)
  );

  async function saveCreate(opts?: { silentOnEmpty?: boolean }): Promise<boolean> {
    if (createSavingRef.current) return false;
    const cleaned = draft.trim();
    if (!cleaned && (!hasSelectionText || (draftKind && draftKind !== "摘录"))) {
      if (!opts?.silentOnEmpty) {
        setCreateError(
          hasSelectionText ? "请输入夹批内容，或点「摘录」保存纯高亮。" : "整段夹批内容不能为空。"
        );
      }
      return false;
    }
    if (!cleaned && !hasSelectionText) return false;

    setCreateSaving(true);
    setCreateError("");
    try {
      const resolvedKind: StudyNote["kind"] = draftKind ?? (cleaned ? "解释" : "摘录");
      await api.addHighlight(bookId, {
        doc_slot: editionId === "companion" ? "companion" : "primary",
        edition_id: editionId !== "primary" ? editionId : undefined,
        block_id: blockId,
        segment_id: (activeSelection?.segment_id ?? segmentId) || undefined,
        page_num: activeSelection?.page_num ?? pageNum,
        text: activeSelection?.selected_text ?? "",
        rects: activeSelection?.rects ?? [],
        ocr_revision: activeSelection?.ocr_revision,
        note: cleaned,
        color: draftColor,
        study: {
          kind: resolvedKind,
          locator: draftLocator.trim().slice(0, 160),
          page_label: (pageLabel || "").slice(0, 160),
          translation: "",
          translated_by: "",
          target: "",
        },
      });
      await refreshHighlights(bookId);
      setDraft("");
      setDraftLocator("");
      setConfirmDiscardCreate(false);
      onCloseComposer();
      return true;
    } catch (err) {
      setCreateError(err instanceof Error ? err.message : "保存夹批失败，请重试。");
      return false;
    } finally {
      setCreateSaving(false);
    }
  }

  async function saveEdit(target: HighlightItem): Promise<boolean> {
    if (editSavingRef.current) return false;
    const cleaned = editDraft.trim();
    if (!cleaned && !target.text.trim()) {
      setItemError("整段夹批内容不能为空。");
      return false;
    }
    setItemBusyId(target.highlight_id);
    setItemError("");
    try {
      const resolvedKind: StudyNote["kind"] | undefined =
        target.study?.kind === "译文" ? undefined : editKind ?? (cleaned ? "解释" : "摘录");
      await api.reviseNote(bookId, target, cleaned, {
        color: editColor,
        ...(resolvedKind ? { kind: resolvedKind } : {}),
        locator: editLocator.trim().slice(0, 160),
      });
      await refreshHighlights(bookId);
      setEditingId(null);
      setConfirmDiscardEdit(false);
      return true;
    } catch (err) {
      setItemError(err instanceof Error ? err.message : "修订失败，请重试。");
      return false;
    } finally {
      setItemBusyId(null);
    }
  }

  async function switchItemColor(target: HighlightItem, nextColor: HighlightItem["color"]) {
    if (itemBusyId || nextColor === target.color) return;
    setItemBusyId(target.highlight_id);
    setItemError("");
    try {
      await api.reviseNote(bookId, target, target.note, { color: nextColor });
      await refreshHighlights(bookId);
    } catch (err) {
      setItemError(err instanceof Error ? err.message : "换色失败，请重试。");
    } finally {
      setItemBusyId(null);
    }
  }

  async function deleteItem(target: HighlightItem) {
    if (itemBusyId) return;
    setItemBusyId(target.highlight_id);
    setItemError("");
    try {
      await api.deleteHighlight(bookId, target.highlight_id);
      setConfirmDeleteId(null);
      if (editingId === target.highlight_id) setEditingId(null);
      await refreshHighlights(bookId);
    } catch (err) {
      setItemError(err instanceof Error ? err.message : "删除失败，请重试。");
    } finally {
      setItemBusyId(null);
    }
  }

  // Register automatic flush before QA sends
  const flushRef = useRef<() => Promise<boolean>>(async () => false);
  flushRef.current = async () => {
    let flushed = false;
    if (composerOpen && draft.trim()) {
      const ok = await saveCreate({ silentOnEmpty: true });
      if (ok) flushed = true;
    }
    if (editingItem && editDirty && (editDraft.trim() || editingItem.text.trim())) {
      const ok = await saveEdit(editingItem);
      if (ok) flushed = true;
    }
    return flushed;
  };
  useEffect(() => registerNoteFlusher(() => flushRef.current()), []);

  const attemptCloseCreate = () => {
    if (createSaving) return;
    if (!createDirty || confirmDiscardCreate) {
      setConfirmDiscardCreate(false);
      onCloseComposer();
    } else {
      setConfirmDiscardCreate(true);
    }
  };

  const attemptCancelEdit = () => {
    if (itemBusyId) return;
    if (!editDirty || confirmDiscardEdit) {
      setConfirmDiscardEdit(false);
      setEditingId(null);
      setItemError("");
    } else {
      setConfirmDiscardEdit(true);
    }
  };

  const handleCreateKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") {
      if (ime.isComposingOrRecent(e)) return;
      e.preventDefault();
      e.stopPropagation();
      attemptCloseCreate();
      return;
    }
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && !ime.isComposingOrRecent(e)) {
      e.preventDefault();
      e.stopPropagation();
      void saveCreate();
    }
  };

  const handleEditKeyDown = (e: React.KeyboardEvent, target: HighlightItem) => {
    if (e.key === "Escape") {
      if (ime.isComposingOrRecent(e)) return;
      e.preventDefault();
      e.stopPropagation();
      attemptCancelEdit();
      return;
    }
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && !ime.isComposingOrRecent(e)) {
      e.preventDefault();
      e.stopPropagation();
      void saveEdit(target);
    }
  };

  if (items.length === 0 && !composerOpen) return null;

  return (
    <div
      data-scholia-tray="true"
      data-scholia-controls="true"
      data-scholia-block-id={blockId}
      role="region"
      aria-label={items.length > 0 ? `第 ${pageNum} 页段下疏注（${items.length} 条）` : `第 ${pageNum} 页新建段下夹批`}
      className="reflow-scholia-tray"
    >
      {/* 顶条 */}
      <div className="reflow-scholia-header">
        <div className="flex items-center gap-2 min-w-0 font-index text-[11px]">
          <span style={{ color: "var(--accent-note)", fontWeight: 600 }}>
            {items.length > 0 ? `疏注 · ${items.length} 条` : `段下夹批 · p.${pageNum}`}
          </span>
          {!items.length && !hasSelectionText ? (
            <span className="truncate text-[var(--text-muted)]">针对整段书写</span>
          ) : null}
        </div>
        <div className="flex items-center gap-1.5 shrink-0 text-[11px]">
          {!composerOpen ? (
            <button
              type="button"
              onClick={onRequestAdd}
              className="inline-flex items-center gap-0.5 border px-1.5 py-0.5 rounded-[3px] cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
              style={{
                borderColor: "var(--border-subtle)",
                backgroundColor: "var(--bg-elevated)",
                color: "var(--accent-note)",
              }}
            >
              <Plus size={11} />
              追加夹批
            </button>
          ) : null}
          {items.length > 0 ? (
            <button
              type="button"
              onClick={onCollapse}
              className="inline-flex items-center gap-0.5 border px-1.5 py-0.5 rounded-[3px] cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
              style={{
                borderColor: "var(--border-subtle)",
                backgroundColor: "var(--bg-elevated)",
                color: "var(--text-secondary)",
              }}
            >
              <ChevronUp size={11} />
              收起
            </button>
          ) : null}
        </div>
      </div>

      {itemError ? (
        <div role="alert" className="text-[11px] mb-2" style={{ color: "var(--accent-vermilion)" }}>
          {itemError}
        </div>
      ) : null}

      {/* 已存夹批列表 */}
      {items.length > 0 ? (
        <div className="space-y-2">
          {items.map((hl) => {
            const isEditing = editingId === hl.highlight_id;
            const isConfirming = confirmDeleteId === hl.highlight_id;
            const busy = itemBusyId === hl.highlight_id;
            const kindLabel = hl.study?.kind || (hl.note ? "夹批" : "高亮");
            const colorHex =
              COLOR_OPTIONS.find((c) => c.value === hl.color)?.dot ?? "var(--accent-gold)";

            return (
              <div
                key={hl.highlight_id}
                data-scholia-item-id={hl.highlight_id}
                data-highlight-color={hl.color}
                className="reflow-scholia-item"
                style={{ borderLeftColor: colorHex }}
              >
                <div className="flex flex-wrap items-center justify-between gap-2 mb-1">
                  <div className="flex items-center gap-1.5 min-w-0 font-index text-[10.5px]">
                    <span
                      className="px-1.5 py-0.5 rounded-[2px] font-medium shrink-0"
                      style={{
                        backgroundColor: "var(--accent-note-soft)",
                        color: "var(--accent-note)",
                      }}
                    >
                      {kindLabel}
                    </span>
                    {hl.study?.locator ? (
                      <span className="truncate text-[var(--text-secondary)]">
                        {hl.study.locator}
                      </span>
                    ) : null}
                    {hl.ocr_revision ? (
                      <span className="text-[var(--text-muted)]">OCR</span>
                    ) : null}
                  </div>
                  <div className="flex items-center gap-1.5 shrink-0 text-[10.5px]">
                    <div className="flex items-center gap-1 mr-0.5" role="group" aria-label="高亮色标">
                      {COLOR_OPTIONS.map((opt) => {
                        const active = (isEditing ? editColor : hl.color) === opt.value;
                        return (
                          <button
                            key={opt.value}
                            type="button"
                            aria-label={opt.label}
                            aria-pressed={active}
                            disabled={busy}
                            onClick={() => {
                              if (isEditing) setEditColor(opt.value);
                              else void switchItemColor(hl, opt.value);
                            }}
                            className="w-2.5 h-2.5 rounded-full cursor-pointer transition-opacity hover:opacity-100"
                            style={{
                              backgroundColor: opt.dot,
                              boxShadow: active
                                ? "0 0 0 1.5px var(--bg-elevated), 0 0 0 2.5px var(--text-primary)"
                                : "0 0 0 1px var(--border-subtle)",
                              opacity: active ? 1 : 0.78,
                            }}
                          />
                        );
                      })}
                    </div>
                    {!isEditing ? (
                      <>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => onAskScholium(hl)}
                          className="reflow-scholia-action inline-flex items-center gap-0.5 px-1 py-0.5 rounded-[2px] cursor-pointer text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)]"
                          title="带着这条夹批向伴读提问"
                        >
                          <MessageSquareText size={10} />
                          追问
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => {
                            setEditingId(hl.highlight_id);
                            setEditDraft(hl.note);
                            setEditColor(hl.color);
                            setEditKind(
                              hl.study?.kind && hl.study.kind !== "译文" ? hl.study.kind : null
                            );
                            setEditLocator(hl.study?.locator ?? "");
                            setShowEditLocator(Boolean(hl.study?.locator));
                            setConfirmDiscardEdit(false);
                            setConfirmDeleteId(null);
                            setItemError("");
                          }}
                          className="reflow-scholia-action px-1 py-0.5 rounded-[2px] cursor-pointer text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)]"
                        >
                          编辑
                        </button>
                      </>
                    ) : null}
                    {isConfirming ? (
                      <>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void deleteItem(hl)}
                          className="px-1.5 py-0.5 rounded-[2px] cursor-pointer text-[var(--bg-canvas)]"
                          style={{ backgroundColor: "var(--accent-vermilion)" }}
                        >
                          确认删除
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => setConfirmDeleteId(null)}
                          className="px-1 py-0.5 cursor-pointer text-[var(--text-secondary)]"
                        >
                          取消
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        aria-label="删除夹批"
                        title="删除"
                        disabled={busy}
                        onClick={() => setConfirmDeleteId(hl.highlight_id)}
                        className="reflow-scholia-action reflow-scholia-action-danger p-0.5 cursor-pointer text-[var(--text-secondary)] hover:text-[var(--accent-vermilion)]"
                      >
                        <Trash2 size={11} />
                      </button>
                    )}
                  </div>
                </div>

                {hl.text.trim() ? (
                  <div
                    data-scholia-quote="true"
                    className="text-[11.5px] leading-snug line-clamp-2 break-words mb-1"
                    style={{ color: "var(--text-secondary)" }}
                  >
                    「{hl.text.trim()}」
                  </div>
                ) : null}

                {hl.study?.translation ? (
                  <div
                    className="text-[11.5px] leading-relaxed whitespace-pre-wrap break-words mb-1 px-2 py-1 rounded-[2px]"
                    style={{
                      backgroundColor: "var(--bg-elevated)",
                      color: "var(--text-secondary)",
                    }}
                  >
                    <span className="font-index text-[10px] mr-1">译文</span>
                    {hl.study.translation}
                  </div>
                ) : null}

                {isEditing ? (
                  <div className="space-y-1.5 pt-1" data-scholia-composer="true">
                    <textarea
                      ref={editTextareaRef}
                      aria-label="修订笔记"
                      rows={3}
                      disabled={busy}
                      value={editDraft}
                      onChange={(e) => {
                        setEditDraft(e.target.value);
                        setConfirmDiscardEdit(false);
                        setItemError("");
                      }}
                      onCompositionStart={ime.onCompositionStart}
                      onCompositionEnd={ime.onCompositionEnd}
                      onKeyDown={(e) => handleEditKeyDown(e, hl)}
                      className="w-full rounded-[3px] border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-2 py-1.5 text-xs leading-relaxed resize-y focus:outline-none focus:border-[var(--accent-note)]"
                    />
                    <div className="flex flex-wrap items-center gap-1">
                      {NOTE_KINDS.map((k) => {
                        const active = editKind === k;
                        return (
                          <button
                            key={k}
                            type="button"
                            aria-pressed={active}
                            disabled={busy}
                            onClick={() => {
                              setEditKind(active ? null : k);
                              setConfirmDiscardEdit(false);
                            }}
                            className="px-1.5 py-0.5 text-[10.5px] rounded-[2px] border cursor-pointer"
                            style={{
                              borderColor: active ? "var(--accent-note)" : "var(--border-hairline)",
                              backgroundColor: active ? "var(--accent-note-soft)" : "var(--bg-canvas)",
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
                        onClick={() => setShowEditLocator((v) => !v)}
                        className="ml-auto text-[10.5px] underline cursor-pointer text-[var(--text-secondary)]"
                      >
                        {showEditLocator ? "收起页码" : "+ 标页码"}
                      </button>
                    </div>
                    {showEditLocator ? (
                      <input
                        type="text"
                        aria-label="原书定位"
                        maxLength={160}
                        disabled={busy}
                        placeholder="原书页码或标准编号（选填，如 A51 / B75）"
                        value={editLocator}
                        onChange={(e) => {
                          setEditLocator(e.target.value);
                          setConfirmDiscardEdit(false);
                        }}
                        onCompositionStart={ime.onCompositionStart}
                        onCompositionEnd={ime.onCompositionEnd}
                        className="w-full rounded-[3px] border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-2 py-1 text-[11.5px] focus:outline-none focus:border-[var(--accent-note)]"
                      />
                    ) : null}
                    <div className="flex items-center justify-between gap-2">
                      {confirmDiscardEdit ? (
                        <div className="flex items-center gap-2 text-[11px] text-[var(--accent-vermilion)]">
                          <span>有未保存内容，再按 Esc 放弃</span>
                          <button
                            type="button"
                            className="underline cursor-pointer"
                            onClick={() => {
                              setConfirmDiscardEdit(false);
                              setEditingId(null);
                              setItemError("");
                            }}
                          >
                            放弃
                          </button>
                        </div>
                      ) : (
                        <span className="font-index text-[10.5px] text-[var(--text-muted)]">
                          {SUBMIT_HINT}
                        </span>
                      )}
                      <div className="flex items-center gap-1.5 ml-auto">
                        <button
                          type="button"
                          disabled={busy}
                          onClick={attemptCancelEdit}
                          className="px-2 py-0.5 text-[11px] rounded-[2px] border border-[var(--border-hairline)] cursor-pointer"
                        >
                          取消
                        </button>
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void saveEdit(hl)}
                          className="px-2.5 py-0.5 text-[11px] rounded-[2px] cursor-pointer disabled:opacity-50"
                          style={{ backgroundColor: "var(--border-heavy)", color: "var(--bg-canvas)" }}
                        >
                          {busy ? "保存中…" : "保存修改"}
                        </button>
                      </div>
                    </div>
                  </div>
                ) : hl.note ? (
                  <div
                    data-scholia-body="true"
                    className="text-[12.5px] leading-relaxed whitespace-pre-wrap break-words"
                    style={{ color: "var(--text-primary)" }}
                  >
                    {hl.note}
                  </div>
                ) : null}
              </div>
            );
          })}
        </div>
      ) : null}

      {/* 原地新建夹批编辑器 */}
      {composerOpen ? (
        <div
          data-scholia-composer="true"
          className={
            "space-y-2 " +
            (items.length > 0 ? "mt-2.5 pt-2.5 border-t border-dashed border-[var(--border-subtle)]" : "")
          }
        >
          {hasSelectionText ? (
            <div
              className="border-l-2 pl-2 text-[11.5px] line-clamp-2 break-words"
              style={{
                borderColor: COLOR_OPTIONS.find((c) => c.value === draftColor)?.dot ?? "var(--accent-gold)",
                color: "var(--text-secondary)",
              }}
            >
              {activeSelection?.selected_text}
            </div>
          ) : null}

          <textarea
            ref={createTextareaRef}
            aria-label="我的判断"
            rows={3}
            disabled={createSaving}
            placeholder={
              hasSelectionText
                ? "为这处选段写下段下夹批（想法、疑问或反例）…"
                : "为这一整段写下疏注或阅读判断…"
            }
            value={draft}
            onChange={(e) => {
              setDraft(e.target.value);
              setConfirmDiscardCreate(false);
              setCreateError("");
            }}
            onCompositionStart={ime.onCompositionStart}
            onCompositionEnd={ime.onCompositionEnd}
            onKeyDown={handleCreateKeyDown}
            className="w-full rounded-[3px] border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-2.5 py-1.5 text-xs leading-relaxed resize-y focus:outline-none focus:border-[var(--accent-note)]"
          />

          <div className="flex flex-wrap items-center gap-1">
            {NOTE_KINDS.map((k) => {
              const active = draftKind === k;
              return (
                <button
                  key={k}
                  type="button"
                  aria-pressed={active}
                  disabled={createSaving}
                  onClick={() => {
                    setDraftKind(active ? null : k);
                    setCreateError("");
                  }}
                  className="px-1.5 py-0.5 text-[10.5px] rounded-[2px] border cursor-pointer"
                  style={{
                    borderColor: active ? "var(--accent-note)" : "var(--border-hairline)",
                    backgroundColor: active ? "var(--accent-note-soft)" : "var(--bg-canvas)",
                    color: active ? "var(--text-primary)" : "var(--text-secondary)",
                    fontWeight: active ? 600 : 400,
                  }}
                >
                  {k}
                </button>
              );
            })}
            <div className="flex items-center gap-1 ml-1" role="group" aria-label="高亮色标">
              {COLOR_OPTIONS.map((opt) => {
                const active = draftColor === opt.value;
                return (
                  <button
                    key={opt.value}
                    type="button"
                    aria-label={opt.label}
                    aria-pressed={active}
                    disabled={createSaving}
                    onClick={() => setDraftColor(opt.value)}
                    className="w-2.5 h-2.5 rounded-full cursor-pointer transition-opacity hover:opacity-100"
                    style={{
                      backgroundColor: opt.dot,
                      boxShadow: active
                        ? "0 0 0 1.5px var(--bg-elevated), 0 0 0 2.5px var(--text-primary)"
                        : "0 0 0 1px var(--border-subtle)",
                      opacity: active ? 1 : 0.78,
                    }}
                  />
                );
              })}
            </div>
            <button
              type="button"
              onClick={() => setShowDraftLocator((v) => !v)}
              className="ml-auto text-[10.5px] underline cursor-pointer text-[var(--text-secondary)]"
            >
              {showDraftLocator ? "收起页码" : "+ 标页码"}
            </button>
            {activeSelection && onExpandToModal ? (
              <button
                type="button"
                title="在完整研读弹窗中展开长写"
                aria-label="展开长写"
                disabled={createSaving}
                onClick={() => {
                  const sel = activeSelection;
                  const prefill: StudyDraftPrefill = {
                    note: draft,
                    kind: draftKind ?? (draft.trim() ? "解释" : "摘录"),
                    locator: draftLocator.trim(),
                  };
                  onCloseComposer();
                  onExpandToModal(sel, prefill);
                }}
                className="p-0.5 text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
              >
                <Maximize2 size={11} />
              </button>
            ) : null}
          </div>

          {showDraftLocator ? (
            <input
              type="text"
              aria-label="原书定位"
              maxLength={160}
              disabled={createSaving}
              placeholder="原书页码或标准编号（选填，如 A51 / B75）"
              value={draftLocator}
              onChange={(e) => {
                setDraftLocator(e.target.value);
                setConfirmDiscardCreate(false);
              }}
              onCompositionStart={ime.onCompositionStart}
              onCompositionEnd={ime.onCompositionEnd}
              className="w-full rounded-[3px] border border-[var(--border-hairline)] bg-[var(--bg-canvas)] px-2 py-1 text-[11.5px] focus:outline-none focus:border-[var(--accent-note)]"
            />
          ) : null}

          {createError ? (
            <div role="alert" className="text-[11px]" style={{ color: "var(--accent-vermilion)" }}>
              {createError}
            </div>
          ) : null}

          <div className="flex items-center justify-between gap-2 pt-0.5">
            {confirmDiscardCreate ? (
              <div className="flex items-center gap-2 text-[11px] text-[var(--accent-vermilion)]">
                <span>有未保存内容，再按 Esc 放弃</span>
                <button
                  type="button"
                  className="underline cursor-pointer"
                  onClick={() => {
                    setConfirmDiscardCreate(false);
                    onCloseComposer();
                  }}
                >
                  放弃
                </button>
              </div>
            ) : (
              <span className="font-index text-[10.5px] text-[var(--text-muted)]">
                {SUBMIT_HINT}
              </span>
            )}
            <div className="flex items-center gap-1.5 ml-auto">
              <button
                type="button"
                disabled={createSaving}
                onClick={attemptCloseCreate}
                className="px-2 py-0.5 text-[11px] rounded-[2px] border border-[var(--border-hairline)] cursor-pointer"
              >
                取消
              </button>
              <button
                type="button"
                disabled={createSaving}
                onClick={() => void saveCreate()}
                className="px-2.5 py-0.5 text-[11px] rounded-[2px] cursor-pointer disabled:opacity-50"
                style={{ backgroundColor: "var(--border-heavy)", color: "var(--bg-canvas)" }}
              >
                {createSaving ? "保存中…" : "保存夹批"}
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
