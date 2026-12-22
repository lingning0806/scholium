import { type ReactNode, useEffect, useMemo, useState } from "react";
import { BookOpen, ChevronDown, ChevronUp, Loader2 } from "lucide-react";
import { api } from "../../api/client";
import { buildCodePointToUtf16Table, mapCodePointRange } from "../../utils/unicodeOffsets";
import { useReaderStore } from "../../store/readerStore";
import type {
  TermBookExample,
  TermContextLookupResult,
  TermSpanHighlight,
} from "../../types/bookpack";
import { usePersonalTerms } from "./Dictionary";
import { lookup } from "./terms";

const muted = "text-[11px] text-[var(--text-secondary)]";
const link = "text-[11px] cursor-pointer text-[var(--accent-gold)] hover:underline disabled:opacity-50";

export function collapseCjkSpaces(raw: string): string {
  return raw
    .trim()
    .replace(/([\u3400-\u9fff\uf900-\ufaff])\s+(?=[\u3400-\u9fff\uf900-\ufaff])/g, "$1")
    .replace(/\s+/g, " ");
}

export function anchorSelectionPopover(
  first: { left: number; top: number; width: number },
  last: { bottom: number },
  pane: { left: number; top: number; right: number; bottom: number; width: number },
  hasContextCard: boolean
): { x: number; y: number; below: boolean; width: number; maxHeight: number } {
  const padX = 8;
  const padY = 8;
  const gap = 8;
  const safeTop = Math.max(padY, pane.top + padY);
  const safeBottom = Math.min(window.innerHeight - padY, pane.bottom - padY);
  const safeLeft = Math.max(padX, pane.left + padX);
  const safeRight = Math.min(window.innerWidth - padX, pane.right - padX);
  const availW = Math.max(200, safeRight - safeLeft);
  const width = Math.min(356, availW);
  const x = Math.max(
    safeLeft + width / 2,
    Math.min(safeRight - width / 2, first.left + first.width / 2)
  );
  const spaceAbove = Math.max(0, first.top - gap - safeTop);
  const spaceBelow = Math.max(0, safeBottom - (last.bottom + gap));
  const need = hasContextCard ? 330 : 120;
  const below = spaceAbove < need && spaceBelow >= spaceAbove;
  const availH = below ? spaceBelow : spaceAbove;
  const maxHeight = Math.max(120, Math.floor(availH));
  const clampMin = Math.min(maxHeight, 120);
  const y = below
    ? Math.max(safeTop, Math.min(safeBottom - clampMin, last.bottom + gap))
    : Math.min(safeBottom, Math.max(safeTop + clampMin, first.top - gap));
  return { x, y, below, width, maxHeight };
}

function isEligibleQuery(raw: string): boolean {
  const q = collapseCjkSpaces(raw);
  return q.length >= 1 && q.length <= 40 && !/[\r\n]/.test(q);
}

function renderHighlightedSpans(text: string, spans: TermSpanHighlight[]): ReactNode {
  if (!text) return null;
  if (!spans.length) return text;
  const cpTable = buildCodePointToUtf16Table(text);
  const mapped = spans.map((sp) => {
    const [start, end] = mapCodePointRange(text.length, sp.start, sp.end, cpTable);
    return { ...sp, start, end };
  });
  const sorted = mapped.sort((a, b) => a.start - b.start || b.end - a.end);
  const parts: ReactNode[] = [];
  let cursor = 0;
  sorted.forEach((sp, i) => {
    const start = Math.max(0, Math.min(text.length, sp.start));
    const end = Math.max(start, Math.min(text.length, sp.end));
    if (start < cursor || end <= start) return;
    if (start > cursor) {
      parts.push(text.slice(cursor, start));
    }
    const label =
      sp.canonical_term && sp.canonical_term.toLowerCase() !== sp.matched_text.toLowerCase()
        ? `${sp.source_label} · 词目: ${sp.canonical_term}`
        : sp.source_label;
    parts.push(
      <mark
        key={`hl-${i}-${start}`}
        title={label}
        className="rounded-[2px] px-0.5 font-medium"
        style={{
          backgroundColor: "var(--accent-gold-soft)",
          color: "var(--text-primary)",
          boxShadow: "inset 0 -1px 0 var(--accent-gold)",
        }}
      >
        {text.slice(start, end)}
      </mark>
    );
    cursor = end;
  });
  if (cursor < text.length) {
    parts.push(text.slice(cursor));
  }
  return parts;
}

function renderExampleSnippet(ex: TermBookExample): ReactNode {
  const { snippet, match_start, match_end } = ex;
  if (!snippet || match_start < 0 || match_end <= match_start) return snippet;
  const cpTable = buildCodePointToUtf16Table(snippet);
  const [s, e] = mapCodePointRange(snippet.length, match_start, match_end, cpTable);
  if (e <= s || e > snippet.length) return snippet;
  return (
    <>
      {snippet.slice(0, s)}
      <mark
        className="rounded-[2px] px-0.5 font-medium"
        style={{
          backgroundColor: "var(--accent-gold-soft)",
          color: "var(--text-primary)",
          boxShadow: "inset 0 -1px 0 var(--accent-gold)",
        }}
      >
        {snippet.slice(s, e)}
      </mark>
      {snippet.slice(e)}
    </>
  );
}

export function TermContextCard({
  bookId,
  query,
  sourceEditionId = "primary",
  sourceSegmentId,
  sourcePageNum,
  targetEditionId,
  variant,
  onExpandToSidebar,
  onJumped,
}: {
  bookId: string;
  query: string;
  sourceEditionId?: string;
  sourceSegmentId?: string | null;
  sourcePageNum?: number | null;
  targetEditionId?: string | null;
  variant: "popover" | "sidebar";
  onExpandToSidebar?: () => void;
  onJumped?: () => void;
}) {
  const personalTerms = usePersonalTerms();
  const jumpToPage = useReaderStore((s) => s.jumpToPage);
  const jumpToEditionPage = useReaderStore((s) => s.jumpToEditionPage);
  const activeEditionId = useReaderStore((s) => s.activeEditionId);
  const contentRevision = useReaderStore((s) => s.contentRevision);

  const q = collapseCjkSpaces(query);
  const eligible = Boolean(bookId) && isEligibleQuery(q);

  const extraTerms = useMemo(() => {
    if (!eligible) return [];
    const out: { original: string; preferred: string }[] = [];
    const seen = new Set<string>();
    const push = (original: string, preferred: string) => {
      const o = original.trim().slice(0, 120);
      const p = preferred.trim().slice(0, 120);
      if (!o || !p) return;
      const key = `${o.toLowerCase()}::${p}`;
      if (seen.has(key) || out.length >= 60) return;
      seen.add(key);
      out.push({ original: o, preferred: p });
    };
    // Match personal dictionary entries first
    const matchedPersonal = lookup(q, personalTerms, [], false).slice(0, 16);
    for (const item of matchedPersonal) {
      if (item.forms.length) push(item.forms.join(" / "), item.zh);
    }
    // Then include built-in 150 reading aids matched on client (zero-config UX)
    const matchedBasics = lookup(q, [], [], false).slice(0, 20);
    for (const item of matchedBasics) {
      if (item.forms.length) push(item.forms.join(" / "), item.zh);
    }
    return out;
  }, [eligible, q, personalTerms]);

  const extraKey = useMemo(
    () => extraTerms.map((t) => `${t.original}=${t.preferred}`).join("|"),
    [extraTerms]
  );

  const [result, setResult] = useState<TermContextLookupResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [showFullAligned, setShowFullAligned] = useState(false);

  useEffect(() => {
    setShowFullAligned(false);
    if (!eligible) {
      setResult(null);
      setLoading(false);
      setError("");
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      setLoading(true);
      setError("");
      try {
        const res = await api.termContextLookup(
          bookId,
          {
            query: q,
            source_edition_id: sourceEditionId || "primary",
            source_segment_id: sourceSegmentId || null,
            source_page_num: sourcePageNum ?? null,
            target_edition_id: targetEditionId || null,
            extra_terms: extraTerms,
            max_examples: variant === "popover" ? 3 : 8,
          },
          controller.signal
        );
        if (!controller.signal.aborted) {
          setResult(res);
          setError("");
        }
      } catch (err) {
        if (!controller.signal.aborted) {
          setResult(null);
          setError(err instanceof Error ? err.message : "原词反查暂不可用");
        }
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false);
        }
      }
    }, 150);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [
    eligible,
    bookId,
    q,
    sourceEditionId,
    sourceSegmentId,
    sourcePageNum,
    targetEditionId,
    extraKey,
    variant,
    contentRevision,
  ]);

  if (!eligible) return null;

  const isPopover = variant === "popover";
  const maxExamplesShown = isPopover ? 2 : 8;

  const handleJumpExample = (ex: TermBookExample, el: HTMLElement | null) => {
    onJumped?.();
    const citation = { phrase: ex.matched_text, search: true };
    if (ex.edition_id !== activeEditionId) {
      void jumpToEditionPage(ex.edition_id, ex.page_num, citation, el);
    } else {
      jumpToPage(ex.page_num, null, "primary", citation, el);
    }
  };

  const handleJumpAligned = (el: HTMLElement | null) => {
    if (!result?.target_edition_id || !result.target_pages.length) return;
    onJumped?.();
    const pg = result.target_pages[0];
    const phrase = result.matched_terms[0] || undefined;
    const citation = phrase ? { phrase, search: true } : undefined;
    if (result.target_edition_id !== activeEditionId) {
      void jumpToEditionPage(result.target_edition_id, pg, citation, el);
    } else {
      jumpToPage(pg, null, "primary", citation, el);
    }
  };

  const alignedPageBadge = result?.target_page_labels.length
    ? result.target_page_labels.length === 1
      ? `p.${result.target_page_labels[0]}`
      : `pp.${result.target_page_labels[0]}–${result.target_page_labels[result.target_page_labels.length - 1]}`
    : "";

  const displayAlignedText =
    showFullAligned || !result?.matched_sentence
      ? result?.aligned_text ?? ""
      : result.matched_sentence;
  const displayAlignedSpans =
    showFullAligned || !result?.matched_sentence
      ? result?.aligned_spans ?? []
      : result.sentence_spans;

  const hasContent =
    Boolean(result?.aligned_text) ||
    Boolean(result?.examples.length) ||
    Boolean(result?.matched_terms.length);

  if (!loading && !error && !hasContent && !result?.notice) {
    return null;
  }

  return (
    <div
      data-term-context-card={variant}
      className={
        isPopover
          ? "w-full min-h-0 shrink rounded-sm border px-2.5 py-2 text-xs space-y-2 shadow-sm max-h-[280px] overflow-y-auto"
          : "rounded-sm border px-2.5 py-2.5 text-xs space-y-2.5 mb-2"
      }
      style={{
        borderColor: "var(--border-hairline)",
        backgroundColor: "var(--bg-elevated)",
        color: "var(--text-primary)",
      }}
      onMouseUp={(e) => e.stopPropagation()}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="inline-flex items-center gap-1.5 font-medium text-[var(--text-primary)]">
          <BookOpen size={12} style={{ color: "var(--accent-gold)" }} />
          <span>{isPopover ? "对齐原词与例句" : "原段定位与跨页例句"}</span>
          {loading && <Loader2 size={11} className="animate-spin text-[var(--text-secondary)]" />}
        </span>
        <span className={muted + " shrink-0"}>零 AI</span>
      </div>

      {error && <p role="alert" className="text-[11px] text-[var(--accent-vermilion)]">{error}</p>}

      {result && (
        <>
          {result.matched_terms.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5">
              {result.matched_terms.slice(0, 4).map((term) => {
                const cand = result.candidates.find(
                  (c) =>
                    c.matched_in_segment &&
                    c.canonical_term.toLowerCase() ===
                      (result.aligned_spans.find((sp) => sp.matched_text === term)?.canonical_term.toLowerCase() ?? "")
                );
                const diffForm =
                  cand && cand.canonical_term.toLowerCase() !== term.toLowerCase()
                    ? cand.canonical_term
                    : "";
                return (
                  <span
                    key={term}
                    className="inline-flex items-baseline gap-1 rounded-[2px] border px-1.5 py-0.5 font-term text-[11px]"
                    style={{
                      borderColor: "color-mix(in srgb, var(--accent-gold) 45%, var(--border-hairline))",
                      backgroundColor: "var(--accent-gold-soft)",
                      color: "var(--text-primary)",
                    }}
                  >
                    <strong className="font-semibold">{term}</strong>
                    {diffForm && (
                      <span className="text-[10px] text-[var(--text-secondary)]">
                        (← {diffForm})
                      </span>
                    )}
                  </span>
                );
              })}
            </div>
          )}

          {result.aligned_text && (
            <div
              className="rounded-[2px] border-l-2 pl-2.5 py-1 space-y-1"
              style={{
                borderColor: "var(--accent-gold)",
                backgroundColor: "var(--bg-canvas)",
              }}
            >
              <div className="flex items-center justify-between gap-2 text-[10px] text-[var(--text-secondary)]">
                <button
                  type="button"
                  className={link + " !text-[10px]"}
                  onClick={(e) => handleJumpAligned(e.currentTarget)}
                >
                  {result.target_edition_label || "对照原版"} {alignedPageBadge}
                </button>
                {result.matched_sentence &&
                  result.aligned_text.length > result.matched_sentence.length + 12 && (
                    <button
                      type="button"
                      className="inline-flex items-center gap-0.5 cursor-pointer hover:text-[var(--text-primary)]"
                      onClick={() => setShowFullAligned((v) => !v)}
                    >
                      {showFullAligned ? (
                        <>
                          收起原句 <ChevronUp size={10} />
                        </>
                      ) : (
                        <>
                          展开全段 <ChevronDown size={10} />
                        </>
                      )}
                    </button>
                  )}
              </div>
              <p className="font-editorial text-[12px] leading-relaxed break-words">
                {renderHighlightedSpans(displayAlignedText, displayAlignedSpans)}
              </p>
            </div>
          )}

          {result.notice && !result.matched_terms.length && (
            <p className={muted + " leading-relaxed"}>{result.notice}</p>
          )}

          {result.examples.length > 0 && (
            <div className="space-y-1.5 pt-1 border-t border-[var(--border-hairline)]">
              <div className="flex items-center justify-between text-[10px] text-[var(--text-secondary)]">
                <span>
                  本书其他例句（{result.examples_edition_label || "当前版"} · 共 {result.examples_total} 处）
                </span>
              </div>
              <div className="space-y-1.5">
                {result.examples.slice(0, maxExamplesShown).map((ex) => (
                  <button
                    key={`${ex.edition_id}-${ex.segment_id}`}
                    type="button"
                    data-term-example-item="true"
                    onClick={(e) => handleJumpExample(ex, e.currentTarget)}
                    className="block w-full text-left cursor-pointer rounded-[2px] border px-2 py-1.5 transition-colors hover:bg-[var(--bg-hover)] space-y-0.5"
                    style={{
                      borderColor: "var(--border-hairline)",
                      backgroundColor: "var(--bg-canvas)",
                    }}
                  >
                    <div className="flex items-center justify-between gap-2 text-[10px]">
                      <span className="font-index text-[var(--accent-gold)]">
                        {ex.edition_label} p.{ex.page_label || ex.page_num}
                      </span>
                      <span className="font-term text-[var(--text-secondary)] truncate">
                        {ex.matched_text}
                      </span>
                    </div>
                    <p className="text-[11px] leading-relaxed line-clamp-2 break-words text-[var(--text-primary)]">
                      {renderExampleSnippet(ex)}
                    </p>
                    {ex.paired_snippet && (
                      <p className="text-[10px] leading-snug line-clamp-1 break-words text-[var(--text-secondary)]">
                        {ex.paired_page_num ? `[p.${ex.paired_page_num}] ` : ""}
                        {ex.paired_snippet}
                      </p>
                    )}
                  </button>
                ))}
              </div>
            </div>
          )}

          {isPopover && onExpandToSidebar && (
            <div className="flex justify-end pt-0.5">
              <button type="button" className={link} onClick={onExpandToSidebar}>
                {result.examples_total > maxExamplesShown
                  ? `在右侧展开全部 ${result.examples_total} 条例句 ›`
                  : "在右侧术语速查中展开 ›"}
              </button>
            </div>
          )}
        </>
      )}
    </div>
  );
}
