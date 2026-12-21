import {
  BookOpenCheck,
  BookmarkPlus,
  Check,
  ChevronUp,
  Lock,
  RefreshCw,
  ShieldCheck,
  SpellCheck,
  Anchor,
  ArrowLeftRight,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { api } from "../../api/client";
import { useReaderStore } from "../../store/readerStore";
import type {
  DocSlot,
  ParallelSegmentMatch,
  TermAuditResult,
  TranslationCheckResult,
} from "../../types/bookpack";
import { buildDiffTokens } from "../../utils/textDiff";
import { usePersonalTerms } from "./Dictionary";
import { ReanchorPopover } from "./ReanchorPopover";
import {
  EFFORT_LABELS,
  modelLabel,
  pickQuickSwitchModel,
  resolveEffectiveQaModel,
} from "./ReadingModels";

const CJK_RE = /[\u4e00-\u9fff]/;

function formatPageRange(match: ParallelSegmentMatch): string {
  const labels = match.target_segments.flatMap((t) =>
    t.page_labels.length ? t.page_labels : [`${t.start_page}`]
  );
  const unique = Array.from(new Set(labels));
  if (!unique.length) return "";
  if (unique.length === 1) return `p.${unique[0]}`;
  return `pp.${unique[0]}–${unique[unique.length - 1]}`;
}

function estimateTargetCenter(
  match: ParallelSegmentMatch | undefined,
  currentPage: number,
  sourcePageCount: number,
  targetPageCount: number
): number {
  const hitPage = match?.target_segments[0]?.start_page;
  if (hitPage && hitPage >= 1) return hitPage;
  return Math.max(
    1,
    Math.min(
      Math.max(1, targetPageCount),
      Math.round((currentPage * Math.max(1, targetPageCount)) / Math.max(1, sourcePageCount))
    )
  );
}

function pickAnchorText(
  sourceText: string | undefined,
  candidateExcerpt: string | undefined,
  fallbackText: string
): string {
  const src = (sourceText ?? "").trim();
  const excerpt = (candidateExcerpt ?? "").trim();
  if (excerpt.length >= 2 && src.includes(excerpt)) {
    return excerpt.slice(0, 140);
  }
  if (src) {
    return src.slice(0, 72);
  }
  return fallbackText.trim().slice(0, 72) || "双语核查段落";
}

function formatCheckNoteMarkdown(
  result: TranslationCheckResult,
  targetShortLabel: string
): string {
  const lines: string[] = [
    `【译文校勘 · ${targetShortLabel}】${result.summary}`,
  ];
  if (result.issues.length > 0) {
    lines.push("");
    for (const iss of result.issues) {
      const locus = iss.original_locus ? `（原著：\`${iss.original_locus}\`）` : "";
      const swap =
        iss.current_excerpt || iss.suggested_excerpt
          ? `「${iss.current_excerpt}」→「${iss.suggested_excerpt}」：`
          : "";
      lines.push(`- [${iss.category}]${locus} ${swap}${iss.reason}`);
    }
  }
  if (result.suggested_translation) {
    lines.push("");
    lines.push(`建议译文：${result.suggested_translation}`);
  }
  return lines.join("\n");
}

function formatTermAuditNoteMarkdown(
  audit: TermAuditResult,
  targetShortLabel: string
): string {
  const mismatches = audit.hits.filter((h) => h.status === "mismatch");
  const lines = [`【术语核对 · ${targetShortLabel}】发现 ${mismatches.length} 处未命中标准译名：`];
  for (const hit of mismatches) {
    lines.push(
      `- \`${hit.matched_foreign}\` → 期望「${hit.expected_zh.join(" / ")}」（${hit.source_label}）`
    );
  }
  return lines.join("\n");
}

export function ParallelBlockCard({
  mode,
  bookId,
  sourceEditionId,
  sourceSegmentId,
  sourceText,
  sourceDocSlot = "primary",
  sourcePageCount,
  currentPage,
  targetEditionId,
  targetShortLabel,
  targetPageCount,
  targetOcrCoveredPages,
  targetTotalPages,
  match,
  loading,
  error,
  isContinuationFlipped = false,
  onFlip,
  onExpand,
  onCollapse,
  onPinned,
  onRetry,
  onOpenSourcePage,
}: {
  mode: "expanded" | "flipped";
  bookId: string;
  sourceEditionId: string;
  sourceSegmentId: string;
  sourceText?: string;
  sourceDocSlot?: DocSlot;
  sourcePageCount: number;
  currentPage: number;
  targetEditionId: string;
  targetShortLabel: string;
  targetPageCount: number;
  targetOcrCoveredPages?: number | null;
  targetTotalPages?: number | null;
  match: ParallelSegmentMatch | undefined;
  loading: boolean;
  error?: string | null;
  isContinuationFlipped?: boolean;
  onFlip: () => void;
  onExpand: () => void;
  onCollapse: () => void;
  onPinned: () => void;
  onRetry?: () => void;
  onOpenSourcePage?: (editionId: string, pageNum: number) => void;
}) {
  const [reanchorOpen, setReanchorOpen] = useState(false);
  const [termAudit, setTermAudit] = useState<TermAuditResult | null>(null);
  const [termAuditLoading, setTermAuditLoading] = useState(false);
  const [termAuditError, setTermAuditError] = useState<string | null>(null);
  const [termAuditNonce, setTermAuditNonce] = useState(0);
  const [termPanelOpen, setTermPanelOpen] = useState(false);
  const [checkResult, setCheckResult] = useState<TranslationCheckResult | null>(null);
  const [checkPanelOpen, setCheckPanelOpen] = useState(false);
  const [checkBusy, setCheckBusy] = useState(false);
  const [checkError, setCheckError] = useState<string | null>(null);
  const [noteBusy, setNoteBusy] = useState(false);
  const [noteSavedKind, setNoteSavedKind] = useState<"check" | "term" | null>(null);
  const [noteError, setNoteError] = useState<string | null>(null);

  const {
    aiConfig,
    providerOverride,
    geminiConfigured,
    cliStatus,
    harnessCatalog,
    selectedQaModel,
    setSelectedQaModel,
    setRightCollapsed,
    setActiveRightTab,
    requestConnection,
    refreshHighlights,
  } = useReaderStore();
  const personalTerms = usePersonalTerms();

  const extraTerms = useMemo(
    () =>
      personalTerms
        .filter((t) => t.forms.length > 0 && t.zh.trim())
        .map((t) => ({ original: t.forms.join(" / "), preferred: t.zh.trim() })),
    [personalTerms]
  );

  const pageLabelStr = match ? formatPageRange(match) : "";
  const isWaiting = loading && !match;
  const isError = !loading && !match && Boolean(error);
  const isUnmatched =
    !loading && !isError && (!match || match.status === "unmatched" || !match.combined_text.trim());
  const controlsDisabled = isWaiting || isError || isUnmatched;
  const isLow = match?.status === "low_confidence";
  const isStale = match?.status === "stale" || match?.stale;
  const centerPage = estimateTargetCenter(match, currentPage, sourcePageCount, targetPageCount);
  const currentIds = match?.target_segments.map((t) => t.segment_id) ?? [];
  const firstFragPage = match?.target_segments[0]?.start_page ?? centerPage;
  const targetIsChinese = match ? CJK_RE.test(match.combined_text) : false;

  const canAuditOrCheck = !(mode === "flipped" && isContinuationFlipped) && !controlsDisabled;
  const matchSignature = match?.target_segments.map((s) => s.segment_id).join(",") ?? "";

  useEffect(() => {
    if (!canAuditOrCheck) {
      setTermAudit(null);
      setTermAuditError(null);
      setTermAuditLoading(false);
      setCheckResult(null);
      return;
    }
    let cancelled = false;
    setTermAuditLoading(true);
    setTermAuditError(null);
    api
      .termAudit(bookId, {
        source_edition_id: sourceEditionId,
        source_segment_id: sourceSegmentId,
        target_edition_id: targetEditionId,
        extra_terms: extraTerms,
      })
      .then((res) => {
        if (!cancelled) {
          setTermAudit(res);
          setTermAuditError(null);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setTermAudit(null);
          setTermAuditError(err instanceof Error ? err.message : "术语核对失败");
        }
      })
      .finally(() => {
        if (!cancelled) setTermAuditLoading(false);
      });

    api
      .getTranslationCheck(bookId, {
        source_edition_id: sourceEditionId,
        source_segment_id: sourceSegmentId,
        target_edition_id: targetEditionId,
      })
      .then((res) => {
        if (!cancelled && res) {
          setCheckResult(res);
        }
      })
      .catch(() => {
        /* Cached read errors should never disturb reading */
      });

    return () => {
      cancelled = true;
    };
  }, [
    canAuditOrCheck,
    bookId,
    sourceEditionId,
    sourceSegmentId,
    targetEditionId,
    matchSignature,
    extraTerms,
    termAuditNonce,
  ]);

  const effectiveQaModel = useMemo(
    () =>
      resolveEffectiveQaModel({
        aiConfig,
        selectedQaModel,
        geminiConfigured,
        cliStatus,
        providerOverride,
        harnessCatalog,
      }),
    [aiConfig, selectedQaModel, geminiConfigured, cliStatus, providerOverride, harnessCatalog]
  );

  const quickSwitchTarget = useMemo(
    () => pickQuickSwitchModel(cliStatus, aiConfig, geminiConfigured),
    [cliStatus, aiConfig, geminiConfigured]
  );

  const modelUnavailable = !effectiveQaModel.ready;

  const handleRunTranslationCheck = async (
    force = false,
    overrideTarget?: { provider: typeof effectiveQaModel.provider; model: string; effort?: typeof effectiveQaModel.effort }
  ) => {
    const target = overrideTarget ?? {
      provider: effectiveQaModel.provider,
      model: effectiveQaModel.model,
      effort: effectiveQaModel.effort,
    };
    const isReady = overrideTarget ? true : effectiveQaModel.ready;
    if (controlsDisabled || checkBusy) return;
    setCheckPanelOpen(true);
    if (!isReady || target.provider === "disabled") {
      setCheckError(null);
      return;
    }
    setCheckBusy(true);
    setCheckError(null);
    setNoteSavedKind(null);
    try {
      const res = await api.runTranslationCheck(bookId, {
        provider: target.provider,
        model: target.model,
        effort: target.effort || undefined,
        source_edition_id: sourceEditionId,
        source_segment_id: sourceSegmentId,
        target_edition_id: targetEditionId,
        extra_terms: extraTerms,
        force,
      });
      setCheckResult(res);
      setTermAudit(res.term_audit);
    } catch (err) {
      setCheckError(err instanceof Error ? err.message : "译文核查失败");
    } finally {
      setCheckBusy(false);
    }
  };

  const handleSaveAsNote = async (kind: "check" | "term") => {
    if (noteBusy) return;
    let noteText = "";
    let anchorExcerpt = "";
    if (kind === "check" && checkResult) {
      noteText = formatCheckNoteMarkdown(checkResult, targetShortLabel);
      anchorExcerpt = checkResult.issues[0]?.current_excerpt ?? "";
    } else if (kind === "term" && termAudit && termAudit.mismatch_count > 0) {
      noteText = formatTermAuditNoteMarkdown(termAudit, targetShortLabel);
      anchorExcerpt = termAudit.hits.find((h) => h.status === "mismatch")?.matched_foreign ?? "";
    }
    if (!noteText) return;

    setNoteBusy(true);
    setNoteError(null);
    try {
      const anchorText = pickAnchorText(
        sourceText,
        anchorExcerpt,
        match?.combined_text ?? ""
      );
      await api.addHighlight(bookId, {
        doc_slot: sourceDocSlot,
        edition_id: sourceEditionId !== "primary" ? sourceEditionId : undefined,
        page_num: currentPage,
        text: anchorText,
        rects: [],
        note: noteText,
        color: "vermilion",
      });
      await refreshHighlights(bookId);
      setNoteSavedKind(kind);
    } catch (err) {
      setNoteError(err instanceof Error ? err.message : "写入笔记失败");
    } finally {
      setNoteBusy(false);
    }
  };

  const diffPair = useMemo(() => {
    if (
      !checkResult ||
      checkResult.verdict === "ok" ||
      !checkResult.suggested_translation.trim()
    ) {
      return null;
    }
    return buildDiffTokens(checkResult.zh_text, checkResult.suggested_translation);
  }, [checkResult]);

  if (mode === "flipped" && isContinuationFlipped) {
    return (
      <div
        data-parallel-card="true"
        data-parallel-mode="flipped-continuation"
        data-segment-id={sourceSegmentId}
        data-parallel-controls="true"
        className="reflow-parallel-card reflow-parallel-flipped text-xs select-none"
      >
        <div className="flex items-center justify-between gap-2" style={{ color: "var(--text-muted)" }}>
          <span>（续前页 {targetShortLabel} 原地替换段）</span>
          <div className="flex items-center gap-2">
            <button type="button" onClick={onExpand} className="hover:underline cursor-pointer">
              双语对照
            </button>
            <button type="button" onClick={onCollapse} className="hover:underline cursor-pointer">
              恢复原文
            </button>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div
      data-parallel-card="true"
      data-parallel-mode={mode}
      data-parallel-edition={targetEditionId}
      data-parallel-page={firstFragPage}
      data-segment-id={sourceSegmentId}
      className={
        mode === "flipped"
          ? "reflow-parallel-card reflow-parallel-flipped"
          : "reflow-parallel-card"
      }
    >
      <div
        data-parallel-controls="true"
        className="reflow-parallel-header select-none"
      >
        <div className="flex flex-wrap items-center gap-1.5 min-w-0 font-index text-[11px]">
          {onOpenSourcePage && !controlsDisabled ? (
            <button
              type="button"
              onClick={() => onOpenSourcePage(targetEditionId, firstFragPage)}
              title={`查看 ${targetShortLabel} 第 ${firstFragPage} 页原版`}
              data-parallel-open-source={sourceSegmentId}
              className="px-2 py-0.5 rounded-md border font-semibold cursor-pointer hover:underline transition-colors"
              style={{
                borderColor: "var(--border-subtle)",
                backgroundColor: "var(--bg-elevated)",
                color: "var(--accent-gold)",
              }}
            >
              {targetShortLabel}
              {pageLabelStr ? ` · ${pageLabelStr}` : ""}
            </button>
          ) : (
            <span
              className="px-2 py-0.5 rounded-md border font-semibold"
              style={{
                borderColor: "var(--border-subtle)",
                backgroundColor: "var(--bg-elevated)",
                color: "var(--accent-gold)",
              }}
            >
              {targetShortLabel}
              {pageLabelStr ? ` · ${pageLabelStr}` : ""}
            </span>
          )}
          {match?.has_ocr ? (
            <span
              data-parallel-ocr-badge={match.ocr_reviewed_only ? "reviewed" : match.ocr_low_confidence ? "low" : "machine"}
              className="px-1.5 py-0.5 rounded-[2px] border"
              style={{
                borderColor: "var(--border-hairline)",
                backgroundColor: match.ocr_low_confidence ? "var(--accent-vermilion-soft)" : "var(--bg-surface)",
                color: match.ocr_low_confidence ? "var(--accent-vermilion)" : "var(--text-secondary)",
              }}
            >
              {match.ocr_reviewed_only
                ? "OCR 人工校订"
                : match.ocr_low_confidence
                  ? "OCR 转写 · 低置信，建议核对原图"
                  : "OCR 转写 · 待核对"}
            </span>
          ) : null}
          {match?.locked ? (
            <span
              className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded-[2px]"
              style={{
                backgroundColor: "var(--accent-gold-soft)",
                color: "var(--accent-gold)",
              }}
            >
              <Lock size={10} />
              人工锚定
            </span>
          ) : null}
          {isLow ? (
            <span
              className="px-1.5 py-0.5 rounded-[2px]"
              style={{
                backgroundColor: "var(--accent-vermilion-soft)",
                color: "var(--accent-vermilion)",
              }}
            >
              低置信度 · 建议核对
            </span>
          ) : null}
          {isStale ? (
            <span
              className="px-1.5 py-0.5 rounded-[2px]"
              style={{
                backgroundColor: "var(--accent-vermilion-soft)",
                color: "var(--accent-vermilion)",
              }}
            >
              段落已变 · 待重对齐
            </span>
          ) : null}
          {termAudit && termAudit.mismatch_count > 0 ? (
            <button
              type="button"
              data-term-mismatch-badge={sourceSegmentId}
              onClick={() => setTermPanelOpen((v) => !v)}
              className="px-1.5 py-0.5 rounded-[2px] cursor-pointer hover:underline"
              style={{
                backgroundColor: "var(--accent-vermilion-soft)",
                color: "var(--accent-vermilion)",
              }}
              title="本地脚本检测到未命中术语库标准译名，点击查看明细"
            >
              术语偏差 {termAudit.mismatch_count}
            </button>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center justify-end gap-1.5 shrink-0 text-[11px]">
          {!controlsDisabled ? (
            <button
              type="button"
              data-term-audit-toggle={sourceSegmentId}
              onClick={() => setTermPanelOpen((v) => !v)}
              className="inline-flex items-center gap-1 border px-2 py-0.5 rounded-md cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
              style={{
                borderColor: "var(--border-subtle)",
                backgroundColor: termPanelOpen ? "var(--accent-gold-soft)" : "var(--bg-elevated)",
                color:
                  termAuditError || (termAudit && termAudit.mismatch_count > 0)
                    ? "var(--accent-vermilion)"
                    : "var(--text-secondary)",
              }}
              title="不依赖 AI，按本书术语表、术语主库与个人词库核对本段术语一致性"
            >
              <SpellCheck size={11} />
              {termAuditLoading
                ? "术语…"
                : termAuditError
                  ? "术语!"
                  : termAudit
                    ? termAudit.total_checked > 0
                      ? `术语 ${termAudit.aligned_count}/${termAudit.total_checked}`
                      : "术语 0"
                    : "术语"}
            </button>
          ) : null}
          <button
            type="button"
            data-translation-check-btn={sourceSegmentId}
            disabled={controlsDisabled || checkBusy}
            onClick={() => {
              if (checkResult && !checkError) {
                setCheckPanelOpen((v) => !v);
              } else {
                void handleRunTranslationCheck(false);
              }
            }}
            className="inline-flex items-center gap-1 border px-2 py-0.5 rounded-md cursor-pointer disabled:opacity-40 transition-colors hover:bg-[var(--bg-hover)]"
            style={{
              borderColor: "var(--border-subtle)",
              backgroundColor:
                checkPanelOpen || checkResult ? "var(--accent-gold-soft)" : "var(--bg-elevated)",
              color:
                checkResult && checkResult.verdict !== "ok"
                  ? "var(--accent-vermilion)"
                  : "var(--text-primary)",
            }}
            title={
              effectiveQaModel.ready
                ? `使用当前选中模型（${modelLabel({
                    provider: effectiveQaModel.provider,
                    model: effectiveQaModel.model,
                  })}${
                    effectiveQaModel.effort && effectiveQaModel.effort !== "none"
                      ? ` · ${EFFORT_LABELS[effectiveQaModel.effort] ?? effectiveQaModel.effort}`
                      : ""
                  }）核查此段译文`
                : `当前模型未就绪：${effectiveQaModel.reason}`
            }
          >
            <ShieldCheck size={11} />
            {checkBusy
              ? "核查中…"
              : checkResult
                ? checkResult.verdict === "ok"
                  ? "译文无误"
                  : `核查·${checkResult.issues.length || 1}处待斟`
                : "核查译文"}
          </button>
          {mode === "expanded" ? (
            <button
              type="button"
              onClick={onFlip}
              disabled={controlsDisabled}
              className="inline-flex items-center gap-1 border px-2 py-0.5 rounded-md cursor-pointer disabled:opacity-40 transition-colors hover:bg-[var(--bg-hover)]"
              style={{
                borderColor: "var(--border-subtle)",
                backgroundColor: "var(--bg-elevated)",
                color: "var(--text-primary)",
              }}
              title={`将此段原地替换为 ${targetShortLabel}`}
            >
              <ArrowLeftRight size={11} />
              仅看 {targetShortLabel}
            </button>
          ) : (
            <button
              type="button"
              onClick={onExpand}
              className="inline-flex items-center gap-1 border px-2 py-0.5 rounded-md cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
              style={{
                borderColor: "var(--border-subtle)",
                backgroundColor: "var(--bg-elevated)",
                color: "var(--text-primary)",
              }}
            >
              <ArrowLeftRight size={11} />
              双语对照
            </button>
          )}
          <button
            type="button"
            disabled={isWaiting}
            onClick={() => setReanchorOpen((v) => !v)}
            className="inline-flex items-center gap-1 border px-2 py-0.5 rounded-md cursor-pointer disabled:opacity-40 transition-colors hover:bg-[var(--bg-hover)]"
            style={{
              borderColor: "var(--border-subtle)",
              backgroundColor: reanchorOpen ? "var(--accent-gold-soft)" : "var(--bg-elevated)",
              color: "var(--text-secondary)",
            }}
            title="手动修正对应段落"
          >
            <Anchor size={11} />
            重锚
          </button>
          <button
            type="button"
            onClick={onCollapse}
            aria-label={mode === "flipped" ? "恢复原文" : "收起对照"}
            className="inline-flex items-center gap-0.5 border px-2 py-0.5 rounded-md cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
            style={{
              borderColor: "var(--border-subtle)",
              backgroundColor: "var(--bg-elevated)",
              color: "var(--text-secondary)",
            }}
          >
            <ChevronUp size={11} />
            {mode === "flipped" ? "恢复原文" : "收起"}
          </button>
        </div>
      </div>

      {isWaiting ? (
        <div className="py-2 text-xs font-index" style={{ color: "var(--text-muted)" }}>
          正在读取 {targetShortLabel} 对应段落…
        </div>
      ) : isError ? (
        <div
          className="py-1.5 text-xs flex flex-wrap items-center justify-between gap-2 select-none"
          style={{ color: "var(--accent-vermilion)" }}
        >
          <span>对照加载失败：{error}</span>
          {onRetry ? (
            <button
              type="button"
              onClick={onRetry}
              className="underline cursor-pointer"
              style={{ color: "var(--accent-gold)" }}
            >
              重试对照
            </button>
          ) : null}
        </div>
      ) : isUnmatched ? (
        <div
          className="py-1.5 text-xs flex flex-wrap items-center justify-between gap-2 select-none"
          data-unmatched-reason={match?.unmatched_reason ?? undefined}
          style={{ color: "var(--text-secondary)" }}
        >
          <span>
            {match?.unmatched_reason === "not_covered"
              ? `对照版本对应区域尚未 OCR${
                  targetOcrCoveredPages != null && targetTotalPages != null
                    ? `（当前已识别 ${targetOcrCoveredPages}/${targetTotalPages} 页）`
                    : ""
                }，可前往「版本管理」继续识别或手动指定对应段。`
              : "暂未找到可靠对应段落（可能为该版本未收录、删略或对齐证据不足）。"}
          </span>
          <button
            type="button"
            onClick={() => setReanchorOpen(true)}
            className="underline cursor-pointer"
            style={{ color: "var(--accent-gold)" }}
          >
            手动指定对应段
          </button>
        </div>
      ) : (
        <div
          data-parallel-body="true"
          className={
            "reflow-parallel-body " + (targetIsChinese ? "reflow-parallel-zh" : "reflow-parallel-latin")
          }
        >
          {match?.target_segments.map((frag) => (
            <p
              key={frag.segment_id}
              data-target-segment-id={frag.segment_id}
              data-target-page={frag.start_page}
              className="reflow-parallel-para"
            >
              {frag.text}
            </p>
          ))}
        </div>
      )}

      {termPanelOpen ? (
        <div
          data-term-audit-panel={sourceSegmentId}
          data-parallel-controls="true"
          className="reflow-check-panel select-none"
        >
          {termAuditLoading && !termAudit ? (
            <div className="text-xs font-index py-1" style={{ color: "var(--text-muted)" }}>
              正在核对术语库一致性…
            </div>
          ) : termAuditError ? (
            <div
              className="text-xs flex flex-wrap items-center justify-between gap-2"
              style={{ color: "var(--accent-vermilion)" }}
            >
              <span>术语核对失败：{termAuditError}</span>
              <button
                type="button"
                onClick={() => setTermAuditNonce((n) => n + 1)}
                className="underline cursor-pointer"
                style={{ color: "var(--accent-gold)" }}
              >
                重试
              </button>
            </div>
          ) : termAudit && termAudit.hits.length > 0 ? (
            <>
              <div className="flex flex-wrap items-center justify-between gap-2 mb-1.5">
                <span className="font-index text-[11px]" style={{ color: "var(--text-secondary)" }}>
                  {termAudit.mode === "zh_zh"
                    ? `中–中译名异同对照（零 AI · 命中 ${termAudit.total_checked} 项）`
                    : `本地术语对齐核对（零 AI · 命中 ${termAudit.total_checked} 项）`}
                </span>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => {
                      setRightCollapsed(false);
                      setActiveRightTab("glossary");
                    }}
                    className="inline-flex items-center gap-1 border px-1.5 py-0.5 rounded-[2px] text-[11px] cursor-pointer"
                    style={{
                      borderColor: "var(--border-hairline)",
                      backgroundColor: "var(--bg-elevated)",
                      color: "var(--text-secondary)",
                    }}
                  >
                    <BookOpenCheck size={11} />
                    全书词库
                  </button>
                  {termAudit.mismatch_count > 0 ? (
                    <button
                      type="button"
                      disabled={noteBusy}
                      onClick={() => void handleSaveAsNote("term")}
                      className="inline-flex items-center gap-1 border px-1.5 py-0.5 rounded-[2px] text-[11px] cursor-pointer disabled:opacity-50"
                      style={{
                        borderColor: "var(--border-hairline)",
                        backgroundColor: "var(--bg-elevated)",
                        color: noteSavedKind === "term" ? "var(--accent-gold)" : "var(--text-primary)",
                      }}
                    >
                      {noteSavedKind === "term" ? <Check size={11} /> : <BookmarkPlus size={11} />}
                      {noteSavedKind === "term" ? "已记为笔记" : "记为笔记"}
                    </button>
                  ) : null}
                </div>
              </div>
              <p className="text-[11px] leading-snug mb-1.5" style={{ color: "var(--text-muted)" }}>
                提示：零 AI 脚本校验仅按词表字面比对，会忽视语境与词性，请结合上下文判断。
              </p>
              <ul className="space-y-1 text-xs">
                {termAudit.hits.map((hit, idx) => (
                  <li
                    key={`${hit.original_term}-${idx}`}
                    className="flex flex-wrap items-baseline justify-between gap-2"
                  >
                    <span>
                      <span
                        className={
                          hit.status === "mismatch" ? "reflow-diff-del" : "reflow-diff-ins"
                        }
                      >
                        {hit.status === "mismatch"
                          ? termAudit.mode === "zh_zh"
                            ? "异译"
                            : "未对齐"
                          : "已对齐"}
                      </span>{" "}
                      <em className="font-term">
                        {termAudit.mode === "zh_zh" ? hit.original_term : hit.matched_foreign}
                      </em>{" "}
                      →{" "}
                      {termAudit.mode === "zh_zh"
                        ? `${hit.matched_foreign} / ${hit.matched_zh ?? hit.expected_zh.join(" / ")}`
                        : hit.status === "aligned" && hit.matched_zh
                          ? `译文已用「${hit.matched_zh}」`
                          : `期望「${hit.expected_zh.join(" / ")}」`}
                    </span>
                    <span className="font-index text-[10px]" style={{ color: "var(--text-muted)" }}>
                      {hit.source_label}
                    </span>
                  </li>
                ))}
              </ul>
            </>
          ) : (
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span style={{ color: "var(--text-secondary)" }}>
                本段暂未命中本书术语表、术语主库或个人词库词条。
              </span>
              <button
                type="button"
                onClick={() => {
                  setRightCollapsed(false);
                  setActiveRightTab("glossary");
                }}
                className="inline-flex items-center gap-1 underline cursor-pointer"
                style={{ color: "var(--accent-gold)" }}
              >
                打开术语速查 / 整书体检
              </button>
            </div>
          )}
        </div>
      ) : null}

      {checkPanelOpen ? (
        <div
          data-translation-check-panel={sourceSegmentId}
          data-parallel-controls="true"
          className="reflow-check-panel"
        >
          {checkBusy ? (
            <div className="text-xs font-index py-1" style={{ color: "var(--text-muted)" }}>
              正在使用{" "}
              {modelLabel({
                provider: effectiveQaModel.provider,
                model: effectiveQaModel.model,
              })}
              {effectiveQaModel.effort && effectiveQaModel.effort !== "none"
                ? `（${EFFORT_LABELS[effectiveQaModel.effort] ?? effectiveQaModel.effort}）`
                : ""}{" "}
              核查译文准确性…
            </div>
          ) : checkError ? (
            <div
              className="text-xs flex flex-wrap items-center justify-between gap-2"
              style={{ color: "var(--accent-vermilion)" }}
            >
              <span>核查失败：{checkError}</span>
              <div className="flex items-center gap-2">
                {quickSwitchTarget ? (
                  <button
                    type="button"
                    onClick={() => {
                      setSelectedQaModel(quickSwitchTarget);
                      void handleRunTranslationCheck(true, quickSwitchTarget);
                    }}
                    className="underline cursor-pointer"
                    style={{ color: "var(--accent-gold)" }}
                  >
                    改用 {modelLabel(quickSwitchTarget)} 核查
                  </button>
                ) : null}
                <button
                  type="button"
                  onClick={() => {
                    setRightCollapsed(false);
                    setActiveRightTab("qa");
                    requestConnection();
                  }}
                  className="underline cursor-pointer"
                  style={{ color: "var(--text-secondary)" }}
                >
                  连接设置
                </button>
                {!modelUnavailable ? (
                  <button
                    type="button"
                    onClick={() => void handleRunTranslationCheck(true)}
                    className="underline cursor-pointer"
                    style={{ color: "var(--accent-gold)" }}
                  >
                    重试核查
                  </button>
                ) : null}
              </div>
            </div>
          ) : modelUnavailable && !checkResult ? (
            <div
              data-translation-check-unready={sourceSegmentId}
              className="text-xs flex flex-wrap items-center justify-between gap-2"
            >
              <span style={{ color: "var(--accent-vermilion)" }}>
                当前模型（
                {modelLabel({
                  provider: effectiveQaModel.provider,
                  model: effectiveQaModel.model,
                })}
                ）尚未就绪：{effectiveQaModel.reason}。
              </span>
              <div className="flex items-center gap-2.5">
                {quickSwitchTarget ? (
                  <button
                    type="button"
                    data-translation-check-quick-switch={sourceSegmentId}
                    onClick={() => {
                      setSelectedQaModel(quickSwitchTarget);
                      void handleRunTranslationCheck(false, quickSwitchTarget);
                    }}
                    className="px-2 py-0.5 rounded-[2px] border cursor-pointer"
                    style={{
                      borderColor: "var(--accent-gold)",
                      backgroundColor: "var(--accent-gold-soft)",
                      color: "var(--accent-gold)",
                    }}
                  >
                    改用 {modelLabel(quickSwitchTarget)} 核查
                  </button>
                ) : null}
                <button
                  type="button"
                  onClick={() => {
                    setRightCollapsed(false);
                    setActiveRightTab("qa");
                    requestConnection();
                  }}
                  className="underline cursor-pointer"
                  style={{ color: "var(--text-secondary)" }}
                >
                  连接设置
                </button>
              </div>
            </div>
          ) : checkResult ? (
            <div className="space-y-2.5 text-xs">
              <div className="flex flex-wrap items-center justify-between gap-2 select-none">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span
                    className={
                      checkResult.verdict === "ok"
                        ? "reflow-diff-ins font-semibold"
                        : "reflow-diff-del font-semibold"
                    }
                  >
                    {checkResult.verdict === "ok"
                      ? "✓ 未发现明显误译"
                      : checkResult.verdict === "major"
                        ? "⚠ 建议重点核对"
                        : "△ 可斟酌修订"}
                  </span>
                  <span style={{ color: "var(--text-primary)" }}>{checkResult.summary}</span>
                </div>
                <div className="flex items-center gap-1.5 font-index text-[11px]">
                  <span style={{ color: "var(--text-muted)" }}>
                    {checkResult.model}
                    {checkResult.cached ? " · 缓存" : ""}
                  </span>
                  <button
                    type="button"
                    disabled={checkBusy || modelUnavailable}
                    onClick={() => void handleRunTranslationCheck(true)}
                    className="inline-flex items-center gap-0.5 border px-1.5 py-0.5 rounded-[2px] cursor-pointer disabled:opacity-40"
                    style={{
                      borderColor: "var(--border-hairline)",
                      backgroundColor: "var(--bg-elevated)",
                      color: "var(--text-secondary)",
                    }}
                    title="忽略本地缓存并重新调用模型核查"
                  >
                    <RefreshCw size={10} />
                    重核
                  </button>
                  {checkResult.verdict !== "ok" ? (
                    <button
                      type="button"
                      data-save-check-note={sourceSegmentId}
                      disabled={noteBusy}
                      onClick={() => void handleSaveAsNote("check")}
                      className="inline-flex items-center gap-1 border px-1.5 py-0.5 rounded-[2px] cursor-pointer disabled:opacity-50"
                      style={{
                        borderColor: "var(--border-hairline)",
                        backgroundColor: "var(--bg-elevated)",
                        color:
                          noteSavedKind === "check" ? "var(--accent-gold)" : "var(--text-primary)",
                      }}
                    >
                      {noteSavedKind === "check" ? <Check size={11} /> : <BookmarkPlus size={11} />}
                      {noteSavedKind === "check" ? "已记为笔记" : "记为笔记"}
                    </button>
                  ) : null}
                </div>
              </div>

              {checkResult.ocr_warning ? (
                <div className="font-index text-[11px]" style={{ color: "var(--text-muted)" }}>
                  提示：本组对照包含 OCR 转写文本，疑似错字请优先「核对原页」以区分 OCR 识别偏差与译者误译。
                </div>
              ) : null}

              {diffPair ? (
                <div className="reflow-diff-grid">
                  <div className="reflow-diff-col">
                    <div className="reflow-diff-col-title">原译 · 红底标出待核处</div>
                    <p className="reflow-diff-text">
                      {diffPair.oldParts.map((tok, i) =>
                        tok.kind === "del" ? (
                          <span key={i} className="reflow-diff-del">
                            {tok.text}
                          </span>
                        ) : (
                          <span key={i}>{tok.text}</span>
                        )
                      )}
                    </p>
                  </div>
                  <div className="reflow-diff-col">
                    <div className="reflow-diff-col-title">建议译文 · 绿底标出修订处</div>
                    <p className="reflow-diff-text">
                      {diffPair.newParts.map((tok, i) =>
                        tok.kind === "ins" ? (
                          <span key={i} className="reflow-diff-ins">
                            {tok.text}
                          </span>
                        ) : (
                          <span key={i}>{tok.text}</span>
                        )
                      )}
                    </p>
                  </div>
                </div>
              ) : null}

              {checkResult.issues.length > 0 ? (
                <ul className="space-y-1.5 pt-1 border-t" style={{ borderColor: "var(--border-hairline)" }}>
                  {checkResult.issues.map((iss, idx) => (
                    <li key={idx} className="leading-relaxed">
                      <span
                        className="inline-block px-1 py-0.2 mr-1.5 border rounded-[2px] font-index text-[10px]"
                        style={{
                          borderColor: "var(--border-hairline)",
                          color: "var(--text-secondary)",
                          backgroundColor: "var(--bg-elevated)",
                        }}
                      >
                        {iss.category}
                      </span>
                      {iss.original_locus ? (
                        <em className="font-term mr-1.5" style={{ color: "var(--accent-gold)" }}>
                          {iss.original_locus}
                        </em>
                      ) : null}
                      <span style={{ color: "var(--text-primary)" }}>{iss.reason}</span>
                    </li>
                  ))}
                </ul>
              ) : null}

              {noteError ? (
                <div className="text-[11px]" style={{ color: "var(--accent-vermilion)" }}>
                  保存笔记失败：{noteError}
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}

      {reanchorOpen ? (
        <ReanchorPopover
          key={`${sourceSegmentId}:${targetEditionId}`}
          bookId={bookId}
          sourceEditionId={sourceEditionId}
          sourceSegmentId={sourceSegmentId}
          targetEditionId={targetEditionId}
          targetShortLabel={targetShortLabel}
          targetPageCount={targetPageCount}
          initialCenterPage={centerPage}
          currentTargetSegmentIds={currentIds}
          locked={!!match?.locked}
          onPinned={() => {
            onPinned();
            setReanchorOpen(false);
          }}
          onClose={() => setReanchorOpen(false)}
        />
      ) : null}
    </div>
  );
}
