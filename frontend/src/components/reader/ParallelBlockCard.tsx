import { Anchor, ArrowLeftRight, ChevronUp, Lock } from "lucide-react";
import { useState } from "react";
import type { ParallelSegmentMatch } from "../../types/bookpack";
import { ReanchorPopover } from "./ReanchorPopover";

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

export function ParallelBlockCard({
  mode,
  bookId,
  sourceEditionId,
  sourceSegmentId,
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

  const pageLabelStr = match ? formatPageRange(match) : "";
  const isWaiting = loading && !match;
  const isError = !loading && !match && Boolean(error);
  const isUnmatched = !loading && !isError && (!match || match.status === "unmatched" || !match.combined_text.trim());
  const controlsDisabled = isWaiting || isError || isUnmatched;
  const isLow = match?.status === "low_confidence";
  const isStale = match?.status === "stale" || match?.stale;
  const centerPage = estimateTargetCenter(match, currentPage, sourcePageCount, targetPageCount);
  const currentIds = match?.target_segments.map((t) => t.segment_id) ?? [];
  const firstFragPage = match?.target_segments[0]?.start_page ?? centerPage;
  const targetIsChinese = match ? CJK_RE.test(match.combined_text) : false;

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
              className="px-1.5 py-0.5 rounded-[2px] border font-semibold cursor-pointer hover:underline"
              style={{
                borderColor: "var(--border-hairline)",
                backgroundColor: "var(--bg-elevated)",
                color: "var(--accent-gold)",
              }}
            >
              {targetShortLabel}
              {pageLabelStr ? ` · ${pageLabelStr}` : ""}
            </button>
          ) : (
            <span
              className="px-1.5 py-0.5 rounded-[2px] border font-semibold"
              style={{
                borderColor: "var(--border-hairline)",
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
        </div>

        <div className="flex flex-wrap items-center justify-end gap-1.5 shrink-0 text-[11px]">
          {mode === "expanded" ? (
            <button
              type="button"
              onClick={onFlip}
              disabled={controlsDisabled}
              className="inline-flex items-center gap-1 border px-1.5 py-0.5 rounded-[2px] cursor-pointer disabled:opacity-40"
              style={{
                borderColor: "var(--border-hairline)",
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
              className="inline-flex items-center gap-1 border px-1.5 py-0.5 rounded-[2px] cursor-pointer"
              style={{
                borderColor: "var(--border-hairline)",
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
            className="inline-flex items-center gap-1 border px-1.5 py-0.5 rounded-[2px] cursor-pointer disabled:opacity-40"
            style={{
              borderColor: "var(--border-hairline)",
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
            className="inline-flex items-center gap-0.5 border px-1.5 py-0.5 rounded-[2px] cursor-pointer"
            style={{
              borderColor: "var(--border-hairline)",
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
