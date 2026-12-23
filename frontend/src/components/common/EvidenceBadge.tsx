import { createContext, useContext } from "react";
import type { EvidenceTier, OcrSource } from "../../types/bookpack";

const TIER_META: Record<
  EvidenceTier,
  { label: string; colorVar: string; softVar: string }
> = {
  reviewed: {
    label: "人工校订",
    colorVar: "var(--accent-slate)",
    softVar: "var(--accent-slate-soft)",
  },
  ocr: {
    label: "OCR 转写 · 待核对",
    colorVar: "var(--accent-slate)",
    softVar: "var(--accent-slate-soft)",
  },
  book_text: {
    label: "原书页码实证",
    colorVar: "var(--accent-gold)",
    softVar: "var(--accent-gold-soft)",
  },
  local_library: {
    label: "本地库原典实查",
    colorVar: "var(--accent-vermilion)",
    softVar: "var(--accent-vermilion-soft)",
  },
  term_bank: {
    label: "术语库命中",
    colorVar: "var(--accent-slate)",
    softVar: "var(--accent-slate-soft)",
  },
  personal_note: {
    label: "个人笔记",
    colorVar: "var(--accent-note)",
    softVar: "var(--accent-note-soft)",
  },
  model_inference: {
    label: "外部背景/模型解释",
    colorVar: "var(--text-secondary)",
    softVar: "var(--bg-surface)",
  },
};

export function EvidenceBadge({
  tier,
  compact = false,
}: {
  tier: EvidenceTier;
  compact?: boolean;
}) {
  const meta = TIER_META[tier] ?? TIER_META.model_inference;
  return (
    <span
      data-evidence={tier}
      title={meta.label}
      className="inline-flex items-center gap-1 border px-1.5 py-0.5 align-middle font-index text-[10.5px] leading-none tracking-tight rounded-[2px]"
      style={{
        color: meta.colorVar,
        backgroundColor: meta.softVar,
        borderColor: meta.colorVar,
      }}
    >
      <span
        className="inline-block h-1.5 w-1.5 rounded-full"
        style={{ backgroundColor: meta.colorVar }}
      />
      {compact ? meta.label.replace("实证", "").replace("实查", "") : meta.label}
    </span>
  );
}

export const PageSources = createContext<Record<number, OcrSource> | undefined>(undefined);

export function PageAnchor({
  pageNum,
  endPage,
  editionLabel,
  disabled = false,
  titleOverride,
  onJump,
}: {
  pageNum: number;
  endPage?: number;
  editionLabel?: string | null;
  disabled?: boolean;
  titleOverride?: string;
  onJump: (pageNum: number, sourceEl?: HTMLElement | null) => void;
}) {
  const pageSources = useContext(PageSources);
  const meta = editionLabel ? undefined : pageSources?.[pageNum];
  return (
    <button
      type="button"
      disabled={disabled}
      data-inline-page={pageNum}
      data-inline-edition={editionLabel ?? undefined}
      onClick={(e) => onJump(pageNum, e.currentTarget)}
      title={
        titleOverride ??
        `跳转至 ${editionLabel ? `${editionLabel} ` : "PDF "}第 ${pageNum}${endPage ? `–${endPage}` : ""} 页`
      }
      className={
        "mx-0.5 inline-flex items-center border px-1.5 py-0.5 align-baseline font-index text-[11px] leading-none rounded-[2px] transition-colors " +
        (disabled ? "opacity-60 cursor-wait" : "cursor-pointer")
      }
      style={{
        color: editionLabel ? "var(--accent-gold)" : "var(--accent-vermilion)",
        borderColor: editionLabel ? "var(--accent-gold)" : "var(--accent-vermilion)",
        backgroundColor: editionLabel ? "var(--accent-gold-soft)" : "var(--accent-vermilion-soft)",
      }}
    >
      {editionLabel ? `${editionLabel} ` : ""}p.{pageNum}{endPage && `–${endPage}`}
      {meta && (meta.quality === "reviewed" ? " · 校订" : " · OCR")}
    </button>
  );
}
