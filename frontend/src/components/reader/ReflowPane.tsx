import { BookOpenCheck, ChevronDown, ChevronUp, CornerUpLeft, FileImage, X } from "lucide-react";
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { api } from "../../api/client";
import type { CitationTarget } from "../../store/readerStore";
import { getEffectivePageCount, makeParallelKey, useReaderStore, type ParallelBlockState } from "../../store/readerStore";
import { buildCodePointToUtf16Table, mapCodePointRange } from "../../utils/unicodeOffsets";
import {
  highlightEditionId,
  type DocSlot,
  type GlossaryEntry,
  type HighlightItem,
  type InlineNoteItem,
  type InlineStyleSpan,
  type ParallelSegmentMatch,
  type ReflowBlock,
  type ReflowPage,
  type SelectionContext,
} from "../../types/bookpack";
import { EvidenceBadge, PageAnchor } from "../common/EvidenceBadge";
import { useReflowFullPageBreaks, useReflowScholiaDisplay, useReflowTermHints } from "../common/ReadingSettings";
import { isImeEvent } from "../../utils/ime";
import { watchOcrRevisions } from "./usePageOcr";
import { QuickDefinition } from "./Dictionary";
import { anchorSelectionPopover, TermContextCard } from "./TermContextCard";
import { anchorNotePopover, InlineNotePopover, type InlineNoteAnchor } from "./InlineNotePopover";
import { ParallelBlockCard } from "./ParallelBlockCard";
import { ParagraphScholia, type ScholiaDraftContext } from "./ParagraphScholia";
import { StudyTools, type StudyDraftPrefill, type StudyHandle } from "./StudyTools";

interface AnchorRect {
  left: number;
  top: number;
  width: number;
  height: number;
}

interface PopoverState {
  x: number;
  y: number;
  below: boolean;
  width: number;
  maxHeight: number;
  anchorRect: AnchorRect;
  selection: SelectionContext;
  fromParallelCard?: boolean;
}

interface ActiveScholiaComposer {
  key: string;
  pageNum: number;
  blockId: string;
  segmentId?: string | null;
  context: ScholiaDraftContext;
}

type InlineNoteState =
  | { mode: "create"; anchor: InlineNoteAnchor; selection: SelectionContext }
  | { mode: "inspect"; anchor: InlineNoteAnchor; highlight: HighlightItem };

interface HighlightToastState {
  highlight: HighlightItem;
  x: number;
  y: number;
  below: boolean;
}

interface TextSpanMark {
  start: number;
  end: number;
  kind: "citation" | "highlight" | "noteref" | "noteback" | "term";
  note?: InlineNoteItem;
  term?: GlossaryEntry;
  highlight?: HighlightItem;
  isHighlightTail?: boolean;
}

interface FloatingBox {
  x: number;
  y: number;
  below: boolean;
  width: number;
}

interface NotePopoverState extends FloatingBox {
  pageNum: number;
  note: InlineNoteItem;
  pinned: boolean;
}

interface TermPopoverState extends FloatingBox {
  blockId: string;
  entry: GlossaryEntry;
  segmentId?: string;
  pageNum?: number;
}

interface TermMatcher {
  pattern: string;
  ascii: boolean;
  entry: GlossaryEntry;
}

function splitTermForms(raw: string): string[] {
  return Array.from(new Set(raw.split(/\s*[/;；、]\s*/).map((s) => s.trim()).filter(Boolean)));
}

function buildTermMatchers(glossary: GlossaryEntry[] | undefined): TermMatcher[] {
  if (!glossary?.length) return [];
  const rawList: TermMatcher[] = [];
  const seenPattern = new Set<string>();
  for (const entry of glossary) {
    const forms = [entry.standard_zh, ...splitTermForms(entry.original_term)];
    for (const f of forms) {
      const clean = f.trim();
      if (clean.length < 2) continue;
      const key = clean.toLowerCase();
      if (seenPattern.has(key)) continue;
      seenPattern.add(key);
      rawList.push({
        pattern: clean,
        ascii: /^[\x00-\x7f]+$/.test(clean),
        entry,
      });
    }
  }
  rawList.sort((a, b) => b.pattern.length - a.pattern.length);
  return rawList;
}

function isWordBoundary(text: string, start: number, end: number): boolean {
  const before = start > 0 ? text[start - 1] : "";
  const after = end < text.length ? text[end] : "";
  return !/[A-Za-z0-9]/.test(before) && !/[A-Za-z0-9]/.test(after);
}

function collectBlockSpans(
  text: string,
  kind: ReflowBlock["kind"],
  blockId: string,
  baseSpans: TextSpanMark[],
  notes: InlineNoteItem[],
  termMatchers: TermMatcher[]
): TextSpanMark[] {
  const candidates: TextSpanMark[] = [...baseSpans];
  const leadOffset = text.length - text.trimStart().length;
  for (const note of notes) {
    if (note.source === "endnote_backref") {
      if (note.block_id && note.block_id !== blockId) continue;
      if (text.startsWith(note.raw_marker, leadOffset)) {
        candidates.push({
          start: leadOffset,
          end: leadOffset + note.raw_marker.length,
          kind: "noteback",
          note,
        });
      }
      continue;
    }
    if (kind === "footnote") continue;
    if (note.char_start != null && note.char_end != null) {
      if (note.block_id && note.block_id !== blockId) continue;
      const cpTable = buildCodePointToUtf16Table(text);
      const [s, e] = mapCodePointRange(text.length, note.char_start, note.char_end, cpTable);
      if (e > s && s >= 0 && e <= text.length) {
        candidates.push({
          start: s,
          end: e,
          kind: "noteref",
          note,
        });
      }
      continue;
    }
    let from = 0;
    while (from < text.length) {
      const idx = text.indexOf(note.raw_marker, from);
      if (idx < 0) break;
      candidates.push({
        start: idx,
        end: idx + note.raw_marker.length,
        kind: "noteref",
        note,
      });
      from = idx + note.raw_marker.length;
    }
  }
  if (kind !== "footnote" && termMatchers.length > 0) {
    const lowerText = text.toLowerCase();
    const matchedIds = new Set<string>();
    for (const m of termMatchers) {
      if (matchedIds.has(m.entry.id)) continue;
      const needle = m.ascii ? m.pattern.toLowerCase() : m.pattern;
      const haystack = m.ascii ? lowerText : text;
      let from = 0;
      while (from < haystack.length) {
        const idx = haystack.indexOf(needle, from);
        if (idx < 0) break;
        const end = idx + m.pattern.length;
        if (!m.ascii || isWordBoundary(text, idx, end)) {
          candidates.push({ start: idx, end, kind: "term", term: m.entry });
          matchedIds.add(m.entry.id);
          break;
        }
        from = idx + 1;
      }
    }
  }
  const rank: Record<TextSpanMark["kind"], number> = {
    citation: 0,
    highlight: 1,
    noteref: 2,
    noteback: 2,
    term: 3,
  };
  candidates.sort((a, b) => {
    if (rank[a.kind] !== rank[b.kind]) return rank[a.kind] - rank[b.kind];
    if (a.start !== b.start) return a.start - b.start;
    return b.end - a.end;
  });
  const accepted: TextSpanMark[] = [];
  for (const s of candidates) {
    if (accepted.some((a) => !(s.end <= a.start || s.start >= a.end))) continue;
    accepted.push(s);
  }
  accepted.sort((a, b) => a.start - b.start);
  return accepted;
}

function anchorFloatingBox(rect: DOMRect): FloatingBox {
  const width = Math.min(344, window.innerWidth - 24);
  const x = Math.max(
    width / 2 + 12,
    Math.min(window.innerWidth - width / 2 - 12, rect.left + rect.width / 2)
  );
  const spaceAbove = rect.top - 56;
  const spaceBelow = window.innerHeight - rect.bottom - 16;
  const below = spaceAbove < 270 && spaceBelow >= spaceAbove;
  const y = below
    ? Math.min(window.innerHeight - 24, rect.bottom + 8)
    : Math.max(56, rect.top - 8);
  return { x, y, below, width };
}

function findNormalizedSpan(text: string, needle: string): [number, number] | null {
  const cleanNeedle = needle.trim();
  if (cleanNeedle.length < 2) return null;
  const direct = text.indexOf(cleanNeedle);
  if (direct >= 0) return [direct, direct + cleanNeedle.length];

  // Build whitespace-stripped index map back to original string offsets.
  const chars: string[] = [];
  const origIdx: number[] = [];
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (!/\s/.test(ch)) {
      chars.push(ch.toLowerCase());
      origIdx.push(i);
    }
  }
  const compactText = chars.join("");
  const compactNeedle = cleanNeedle.replace(/\s+/g, "").toLowerCase();
  if (compactNeedle.length < 2) return null;
  const pos = compactText.indexOf(compactNeedle);
  if (pos < 0) return null;
  const start = origIdx[pos];
  const end = origIdx[pos + compactNeedle.length - 1] + 1;
  return [start, end];
}

// Work only with book text. Page furniture and marker labels have no offsets.
function pageMarks(page: ReflowPage, highlights: HighlightItem[], citation?: CitationTarget) {
  const byBlock = new Map<string, TextSpanMark[]>();
  if (!citation && !highlights.length) return byBlock;
  const blocks = [...page.blocks.filter(b => b.kind !== "footnote"), ...page.blocks.filter(b => b.kind === "footnote")];
  const text = blocks.map(b => b.text).join("\n");
  function add(needle: string, kind: TextSpanMark["kind"], rects?: number[][], highlight?: HighlightItem) {
    // Prefer the exact block(s) selected in reflow when a phrase repeats.
    // PDF selections use finer rectangles, so retain the text fallback.
    const first = rects?.[0];
    const index = first?.length === 4 ? blocks.findIndex(b => b.bbox.every((v, i) => v === first[i])) : -1;
    let match: [number, number] | null = null;
    if (index >= 0 && rects) {
      const local = findNormalizedSpan(blocks.slice(index, index + rects.length).map(b => b.text).join("\n"), needle);
      if (local) {
        const base = blocks.slice(0, index).reduce((n, b) => n + b.text.length + 1, 0);
        match = [base + local[0], base + local[1]];
      }
    }
    match ??= findNormalizedSpan(text, needle);
    if (!match) return false;
    let offset = 0;
    const added: { blockId: string; mark: TextSpanMark }[] = [];
    for (const block of blocks) {
      if (offset >= match[1]) break;
      const start = Math.max(0, match[0] - offset);
      const end = Math.min(block.text.length, match[1] - offset);
      if (start < end) {
        added.push({
          blockId: block.block_id,
          mark: { start, end, kind, highlight },
        });
      }
      offset += block.text.length + 1;
    }
    if (kind === "highlight" && added.length > 0) {
      added[added.length - 1].mark.isHighlightTail = true;
    }
    for (const entry of added) {
      const marks = byBlock.get(entry.blockId) ?? [];
      marks.push(entry.mark);
      byBlock.set(entry.blockId, marks);
    }
    return true;
  }
  if (citation && !citation.unverified && (!citation.ocrRevision || citation.ocrRevision === page.ocr_revision)) {
    const candidates = [citation.phrase, ...(citation.altPhrases ?? [])];
    let matched = false;
    for (const candidate of candidates) {
      if (add(candidate, "citation")) {
        matched = true;
        break;
      }
    }
    if (!matched && citation.search) {
      const raw = citation.phrase.trim();
      if (/^[\u4e00-\u9fff]{4}$/.test(raw)) {
        const variants: string[] = [];
        for (const sep of ["的", "之"]) {
          variants.push(raw.slice(0, 2) + sep + raw.slice(2));
          variants.push(raw.slice(0, 1) + sep + raw.slice(1));
          variants.push(raw.slice(0, 3) + sep + raw.slice(3));
        }
        for (const variant of variants) {
          if (add(variant, "citation")) break;
        }
      }
    }
  }
  for (const h of highlights) {
    if (h.text && (!h.ocr_revision || h.ocr_revision === page.ocr_revision)) add(h.text, "highlight", h.rects, h);
  }
  return byBlock;
}

function renderStyledSlice(
  text: string,
  rangeStart: number,
  rangeEnd: number,
  styles: InlineStyleSpan[] | undefined,
  keyPrefix: string
): React.ReactNode {
  const slice = text.slice(rangeStart, rangeEnd);
  if (!styles?.length || rangeEnd <= rangeStart) return slice;
  const local = styles
    .map((sp) => ({
      start: Math.max(rangeStart, sp.start),
      end: Math.min(rangeEnd, sp.end),
      style: sp.style,
    }))
    .filter((sp) => sp.end > sp.start);
  if (!local.length) return slice;

  const pts = new Set<number>([rangeStart, rangeEnd]);
  for (const sp of local) {
    pts.add(sp.start);
    pts.add(sp.end);
  }
  const sortedPts = Array.from(pts).sort((a, b) => a - b);
  const out: React.ReactNode[] = [];
  for (let i = 0; i < sortedPts.length - 1; i++) {
    const a = sortedPts[i];
    const b = sortedPts[i + 1];
    if (b <= a) continue;
    let node: React.ReactNode = text.slice(a, b);
    const active = new Set(
      local.filter((sp) => sp.start <= a && sp.end >= b).map((sp) => sp.style)
    );
    const key = `${keyPrefix}-${a}-${b}`;
    if (active.has("code")) node = <code key={`${key}-c`} className="reflow-inline-code">{node}</code>;
    if (active.has("sub")) node = <sub key={`${key}-sub`}>{node}</sub>;
    if (active.has("sup")) node = <sup key={`${key}-sup`}>{node}</sup>;
    if (active.has("em")) node = <em key={`${key}-em`}>{node}</em>;
    if (active.has("strong")) node = <strong key={`${key}-st`}>{node}</strong>;
    out.push(node);
  }
  return out;
}

function renderMarkedText(
  text: string,
  spans: TextSpanMark[],
  citationNonce: number,
  pageNum: number,
  blockId: string,
  activeNote: NotePopoverState | null,
  activeTerm: TermPopoverState | null,
  onHoverNote: (el: HTMLElement, pageNum: number, note: InlineNoteItem) => void,
  onLeaveNote: () => void,
  onClickNote: (el: HTMLElement, pageNum: number, note: InlineNoteItem) => void,
  onClickBackref: (note: InlineNoteItem) => void,
  onClickTerm: (el: HTMLElement, blockId: string, entry: GlossaryEntry) => void,
  onClickHighlight: (el: HTMLElement, hl: HighlightItem) => void,
  inlineStyles?: InlineStyleSpan[]
): React.ReactNode {
  const cpTable = buildCodePointToUtf16Table(text);
  const utf16Styles = inlineStyles?.length
    ? inlineStyles.map((sp) => {
        const [start, end] = mapCodePointRange(text.length, sp.start, sp.end, cpTable);
        return { ...sp, start, end };
      })
    : inlineStyles;

  if (!spans.length) return renderStyledSlice(text, 0, text.length, utf16Styles, blockId);

  const out: React.ReactNode[] = [];
  let cursor = 0;
  spans.forEach((m, idx) => {
    if (m.start > cursor) {
      out.push(renderStyledSlice(text, cursor, m.start, utf16Styles, `${blockId}-g${idx}`));
    }
    const slice = renderStyledSlice(text, m.start, m.end, utf16Styles, `${blockId}-m${idx}`);
    if (m.kind === "citation") {
      out.push(
        <mark key={`c-${idx}-${citationNonce}`} data-reflow-citation="true">
          {slice}
        </mark>
      );
    } else if (m.kind === "highlight" && m.highlight) {
      const hl = m.highlight;
      const hasNote = Boolean(hl.note?.trim() || hl.study?.translation?.trim());
      out.push(
        <mark
          key={`h-${idx}-${hl.highlight_id}`}
          data-reflow-highlight="true"
          data-highlight-id={hl.highlight_id}
          data-highlight-color={hl.color}
          data-has-note={hasNote ? "true" : undefined}
          data-highlight-tail={m.isHighlightTail ? "true" : undefined}
          title={hasNote ? "点击查看或编辑批注" : "点击补写笔记或改色"}
          onClick={(e) => {
            const sel = window.getSelection();
            if (sel && !sel.isCollapsed && sel.toString().trim()) return;
            e.stopPropagation();
            onClickHighlight(e.currentTarget, hl);
          }}
        >
          {slice}
        </mark>
      );
    } else if (m.kind === "noteref" && m.note) {
      const note = m.note;
      const expanded = activeNote?.note.label === note.label && activeNote?.pageNum === pageNum;
      out.push(
        <button
          key={`n-${idx}-${note.label}`}
          type="button"
          className="reflow-noteref"
          data-note-label={note.label}
          aria-label={`查看注释 ${note.label}`}
          aria-expanded={expanded}
          onMouseEnter={(e) => onHoverNote(e.currentTarget, pageNum, note)}
          onMouseLeave={onLeaveNote}
          onMouseUp={(e) => e.stopPropagation()}
          onClick={(e) => {
            e.stopPropagation();
            onClickNote(e.currentTarget, pageNum, note);
          }}
        >
          {slice}
        </button>
      );
    } else if (m.kind === "noteback" && m.note) {
      const note = m.note;
      out.push(
        <button
          key={`nb-${idx}-${note.label}`}
          type="button"
          className="reflow-noteback"
          data-note-backref={note.label}
          aria-label={`注 ${note.label}，返回正文第 ${note.target_page} 页`}
          title={`返回正文 p.${note.target_page}${note.body_marker ? ` · ${note.body_marker}` : ""}`}
          onMouseEnter={(e) => onHoverNote(e.currentTarget, pageNum, note)}
          onMouseLeave={onLeaveNote}
          onMouseUp={(e) => e.stopPropagation()}
          onClick={(e) => {
            e.stopPropagation();
            onClickBackref(note);
          }}
        >
          {slice}
        </button>
      );
    } else if (m.kind === "term" && m.term) {
      const entry = m.term;
      const expanded = activeTerm?.entry.id === entry.id && activeTerm?.blockId === blockId;
      out.push(
        <button
          key={`t-${idx}-${entry.id}`}
          type="button"
          className="reflow-term"
          data-term-id={entry.id}
          aria-label={`术语：${entry.standard_zh}`}
          aria-expanded={expanded}
          onMouseUp={(e) => e.stopPropagation()}
          onClick={(e) => {
            e.stopPropagation();
            onClickTerm(e.currentTarget, blockId, entry);
          }}
        >
          {slice}
        </button>
      );
    } else {
      out.push(slice);
    }
    cursor = m.end;
  });
  if (cursor < text.length) {
    out.push(renderStyledSlice(text, cursor, text.length, inlineStyles, `${blockId}-tail`));
  }
  return out;
}

const CJK_RE = /[\u4e00-\u9fff]/;

interface ViewportAnchor {
  pageNum: number;
  blockId?: string;
  relTop: number;
}

function computeVisiblePage(container: HTMLElement): number | null {
  const cRect = container.getBoundingClientRect();
  const sections = container.querySelectorAll<HTMLElement>("[data-reflow-page]");
  if (!sections.length) return null;
  let bestPage: number | null = null;
  let bestPx = -1;
  let bestDist = Infinity;
  for (const sec of sections) {
    const pg = Number(sec.dataset.reflowPage);
    if (!pg) continue;
    const r = sec.getBoundingClientRect();
    const vis = Math.max(0, Math.min(r.bottom, cRect.bottom) - Math.max(r.top, cRect.top));
    const dist = Math.abs(r.top - (cRect.top + 32));
    if (vis > bestPx + 4 || (Math.abs(vis - bestPx) <= 4 && dist < bestDist)) {
      bestPx = vis;
      bestDist = dist;
      bestPage = pg;
    }
  }
  return bestPage;
}

function captureViewportAnchor(container: HTMLElement): ViewportAnchor | null {
  const cRect = container.getBoundingClientRect();
  const pageNum = computeVisiblePage(container);
  if (!pageNum) return null;
  const sec = container.querySelector<HTMLElement>(`[data-reflow-page="${pageNum}"]`);
  if (!sec) return null;
  const sRect = sec.getBoundingClientRect();
  if (sRect.top - cRect.top >= -24) {
    return { pageNum, relTop: sRect.top - cRect.top };
  }
  const blocks = sec.querySelectorAll<HTMLElement>("[data-block-id]");
  for (const blk of blocks) {
    const bRect = blk.getBoundingClientRect();
    if (bRect.bottom > cRect.top + 4 && blk.dataset.blockId) {
      return { pageNum, blockId: blk.dataset.blockId, relTop: bRect.top - cRect.top };
    }
  }
  return { pageNum, relTop: sRect.top - cRect.top };
}

function getFirstDomPageNum(container: HTMLElement): number | null {
  const first = container.querySelector<HTMLElement>("[data-reflow-page]");
  if (!first) return null;
  const pg = Number(first.dataset.reflowPage);
  return pg > 0 ? pg : null;
}

function canHorizontallyScrollOnly(target: EventTarget | null, stopAt: HTMLElement): boolean {
  let node = target instanceof Element ? target : null;
  while (node && node !== stopAt) {
    if (node instanceof HTMLElement && node.scrollWidth > node.clientWidth + 1) {
      const style = getComputedStyle(node);
      if (style.overflowX === "auto" || style.overflowX === "scroll") {
        return true;
      }
    }
    node = node.parentElement;
  }
  return false;
}

export function ReflowPane({
  study,
  bookId,
  slot = "primary",
  editionId = "primary",
  dockLeft = false,
  onSwitchToPdf,
}: {
  study: React.RefObject<StudyHandle | null>;
  bookId: string;
  slot?: DocSlot;
  editionId?: string;
  dockLeft?: boolean;
  onSwitchToPdf: (pageNum: number) => void;
}) {
  const manifest = useReaderStore(s => s.manifest);
  const prelude = useReaderStore(s => s.prelude);
  const panes = useReaderStore(s => s.panes);
  const highlights = useReaderStore(s => s.highlights);
  const pendingJump = useReaderStore(s => s.pendingJump);
  const jumpReturn = useReaderStore(s => s.jumpReturn);
  const editions = useReaderStore(s => s.editions);
  const compareEditionId = useReaderStore(s => s.compareEditionId);
  const interleavedMode = useReaderStore(s => s.interleavedMode);
  const parallelStates = useReaderStore(s => s.parallelStates);
  const parallelRevision = useReaderStore(s => s.parallelRevision);
  const contentRevision = useReaderStore(s => s.contentRevision);
  const termHintsEnabled = useReflowTermHints();
  const fullPageBreaks = useReflowFullPageBreaks();
  const scholiaDisplay = useReflowScholiaDisplay();
  const { setCurrentPage, setActiveSelection, setRightCollapsed, setActiveRightTab,
    setDictionaryQuery, setDictionaryContext, jumpToPage, jumpToEditionPage, refreshHighlights, setJumpReturn,
    setSegmentParallelState, bumpParallelRevision } = useReaderStore.getState();

  const handleOpenSourcePage = useCallback(
    async (targetEdId: string, targetPage: number) => {
      try {
        const ok = await jumpToEditionPage(targetEdId, targetPage);
        if (ok) onSwitchToPdf(targetPage);
      } catch {
        // Navigation errors should not crash the reader pane.
      }
    },
    [jumpToEditionPage, onSwitchToPdf]
  );

  const paneState = panes[slot] ?? panes.primary;
  const doc =
    editionId !== "primary"
      ? manifest?.editions?.find((e) => e.edition_id === editionId)?.doc
      : slot === "primary"
        ? manifest?.primary_doc
        : manifest?.companion_doc;
  const isMarkdown = doc?.source_type === "markdown";
  const isEpub = doc?.source_type === "epub" || isMarkdown;
  const hasOverlay = Boolean(!isEpub && doc?.reflow_overlay);
  const hasMappedOverlay = Boolean(hasOverlay && doc?.reflow_overlay?.page_mapped);
  const pageCount = getEffectivePageCount(doc, "reflow");
  const compareSummary = editions.find(
    (e) =>
      e.edition_id === compareEditionId &&
      e.edition_id !== editionId &&
      (editionId === "primary" || e.edition_id === "primary")
  );
  const canCompare = Boolean(compareEditionId && compareSummary);
  const compareShort = compareSummary?.short_label ?? "";
  const comparePageCount = compareSummary?.page_count ?? pageCount;

  const containerRef = useRef<HTMLDivElement | null>(null);
  const cacheRef = useRef<Map<number, ReflowPage>>(new Map());
  const suppressObserverUntil = useRef<number>(0);
  const programmaticScrollUntilRef = useRef<number>(0);
  const viewportAnchorRef = useRef<ViewportAnchor | null>(null);
  const blockScrollAnchorRef = useRef<{ selector: string; prevTop: number } | null>(null);
  const scrollSyncRafRef = useRef<number | null>(null);
  const userScrolledNonceRef = useRef<number>(0);
  const activeJumpRef = useRef<typeof pendingJump>(null);

  const initialCenter = paneState.currentPage || 1;
  const [windowRange, setWindowRange] = useState<[number, number]>(() => [
    Math.max(1, initialCenter - 2),
    Math.min(pageCount, initialCenter + 8),
  ]);
  const [pages, setPages] = useState<ReflowPage[]>([]);
  const [parallelStateData, setParallelStateData] = useState<{
    key: string;
    map: Record<string, ParallelSegmentMatch>;
    error: string | null;
    covered: number | null;
    total: number | null;
  }>({ key: "", map: {}, error: null, covered: null, total: null });
  const [parallelLoading, setParallelLoading] = useState(false);
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [popover, setPopover] = useState<PopoverState | null>(null);
  const [inlineNote, setInlineNote] = useState<InlineNoteState | null>(null);
  const [inlineNoteDirty, setInlineNoteDirty] = useState(false);
  const [scholiaExpandedMap, setScholiaExpandedMap] = useState<Record<string, boolean>>({});
  const [activeScholiaComposer, setActiveScholiaComposer] = useState<ActiveScholiaComposer | null>(null);
  const [highlightToast, setHighlightToast] = useState<HighlightToastState | null>(null);
  const [notePopover, setNotePopover] = useState<NotePopoverState | null>(null);
  const [termPopover, setTermPopover] = useState<TermPopoverState | null>(null);
  const hoverTimerRef = useRef<number | null>(null);
  const closeHoverTimerRef = useRef<number | null>(null);
  const [dismissedNonce, setDismissedNonce] = useState<number>(0);

  const clearHoverTimers = useCallback(() => {
    if (hoverTimerRef.current !== null) {
      window.clearTimeout(hoverTimerRef.current);
      hoverTimerRef.current = null;
    }
    if (closeHoverTimerRef.current !== null) {
      window.clearTimeout(closeHoverTimerRef.current);
      closeHoverTimerRef.current = null;
    }
  }, []);

  useEffect(() => () => clearHoverTimers(), [clearHoverTimers]);

  useEffect(() => {
    if (!notePopover && !termPopover) return;
    const closeAll = () => {
      clearHoverTimers();
      setNotePopover(null);
      setTermPopover(null);
    };
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as Element | null;
      if (!target) return;
      if (
        target.closest("[data-note-popover]") ||
        target.closest("[data-term-popover]") ||
        target.closest(".reflow-noteref") ||
        target.closest(".reflow-noteback") ||
        target.closest(".reflow-term")
      ) {
        return;
      }
      closeAll();
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || isImeEvent(e)) return;
      e.preventDefault();
      e.stopPropagation();
      closeAll();
    };
    document.addEventListener("pointerdown", onPointerDown);
    window.addEventListener("keydown", onKeyDown, true);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown, true);
    };
  }, [notePopover, termPopover, clearHoverTimers]);

  // Alt+Left returns to body paragraph after jumping to a footnote/endnote page.
  useEffect(() => {
    if (!jumpReturn || paneState.currentPage === jumpReturn.fromPage) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (!e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || e.key !== "ArrowLeft") return;
      if (isImeEvent(e)) return;
      const active = document.activeElement;
      if (
        active instanceof HTMLElement &&
        (active.tagName === "INPUT" ||
          active.tagName === "TEXTAREA" ||
          active.tagName === "SELECT" ||
          active.isContentEditable)
      ) {
        return;
      }
      e.preventDefault();
      const origin = jumpReturn;
      setJumpReturn(null);
      jumpToPage(
        origin.fromPage,
        null,
        slot,
        origin.rawMarker ? { phrase: origin.rawMarker, search: true } : undefined
      );
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [jumpReturn, paneState.currentPage, setJumpReturn, jumpToPage, slot]);

  // Dismiss reflow selection toolbar on resize, outside click, or non-IME Escape.
  useEffect(() => {
    if (!popover) return;
    const close = () => setPopover(null);
    const onPointerDown = (e: PointerEvent) => {
      if (!(e.target instanceof Element && e.target.closest("[data-selection-tools]"))) {
        close();
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || isImeEvent(e)) return;
      e.preventDefault();
      e.stopPropagation();
      close();
      window.getSelection()?.removeAllRanges();
    };
    window.addEventListener("resize", close);
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown, true);
    return () => {
      window.removeEventListener("resize", close);
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown, true);
    };
  }, [popover]);

  // A prior PDF jump may predate manual scrolling before the mode switch.
  const staleOpeningNonce = useRef(pendingJump?.pageNum !== initialCenter ? pendingJump?.nonce : undefined);
  const activeJump = pendingJump?.docSlot === slot && pendingJump.nonce !== staleOpeningNonce.current
    ? pendingJump : null;
  const citationBannerVisible =
    Boolean(activeJump?.citation?.phrase) && dismissedNonce !== activeJump?.nonce;

  const handledJumpRef = useRef<number>(0);
  const mountedAnchorRef = useRef(false);
  const priorityJumpRef = useRef<{ page: number; needNext: boolean } | null>(null);
  const pendingShortJumpRef = useRef<{ nonce: number; pageNum: number; desiredTop: number } | null>(null);
  activeJumpRef.current = activeJump;

  const applyProgrammaticScroll = useCallback((el: HTMLElement, deltaY: number, suppressMs: number) => {
    programmaticScrollUntilRef.current = performance.now() + 120;
    suppressObserverUntil.current = Math.max(suppressObserverUntil.current, Date.now() + suppressMs);
    el.scrollTop += deltaY;
  }, []);

  const syncVisiblePageNow = useCallback(() => {
    const el = containerRef.current;
    if (!el) return;
    const best = computeVisiblePage(el);
    if (!best) return;
    const cur = useReaderStore.getState().panes[slot]?.currentPage || 1;
    if (best !== cur) setCurrentPage(slot, best);
  }, [slot, setCurrentPage]);

  const markUserScrollIntent = useCallback(() => {
    suppressObserverUntil.current = 0;
    pendingShortJumpRef.current = null;
    const jump = activeJumpRef.current;
    if (jump && handledJumpRef.current !== jump.nonce) {
      userScrolledNonceRef.current = jump.nonce;
    }
  }, []);

  useEffect(() => () => {
    if (scrollSyncRafRef.current !== null) {
      window.cancelAnimationFrame(scrollSyncRafRef.current);
      scrollSyncRafRef.current = null;
    }
  }, []);

  // Reset cache cleanly on book or edition switch.
  useEffect(() => {
    clearHoverTimers();
    cacheRef.current = new Map();
    setPages([]);
    setParallelStateData({ key: "", map: {}, error: null, covered: null, total: null });
    setPopover(null);
    setInlineNote(null);
    setActiveScholiaComposer(null);
    setScholiaExpandedMap({});
    setHighlightToast(null);
    setNotePopover(null);
    setTermPopover(null);
    setLoadError(null);
    viewportAnchorRef.current = null;
    blockScrollAnchorRef.current = null;
    mountedAnchorRef.current = false;
    handledJumpRef.current = 0;
    userScrolledNonceRef.current = 0;
    priorityJumpRef.current = null;
    pendingShortJumpRef.current = null;
    const cur = useReaderStore.getState().panes[slot]?.currentPage || 1;
    const start = Math.max(1, cur - 2);
    const end = Math.min(pageCount, cur + 8);
    setWindowRange(range => range[0] === start && range[1] === end ? range : [start, end]);
  }, [bookId, slot, editionId, pageCount, clearHoverTimers]);

  // The next page also depends on the corrected page's sentence ending.
  useEffect(() => watchOcrRevisions((book, page, revEdition = "primary") => {
    if (book !== bookId || slot !== "primary" || revEdition !== editionId) return;
    cacheRef.current.delete(page);
    cacheRef.current.delete(page + 1);
    if (page <= windowRange[1] && page + 1 >= windowRange[0]) {
      setPopover(null);
      setRevision(value => value + 1);
    }
  }), [bookId, slot, editionId, windowRange]);

  // Fetch missing pages inside windowRange and materialize ordered slice.
  useEffect(() => {
    const controller = new AbortController();
    const [start, end] = windowRange;
    const clampedStart = Math.max(1, Math.min(start, pageCount));
    const clampedEnd = Math.min(pageCount, Math.max(clampedStart, end));

    const materialize = () => {
      const list: ReflowPage[] = [];
      for (let p = clampedStart; p <= clampedEnd; p++) {
        const hit = cacheRef.current.get(p);
        if (hit) list.push(hit);
      }
      // Far jumps discard the old range. Keep only pages still rendered.
      for (const n of cacheRef.current.keys()) {
        if (n < clampedStart || n > clampedEnd) cacheRef.current.delete(n);
      }
      // Element-level viewport anchoring: only capture when genuinely prepending pages above the current view
      // and no jump is still awaiting initial positioning. Appending pages below never shifts the anchor.
      const curJump = activeJumpRef.current;
      const hasUnhandledJump = Boolean(
        curJump &&
        handledJumpRef.current !== curJump.nonce &&
        userScrolledNonceRef.current !== curJump.nonce
      );
      const container = containerRef.current;
      if (!hasUnhandledJump && container && list.length > 0) {
        const firstDomPage = getFirstDomPageNum(container);
        if (firstDomPage !== null && list[0].page_num < firstDomPage) {
          viewportAnchorRef.current = captureViewportAnchor(container);
        }
      }
      setPages(list);
    };

    const missing: number[] = [];
    for (let p = clampedStart; p <= clampedEnd; p++) {
      if (!cacheRef.current.has(p)) missing.push(p);
    }
    if (!missing.length) {
      setLoading(false);
      setLoadError(null);
      materialize();
      return;
    }

    setLoading(true);
    setLoadError(null);

    const fetchBatches = async () => {
      const prio = priorityJumpRef.current;
      priorityJumpRef.current = null;
      const fetchedSet = new Set<number>();

      if (prio && prio.page >= clampedStart && prio.page <= clampedEnd && missing.length > 2) {
        const prioEnd = prio.needNext ? Math.min(pageCount, prio.page + 1) : prio.page;
        if (missing.includes(prio.page)) {
          const prioFetched = await api.getReflowPages(
            bookId,
            prio.page,
            prioEnd,
            slot,
            controller.signal,
            editionId !== "primary" ? editionId : undefined
          );
          if (controller.signal.aborted) return;
          for (const pg of prioFetched) {
            cacheRef.current.set(pg.page_num, pg);
            fetchedSet.add(pg.page_num);
          }
          if (!controller.signal.aborted) {
            materialize();
            setLoading(false);
          }
        }
      }

      const remaining = fetchedSet.size ? missing.filter((p) => !fetchedSet.has(p)) : missing;
      if (!remaining.length) return;
      for (let i = 0; i < remaining.length;) {
        const cur = remaining[i++];
        let batchEnd = cur;
        while (remaining[i] === batchEnd + 1 && batchEnd - cur < 29) batchEnd = remaining[i++];
        const fetched = await api.getReflowPages(
          bookId,
          cur,
          batchEnd,
          slot,
          controller.signal,
          editionId !== "primary" ? editionId : undefined
        );
        if (controller.signal.aborted) return;
        for (const pg of fetched) {
          cacheRef.current.set(pg.page_num, pg);
        }
      }
      if (!controller.signal.aborted) {
        materialize();
      }
    };

    void fetchBatches()
      .catch((err) => {
        if (!controller.signal.aborted) {
          viewportAnchorRef.current = null;
          setLoadError(err instanceof Error ? err.message : "重排内容加载失败");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });

    return () => {
      controller.abort();
    };
  }, [bookId, slot, editionId, windowRange, pageCount, revision]);

  // Invalidate mounted reflow cache when background OCR advances or completes.
  useEffect(() => {
    if (contentRevision === 0) return;
    cacheRef.current.clear();
    setPopover(null);
    setRevision((v) => v + 1);
  }, [contentRevision]);

  // Fetch parallel alignment matches for the currently materialized pages.
  const currentPairKey =
    canCompare && compareEditionId ? `${bookId}::${editionId}::${compareEditionId}` : "";
  useEffect(() => {
    if (!canCompare || !compareEditionId || pages.length === 0) {
      setParallelStateData({ key: "", map: {}, error: null, covered: null, total: null });
      setParallelLoading(false);
      return;
    }
    let cancelled = false;
    const pairKey = `${bookId}::${editionId}::${compareEditionId}`;
    const lo = pages[0].page_num;
    const hi = pages[pages.length - 1].page_num;
    setParallelStateData({ key: pairKey, map: {}, error: null, covered: null, total: null });
    setParallelLoading(true);
    void api
      .getParallelSegments(bookId, compareEditionId, lo, hi, editionId)
      .then((res) => {
        if (cancelled) return;
        const next: Record<string, ParallelSegmentMatch> = {};
        for (const m of res.matches) {
          next[m.source_segment_id] = m;
        }
        setParallelStateData({
          key: pairKey,
          map: next,
          error: null,
          covered: res.target_ocr_covered_pages ?? null,
          total: res.target_total_pages ?? null,
        });
      })
      .catch((err) => {
        if (!cancelled) {
          setParallelStateData({
            key: pairKey,
            map: {},
            error: err instanceof Error ? err.message : "加载对照段落失败",
            covered: null,
            total: null,
          });
        }
      })
      .finally(() => {
        if (!cancelled) setParallelLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [bookId, editionId, compareEditionId, canCompare, pages, parallelRevision]);

  const activeParallelMap =
    parallelStateData.key === currentPairKey ? parallelStateData.map : {};
  const activeParallelError =
    parallelStateData.key === currentPairKey ? parallelStateData.error : null;
  const activeParallelCovered =
    parallelStateData.key === currentPairKey ? parallelStateData.covered : null;
  const activeParallelTotal =
    parallelStateData.key === currentPairKey ? parallelStateData.total : null;
  const effectiveParallelLoading =
    parallelLoading ||
    (Boolean(canCompare && compareEditionId && pages.length) && parallelStateData.key !== currentPairKey);

  // Unified pre-paint positioning: jumps, element-level prepend anchoring, initial mount, and parallel toggle.
  useLayoutEffect(() => {
    const el = containerRef.current;

    if (activeJump && handledJumpRef.current !== activeJump.nonce) {
      if (userScrolledNonceRef.current === activeJump.nonce) {
        handledJumpRef.current = activeJump.nonce;
        viewportAnchorRef.current = null;
        pendingShortJumpRef.current = null;
      } else {
        const target = Math.max(1, Math.min(pageCount, activeJump.pageNum));
        const [wStart, wEnd] = windowRange;
        if (
          target < wStart ||
          target > wEnd ||
          (activeJump.citation?.segments && target === wEnd && wEnd < pageCount)
        ) {
          viewportAnchorRef.current = null;
          pendingShortJumpRef.current = null;
          suppressObserverUntil.current = Date.now() + 600;
          priorityJumpRef.current = {
            page: target,
            needNext: Boolean(activeJump.citation?.segments),
          };
          setWindowRange([Math.max(1, target - 2), Math.min(pageCount, target + 8)]);
          return;
        }
        if (el) {
          const section = el.querySelector<HTMLElement>(`[data-reflow-page="${target}"]`);
          const needNextReady =
            !activeJump.citation?.segments ||
            target >= pageCount ||
            Boolean(el.querySelector(`[data-reflow-page="${target + 1}"]`));
          if (section && needNextReady) {
            viewportAnchorRef.current = null;
            handledJumpRef.current = activeJump.nonce;
            mountedAnchorRef.current = true;
            const mark = section.querySelector<HTMLElement>('[data-reflow-citation="true"]');
            const anchorEl = mark ?? section;
            const cRect = el.getBoundingClientRect();
            const aRect = anchorEl.getBoundingClientRect();
            const desiredTop = mark ? el.clientHeight * 0.35 : 12;
            const delta = aRect.top - cRect.top - desiredTop;
            applyProgrammaticScroll(el, delta, 450);
            const actualRelTop = anchorEl.getBoundingClientRect().top - el.getBoundingClientRect().top;
            if (Math.abs(actualRelTop - desiredTop) > 8 && !mark) {
              pendingShortJumpRef.current = { nonce: activeJump.nonce, pageNum: target, desiredTop };
            } else {
              pendingShortJumpRef.current = null;
            }
            const cur = useReaderStore.getState().panes[slot]?.currentPage || 1;
            if (cur !== target) setCurrentPage(slot, target);
          }
        }
      }
    } else if (
      pendingShortJumpRef.current &&
      activeJump &&
      pendingShortJumpRef.current.nonce === activeJump.nonce &&
      userScrolledNonceRef.current !== activeJump.nonce &&
      el
    ) {
      const sj = pendingShortJumpRef.current;
      const section = el.querySelector<HTMLElement>(`[data-reflow-page="${sj.pageNum}"]`);
      if (section) {
        const delta = (section.getBoundingClientRect().top - el.getBoundingClientRect().top) - sj.desiredTop;
        if (Math.abs(delta) > 1) {
          applyProgrammaticScroll(el, delta, 450);
        }
        const actualRelTop = section.getBoundingClientRect().top - el.getBoundingClientRect().top;
        if (Math.abs(actualRelTop - sj.desiredTop) <= 8 || pages.length >= windowRange[1] - windowRange[0] + 1) {
          pendingShortJumpRef.current = null;
        }
        const cur = useReaderStore.getState().panes[slot]?.currentPage || 1;
        if (cur !== sj.pageNum) setCurrentPage(slot, sj.pageNum);
      }
      viewportAnchorRef.current = null;
    } else if (viewportAnchorRef.current && el) {
      const anchor = viewportAnchorRef.current;
      const targetEl = anchor.blockId
        ? el.querySelector<HTMLElement>(`[data-reflow-page="${anchor.pageNum}"] [data-block-id="${anchor.blockId}"]`) ??
          el.querySelector<HTMLElement>(`[data-reflow-page="${anchor.pageNum}"]`)
        : el.querySelector<HTMLElement>(`[data-reflow-page="${anchor.pageNum}"]`);
      if (targetEl) {
        const delta = (targetEl.getBoundingClientRect().top - el.getBoundingClientRect().top) - anchor.relTop;
        if (Math.abs(delta) > 0.5) {
          applyProgrammaticScroll(el, delta, 250);
        }
      }
      viewportAnchorRef.current = null;
    } else if (!mountedAnchorRef.current && pages.length && !activeJump && el) {
      const target = el.querySelector<HTMLElement>(`[data-reflow-page="${initialCenter}"]`);
      if (target) {
        mountedAnchorRef.current = true;
        const delta = target.getBoundingClientRect().top - el.getBoundingClientRect().top - 12;
        applyProgrammaticScroll(el, delta, 400);
      }
    }

    const blkAnchor = blockScrollAnchorRef.current;
    if (blkAnchor && el) {
      const targetEl = el.querySelector<HTMLElement>(blkAnchor.selector);
      if (targetEl) {
        const diff = targetEl.getBoundingClientRect().top - blkAnchor.prevTop;
        if (Math.abs(diff) > 1) {
          applyProgrammaticScroll(el, diff, 250);
        }
      }
      blockScrollAnchorRef.current = null;
    }
  }, [activeJump, pages, windowRange, pageCount, initialCenter, parallelStates, interleavedMode, parallelStateData, scholiaExpandedMap, activeScholiaComposer, scholiaDisplay, slot, setCurrentPage, applyProgrammaticScroll]);

  // Track visible page by maximum visible pixel height to keep TOC, page box, and progress synced.
  useEffect(() => {
    const container = containerRef.current;
    if (!container || !pages.length) return;
    const obs = new IntersectionObserver(
      () => {
        if (Date.now() < suppressObserverUntil.current) return;
        syncVisiblePageNow();
      },
      { root: container, threshold: [0, 0.15, 0.4, 0.7] }
    );
    const sections = container.querySelectorAll<HTMLElement>("[data-reflow-page]");
    sections.forEach((sec) => obs.observe(sec));
    return () => obs.disconnect();
  }, [pages, syncVisiblePageNow]);

  const highlightsByPage = useMemo(() => {
    const map: Record<number, HighlightItem[]> = {};
    const targetEdition = editionId !== "primary" ? editionId : slot;
    for (const h of highlights) {
      if (highlightEditionId(h) !== targetEdition) continue;
      (map[h.page_num] ??= []).push(h);
    }
    return map;
  }, [highlights, slot, editionId]);

  const segmentEdges = useMemo(() => {
    const edges = new Map<string, { first: string; last: string }>();
    for (const pg of pages) {
      for (const blk of pg.blocks) {
        if (blk.kind === "footnote" || !blk.segment_id) continue;
        const blkKey = `${pg.page_num}:${blk.block_id}`;
        const prev = edges.get(blk.segment_id);
        if (!prev) {
          edges.set(blk.segment_id, { first: blkKey, last: blkKey });
        } else {
          prev.last = blkKey;
        }
      }
    }
    return edges;
  }, [pages]);

  const captureBlockAnchor = useCallback((selector: string) => {
    const el = containerRef.current;
    if (!el) return;
    const targetEl = el.querySelector<HTMLElement>(selector);
    if (targetEl) {
      blockScrollAnchorRef.current = {
        selector,
        prevTop: targetEl.getBoundingClientRect().top,
      };
    }
  }, []);

  const updateSegmentStateWithAnchor = useCallback(
    (segmentId: string, nextState: ParallelBlockState) => {
      if (!compareEditionId) return;
      captureBlockAnchor(`[data-segment-id="${segmentId}"]`);
      setSegmentParallelState(makeParallelKey(editionId, segmentId, compareEditionId), nextState);
    },
    [captureBlockAnchor, compareEditionId, editionId, setSegmentParallelState]
  );

  const toggleScholiaWithAnchor = useCallback(
    (pageNum: number, blockId: string, nextExpanded: boolean) => {
      captureBlockAnchor(`[data-reflow-page="${pageNum}"] [data-block-id="${blockId}"]`);
      setScholiaExpandedMap((prev) => ({ ...prev, [`${pageNum}:${blockId}`]: nextExpanded }));
    },
    [captureBlockAnchor]
  );

  const openScholiaComposer = useCallback(
    (
      pageNum: number,
      blockId: string,
      segmentId: string | null | undefined,
      selection: SelectionContext | null
    ) => {
      captureBlockAnchor(`[data-reflow-page="${pageNum}"] [data-block-id="${blockId}"]`);
      const key = `${pageNum}:${blockId}`;
      setScholiaExpandedMap((prev) => ({ ...prev, [key]: true }));
      setInlineNote(null);
      setNotePopover(null);
      setTermPopover(null);
      setHighlightToast(null);
      setActiveScholiaComposer({
        key,
        pageNum,
        blockId,
        segmentId: segmentId ?? null,
        context: { selection },
      });
    },
    [captureBlockAnchor]
  );

  const handleAskScholium = useCallback(
    (hl: HighlightItem, blockText: string, pageNum: number, blockId: string, segmentId?: string | null) => {
      const selText = hl.text.trim() || blockText.trim().slice(0, 160);
      setActiveSelection({
        doc_slot: editionId === "companion" ? "companion" : "primary",
        edition_id: editionId !== "primary" ? editionId : undefined,
        block_id: hl.block_id ?? blockId,
        segment_id: hl.segment_id ?? segmentId ?? undefined,
        page_num: hl.page_num || pageNum,
        selected_text: selText,
        rects: hl.rects ?? [],
        ocr_revision: hl.ocr_revision ?? undefined,
      });
      setRightCollapsed(false);
      setActiveRightTab("qa");
    },
    [editionId, setActiveRightTab, setActiveSelection, setRightCollapsed]
  );

  // A cross-page citation is valid only if both supplied segments match.
  const citations = useMemo(() => {
    const matches = new Map<number, CitationTarget>();
    if (!citationBannerVisible || !activeJump?.citation) return matches;
    const { citation, pageNum } = activeJump;
    if (citation.unverified) return matches;
    if (!citation.segments) {
      matches.set(pageNum, citation);
      return matches;
    }
    for (const [i, phrase] of citation.segments.entries()) {
      const pg = pages.find(page => page.page_num === pageNum + i);
      if (!pg || pg.source !== "native" ||
          !findNormalizedSpan(pg.blocks.map(b => b.text).join("\n"), phrase)) {
        matches.clear();
        break;
      }
      matches.set(pg.page_num, { phrase });
    }
    return matches;
  }, [activeJump, citationBannerVisible, pages]);

  const termMatchers = useMemo(
    () => (termHintsEnabled ? buildTermMatchers(prelude?.glossary) : []),
    [termHintsEnabled, prelude?.glossary]
  );

  const scheduleHoverNote = useCallback(
    (el: HTMLElement, pageNum: number, note: InlineNoteItem) => {
      clearHoverTimers();
      hoverTimerRef.current = window.setTimeout(() => {
        const box = anchorFloatingBox(el.getBoundingClientRect());
        setTermPopover(null);
        setNotePopover((cur) => (cur?.pinned ? cur : { ...box, pageNum, note, pinned: false }));
      }, 160);
    },
    [clearHoverTimers]
  );

  const cancelHoverNote = useCallback(() => {
    if (hoverTimerRef.current !== null) {
      window.clearTimeout(hoverTimerRef.current);
      hoverTimerRef.current = null;
    }
    closeHoverTimerRef.current = window.setTimeout(() => {
      setNotePopover((cur) => (cur && !cur.pinned ? null : cur));
    }, 200);
  }, []);

  const handleClickNote = useCallback(
    (el: HTMLElement, pageNum: number, note: InlineNoteItem) => {
      clearHoverTimers();
      setTermPopover(null);
      setPopover(null);
      setNotePopover((cur) => {
        if (cur?.pinned && cur.pageNum === pageNum && cur.note.label === note.label) return null;
        return { ...anchorFloatingBox(el.getBoundingClientRect()), pageNum, note, pinned: true };
      });
    },
    [clearHoverTimers]
  );

  const handleClickTerm = useCallback(
    (el: HTMLElement, blockId: string, entry: GlossaryEntry) => {
      clearHoverTimers();
      setNotePopover(null);
      setPopover(null);
      setInlineNote(null);
      const segId = el.closest<HTMLElement>("[data-segment-id]")?.dataset.segmentId || undefined;
      const pgNum = Number(el.closest<HTMLElement>("[data-reflow-page]")?.dataset.reflowPage) || undefined;
      setTermPopover((cur) => {
        if (cur?.blockId === blockId && cur.entry.id === entry.id) return null;
        return { ...anchorFloatingBox(el.getBoundingClientRect()), blockId, entry, segmentId: segId, pageNum: pgNum };
      });
    },
    [clearHoverTimers]
  );

  const handleClickBackref = useCallback(
    (note: InlineNoteItem) => {
      clearHoverTimers();
      setNotePopover(null);
      setTermPopover(null);
      setPopover(null);
      setInlineNote(null);
      setJumpReturn(null);
      jumpToPage(
        note.target_page,
        null,
        slot,
        note.body_marker ? { phrase: note.body_marker, search: true } : undefined
      );
    },
    [clearHoverTimers, jumpToPage, setJumpReturn, slot]
  );

  const handleClickHighlight = useCallback(
    (el: HTMLElement, hl: HighlightItem) => {
      const sel = window.getSelection();
      if (sel && !sel.isCollapsed && sel.toString().trim()) return;
      clearHoverTimers();
      setPopover(null);
      setNotePopover(null);
      setTermPopover(null);
      setHighlightToast(null);
      setInlineNote((cur) => {
        if (cur?.mode === "inspect" && cur.highlight.highlight_id === hl.highlight_id) return null;
        return {
          mode: "inspect",
          highlight: hl,
          anchor: anchorNotePopover(el.getBoundingClientRect()),
        };
      });
    },
    [clearHoverTimers]
  );

  const activeInlineNote = useMemo(() => {
    if (!inlineNote) return null;
    if (inlineNote.mode === "create") return inlineNote;
    const latest = highlights.find((h) => h.highlight_id === inlineNote.highlight.highlight_id);
    return latest ? { ...inlineNote, highlight: latest } : null;
  }, [inlineNote, highlights]);

  useEffect(() => {
    if (!highlightToast) return;
    const timer = window.setTimeout(() => setHighlightToast(null), 2600);
    return () => window.clearTimeout(timer);
  }, [highlightToast]);

  const { marksByPage, targetPageLoaded, targetPageCitationMatched } = useMemo(() => {
    const map = new Map<number, Map<string, TextSpanMark[]>>();
    let loaded = false;
    let matched = false;
    for (const pg of pages) {
      const cit = citations.get(pg.page_num);
      const pgMarks = pageMarks(pg, highlightsByPage[pg.page_num] ?? [], cit);
      map.set(pg.page_num, pgMarks);
      if (activeJump && pg.page_num === activeJump.pageNum) {
        loaded = true;
        for (const list of pgMarks.values()) {
          if (list.some((m) => m.kind === "citation")) {
            matched = true;
            break;
          }
        }
      }
    }
    return {
      marksByPage: map,
      targetPageLoaded: loaded,
      targetPageCitationMatched: matched,
    };
  }, [pages, citations, highlightsByPage, activeJump]);

  const scholiaByPageBlock = useMemo(() => {
    const out = new Map<string, HighlightItem[]>();
    const push = (pageNum: number, blockId: string, hl: HighlightItem) => {
      const k = `${pageNum}:${blockId}`;
      const list = out.get(k);
      if (list) list.push(hl);
      else out.set(k, [hl]);
    };

    for (const pg of pages) {
      const bodyBlocks = pg.blocks.filter((b) => b.kind !== "footnote");
      if (!bodyBlocks.length) continue;
      const bodyIds = new Set(bodyBlocks.map((b) => b.block_id));
      const lastBlockBySeg = new Map<string, string>();
      for (const b of bodyBlocks) {
        if (b.segment_id) lastBlockBySeg.set(b.segment_id, b.block_id);
      }
      const pgMarks = marksByPage.get(pg.page_num);
      const tailBlockByHl = new Map<string, string>();
      const anyBlockByHl = new Map<string, string>();
      if (pgMarks) {
        for (const [blkId, spans] of pgMarks.entries()) {
          if (!bodyIds.has(blkId)) continue;
          for (const sp of spans) {
            if (sp.kind !== "highlight" || !sp.highlight) continue;
            const hid = sp.highlight.highlight_id;
            if (!anyBlockByHl.has(hid)) anyBlockByHl.set(hid, blkId);
            if (sp.isHighlightTail) tailBlockByHl.set(hid, blkId);
          }
        }
      }

      const pgHighlights = highlightsByPage[pg.page_num] ?? [];
      for (const h of pgHighlights) {
        const hasScholiaContent = Boolean(h.note?.trim() || h.study?.translation?.trim());
        if (!hasScholiaContent) continue;
        if (h.ocr_revision && h.ocr_revision !== pg.ocr_revision) continue;

        let targetBlockId: string | undefined;
        if (h.block_id && bodyIds.has(h.block_id)) {
          targetBlockId = h.block_id;
        } else if (h.segment_id && lastBlockBySeg.has(h.segment_id)) {
          targetBlockId = lastBlockBySeg.get(h.segment_id);
        } else if (tailBlockByHl.has(h.highlight_id)) {
          targetBlockId = tailBlockByHl.get(h.highlight_id);
        } else if (anyBlockByHl.has(h.highlight_id)) {
          targetBlockId = anyBlockByHl.get(h.highlight_id);
        }
        if (targetBlockId) {
          push(pg.page_num, targetBlockId, h);
        }
      }
    }
    return out;
  }, [pages, highlightsByPage, marksByPage]);

  const loadEarlier = useCallback(() => {
    if (windowRange[0] <= 1 || loading) return;
    setWindowRange(([s, e]) => [Math.max(1, s - 10), e]);
  }, [windowRange, loading]);

  const loadMore = useCallback(() => {
    if (windowRange[1] >= pageCount || loading) return;
    setWindowRange(([s, e]) => [s, Math.min(pageCount, e + 10)]);
  }, [windowRange, pageCount, loading]);

  const handleMouseUp = (event: React.MouseEvent) => {
    const targetEl = event.target as Element;
    if (
      targetEl.closest("[data-selection-tools]") ||
      targetEl.closest("[data-parallel-controls]") ||
      targetEl.closest("[data-scholia-controls]")
    ) {
      return;
    }
    setSaveError("");
    setPopover(null);
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || !sel.rangeCount || !containerRef.current) return;
    const txt = sel.toString().trim();
    if (txt.length < 2) return;

    const range = sel.getRangeAt(0);
    const node = range.commonAncestorContainer;
    const el = node.nodeType === Node.ELEMENT_NODE ? (node as Element) : node.parentElement;
    if (!el || !containerRef.current.contains(el)) return;

    const parallelCardEl = el.closest<HTMLElement>("[data-parallel-card][data-parallel-edition]");
    let pgNum = 0;
    let selEditionId: string | undefined = editionId !== "primary" ? editionId : undefined;
    let selBlockId: string | undefined;
    let selSegmentId: string | undefined;
    let rects: number[][] = [];
    let ocrRevision: string | undefined;
    let fromParallelCard = false;

    if (parallelCardEl) {
      fromParallelCard = true;
      const targetParaEl = el.closest<HTMLElement>("[data-target-segment-id]");
      pgNum =
        Number(targetParaEl?.dataset.targetPage) ||
        Number(parallelCardEl.dataset.parallelPage) ||
        1;
      selEditionId = parallelCardEl.dataset.parallelEdition || undefined;
      selSegmentId =
        targetParaEl?.dataset.targetSegmentId ||
        parallelCardEl.dataset.segmentId ||
        undefined;
    } else {
      const pageEl = el.closest<HTMLElement>("[data-reflow-page]");
      if (!pageEl) return;
      pgNum = Number(pageEl.dataset.reflowPage);
      if (!pgNum) return;

      const hitBlocks = Array.from(pageEl.querySelectorAll<HTMLElement>("[data-block-bbox]"))
        .filter((block) => range.intersectsNode(block));
      rects = hitBlocks.map((block) => JSON.parse(block.dataset.blockBbox!) as number[]);
      if (!rects.length) return;
      ocrRevision = pageEl.dataset.ocrRevision || undefined;
      const lastHitBlock = hitBlocks.at(-1);
      selBlockId =
        el.closest<HTMLElement>("[data-block-id]")?.dataset.blockId ||
        lastHitBlock?.dataset.blockId ||
        undefined;
      selSegmentId =
        el.closest<HTMLElement>("[data-segment-id]")?.dataset.segmentId ||
        lastHitBlock?.closest<HTMLElement>("[data-segment-id]")?.dataset.segmentId ||
        undefined;
    }

    const rawRects = Array.from(range.getClientRects()).filter((r) => r.width > 1 && r.height > 1);
    const first = rawRects[0] ?? range.getBoundingClientRect();
    const last = rawRects.at(-1) ?? first;
    const pane = containerRef.current.getBoundingClientRect();
    const hasContextCard = txt.length <= 32 && !/[\r\n]/.test(txt);
    const pos = anchorSelectionPopover(first, last, pane, hasContextCard);
    setPopover({
      ...pos,
      fromParallelCard,
      anchorRect: {
        left: first.left,
        top: first.top,
        width: Math.max(24, first.width),
        height: Math.max(16, last.bottom - first.top),
      },
      selection: {
        doc_slot: slot,
        edition_id: selEditionId,
        block_id: selBlockId,
        segment_id: selSegmentId,
        page_num: pgNum,
        selected_text: txt,
        ocr_revision: ocrRevision,
        rects,
      },
    });
  };

  const handleAskSelection = () => {
    if (!popover) return;
    setActiveSelection(popover.selection);
    setRightCollapsed(false);
    setActiveRightTab("qa");
    setPopover(null);
    window.getSelection()?.removeAllRanges();
  };

  const handleSaveHighlight = async () => {
    if (!popover || saving) return;
    const savedAnchor = popover.anchorRect;
    setSaving(true);
    let created: HighlightItem;
    try {
      created = await api.addHighlight(bookId, {
        doc_slot: popover.selection.doc_slot,
        edition_id:
          popover.selection.edition_id ??
          (editionId !== "primary" ? editionId : undefined),
        block_id: popover.selection.block_id ?? undefined,
        segment_id: popover.selection.segment_id ?? undefined,
        page_num: popover.selection.page_num,
        text: popover.selection.selected_text,
        rects: popover.selection.rects,
        ocr_revision: popover.selection.ocr_revision,
        note: "",
        color: "gold",
      });
      await refreshHighlights(bookId);
    } catch (error) {
      if (useReaderStore.getState().activeBookId === bookId) {
        setSaveError(error instanceof Error ? error.message : "高亮保存失败");
      }
      return;
    } finally {
      setSaving(false);
    }
    if (useReaderStore.getState().activeBookId === bookId) {
      const box = anchorNotePopover(
        new DOMRect(savedAnchor.left, savedAnchor.top, savedAnchor.width, savedAnchor.height),
        60
      );
      setPopover(null);
      window.getSelection()?.removeAllRanges();
      setHighlightToast({ highlight: created, x: box.x, y: box.y, below: box.below });
    }
  };

  const openInlineCreate = () => {
    if (!popover) return;
    const r = popover.anchorRect;
    setNotePopover(null);
    setTermPopover(null);
    setHighlightToast(null);
    setInlineNote({
      mode: "create",
      selection: popover.selection,
      anchor: anchorNotePopover(new DOMRect(r.left, r.top, r.width, r.height)),
    });
    setPopover(null);
    window.getSelection()?.removeAllRanges();
  };

  const openScholiaFromPopover = () => {
    if (!popover || popover.fromParallelCard) return;
    const sel = popover.selection;
    const blkId = sel.block_id;
    if (!blkId) {
      openInlineCreate();
      return;
    }
    openScholiaComposer(sel.page_num, blkId, sel.segment_id, sel);
    setPopover(null);
    window.getSelection()?.removeAllRanges();
  };

  const studySelection = (section: "选段翻译" | "记录想法", prefill?: StudyDraftPrefill) => {
    if (!popover && !prefill) return;
    const sel = popover?.selection;
    if (sel) study.current?.(section, sel, prefill);
    setPopover(null);
    window.getSelection()?.removeAllRanges();
  };

  const handleSearchTerm = () => {
    if (!popover) return;
    const sel = popover.selection;
    setDictionaryContext({
      sourceEditionId: sel.edition_id ?? editionId,
      sourceSegmentId: sel.segment_id ?? undefined,
      sourcePageNum: sel.page_num,
      targetEditionId: compareEditionId ?? undefined,
    });
    setDictionaryQuery(sel.selected_text.trim().slice(0, 100));
    setRightCollapsed(false);
    setActiveRightTab("glossary");
    setPopover(null);
    window.getSelection()?.removeAllRanges();
  };

  return (
    <>
      <StudyTools
        control={study}
        pdf={null}
        page={paneState.currentPage}
        connect={() => {
          useReaderStore.getState().requestConnection();
        }}
      />

      {citationBannerVisible && activeJump?.citation?.phrase ? (
        <div
          role="group"
          aria-label="页内引文定位"
          className="citation-strip flex shrink-0 items-center justify-center gap-2 px-3 py-2 text-xs whitespace-nowrap"
        >
          <span className="citation-quote min-w-0 truncate" title={activeJump.citation.phrase}>
            {activeJump.citation.phrase}
          </span>
          <span className="font-index text-[11px]" style={{ color: "var(--text-muted)" }}>
            p.{activeJump.pageNum}
            {targetPageLoaded && !targetPageCitationMatched ? " · 未见精确字面，已定位到该页" : ""}
          </span>
          {!isEpub && (
            <button
              type="button"
              onClick={() => onSwitchToPdf(activeJump.pageNum)}
              className="cursor-pointer underline whitespace-nowrap"
              style={{ color: "var(--accent-gold)" }}
            >
              核对原页
            </button>
          )}
          <button
            type="button"
            aria-label="关闭引文定位"
            className="cursor-pointer p-1"
            onClick={() => setDismissedNonce(activeJump.nonce)}
          >
            ×
          </button>
        </div>
      ) : null}

      {jumpReturn && paneState.currentPage !== jumpReturn.fromPage ? (
        <div
          data-return-origin-bar="true"
          role="group"
          aria-label="返回原正文"
          className="flex shrink-0 items-center justify-center gap-2.5 border-b px-3 py-1.5 text-xs whitespace-nowrap"
          style={{
            borderColor: "var(--border-hairline)",
            backgroundColor: "var(--bg-elevated)",
            color: "var(--text-secondary)",
          }}
        >
          <span className="hidden sm:inline" style={{ color: "var(--text-muted)" }}>
            已从正文 p.{jumpReturn.fromPage} 跳至注释页
          </span>
          <button
            type="button"
            onClick={() => {
              const origin = jumpReturn;
              setJumpReturn(null);
              jumpToPage(
                origin.fromPage,
                null,
                slot,
                origin.rawMarker ? { phrase: origin.rawMarker, search: true } : undefined
              );
            }}
            className="inline-flex items-center gap-1.5 cursor-pointer font-medium hover:underline"
            style={{ color: "var(--accent-vermilion)" }}
          >
            <CornerUpLeft size={12} />
            <span>
              返回正文 p.{jumpReturn.fromPage}
              {jumpReturn.label ? ` · 注 ${jumpReturn.label}` : ""}
            </span>
          </button>
          <span className="hidden sm:inline font-index text-[10px] opacity-70" style={{ color: "var(--text-muted)" }}>
            Alt+←
          </span>
          <button
            type="button"
            aria-label="关闭返回提示"
            onClick={() => setJumpReturn(null)}
            className="cursor-pointer p-0.5 text-[var(--text-muted)] hover:text-[var(--text-primary)]"
          >
            ×
          </button>
        </div>
      ) : null}

      <div
        ref={containerRef}
        onWheel={(e) => {
          if (Math.abs(e.deltaY) >= Math.abs(e.deltaX) && Math.abs(e.deltaY) > 0) {
            if (!canHorizontallyScrollOnly(e.target, e.currentTarget) || Math.abs(e.deltaY) > Math.abs(e.deltaX)) {
              markUserScrollIntent();
            }
          }
        }}
        onTouchMove={() => markUserScrollIntent()}
        onScroll={(e) => {
          if (e.target !== e.currentTarget) return;
          if (popover) setPopover(null);
          if (notePopover) setNotePopover(null);
          if (termPopover) setTermPopover(null);
          if (highlightToast) setHighlightToast(null);
          if (inlineNote?.mode === "inspect" && !inlineNoteDirty) setInlineNote(null);
          if (performance.now() > programmaticScrollUntilRef.current) {
            markUserScrollIntent();
            if (scrollSyncRafRef.current === null) {
              scrollSyncRafRef.current = window.requestAnimationFrame(() => {
                scrollSyncRafRef.current = null;
                syncVisiblePageNow();
              });
            }
          }
        }}
        onMouseUp={handleMouseUp}
        className="reflow-desk relative min-h-0 flex-1 overflow-auto"
        aria-busy={loading}
        style={{ backgroundColor: "var(--reader-desk)", overflowAnchor: "none" }}
      >
        <div className="reflow-sheet space-y-6" data-dock={dockLeft ? "left" : "center"}>
          {windowRange[0] > 1 && (
            <div className="flex justify-center">
              <button
                type="button"
                disabled={loading}
                onClick={loadEarlier}
                className="inline-flex items-center gap-1 border px-3 py-1 text-xs rounded-[2px] cursor-pointer disabled:opacity-50"
                style={{
                  borderColor: "var(--border-hairline)",
                  color: "var(--text-secondary)",
                  backgroundColor: "var(--bg-surface)",
                }}
              >
                <ChevronUp size={13} />
                加载前几页（至第 {windowRange[0] - 1} 页）
              </button>
            </div>
          )}

          {loadError ? (
            <div
              className="border p-4 text-xs space-y-2"
              style={{
                borderColor: "var(--accent-vermilion)",
                backgroundColor: "var(--bg-surface)",
              }}
            >
              <p className="font-semibold" style={{ color: "var(--accent-vermilion)" }}>
                重排加载失败
              </p>
              <p role="alert">{loadError}</p>
              <button type="button" className="underline" onClick={() => setRevision(v => v + 1)}>重试</button>
            </div>
          ) : pages.length === 0 && loading ? (
            <div className="py-16 text-center font-index text-xs" style={{ color: "var(--text-muted)" }}>
              正在按结构重排学术正文…
            </div>
          ) : (
            <div className="reflow-prose space-y-8">
              {pages.map((pg, pgIdx) => {
                const marks = marksByPage.get(pg.page_num) ?? new Map<string, TextSpanMark[]>();
                const bodyBlocks = pg.blocks.filter((b) => b.kind !== "footnote");
                const footnotes = pg.blocks.filter((b) => b.kind === "footnote");
                const pgNotes = pg.notes ?? [];
                const prevPg = pgIdx > 0 ? pages[pgIdx - 1] : null;
                const prevBodyBlocks = prevPg ? prevPg.blocks.filter((b) => b.kind !== "footnote") : [];
                const prevLastBody = prevBodyBlocks.length > 0 ? prevBodyBlocks[prevBodyBlocks.length - 1] : null;
                const firstBody = bodyBlocks.length > 0 ? bodyBlocks[0] : null;
                const isSeamlessContinuation =
                  !fullPageBreaks &&
                  pg.source !== "scan_only" &&
                  prevPg !== null &&
                  prevPg.source !== "scan_only" &&
                  prevPg.page_num === pg.page_num - 1 &&
                  Boolean(
                    firstBody &&
                    (firstBody.continued_from_prev ||
                      (firstBody.segment_id &&
                        prevLastBody?.segment_id &&
                        firstBody.segment_id === prevLastBody.segment_id))
                  );

                const renderBlock = (blk: ReflowBlock) => {
                  const label = blk.margin_markers?.join(" · ");
                  const spans = collectBlockSpans(
                    blk.text,
                    blk.kind,
                    blk.block_id,
                    marks.get(blk.block_id) ?? [],
                    pgNotes,
                    termMatchers
                  );
                  const content = (
                    <>
                      {label && (
                        <span
                          className="reflow-margin select-none"
                          role="note"
                          aria-label={`原书边码 ${label}`}
                          data-margin-markers={label}
                        />
                      )}
                      {renderMarkedText(
                        blk.text,
                        spans,
                        activeJump?.nonce ?? 0,
                        pg.page_num,
                        blk.block_id,
                        notePopover,
                        termPopover,
                        scheduleHoverNote,
                        cancelHoverNote,
                        handleClickNote,
                        handleClickBackref,
                        handleClickTerm,
                        handleClickHighlight,
                        blk.inline_styles
                      )}
                    </>
                  );
                  const commonProps = {
                    "data-block-id": blk.block_id,
                    "data-block-bbox": JSON.stringify(blk.bbox),
                  };

                  const segId = blk.kind !== "footnote" ? blk.segment_id ?? null : null;
                  const parallelEnabled = Boolean(segId && canCompare && compareEditionId);
                  const blkKey = `${pg.page_num}:${blk.block_id}`;
                  const blockScholia =
                    blk.kind !== "footnote" ? scholiaByPageBlock.get(blkKey) ?? [] : [];
                  const composerHere = activeScholiaComposer?.key === blkKey;
                  const scholiaExpanded =
                    composerHere ||
                    (scholiaExpandedMap[blkKey] ?? (scholiaDisplay === "expanded" && blockScholia.length > 0));
                  const edge = segId ? segmentEdges.get(segId) : undefined;
                  const isFirstFrag = !edge || edge.first === blkKey;
                  const isLastFrag = !edge || edge.last === blkKey;
                  const parallelState: ParallelBlockState =
                    parallelEnabled && segId && compareEditionId
                      ? (parallelStates[makeParallelKey(editionId, segId, compareEditionId)] ??
                        (interleavedMode ? "expanded" : "collapsed"))
                      : "collapsed";
                  const segMatch = segId ? activeParallelMap[segId] : undefined;

                  if (parallelEnabled && segId && compareEditionId && parallelState === "flipped") {
                    return (
                      <div
                        key={`pflip-${blk.block_id}`}
                        data-segment-id={segId}
                        data-parallel-state="flipped"
                        className="reflow-block-wrap reflow-segment-wrap"
                      >
                        <ParallelBlockCard
                          mode="flipped"
                          bookId={bookId}
                          sourceEditionId={editionId}
                          sourceSegmentId={segId}
                          sourceText={blk.text}
                          sourceDocSlot={editionId === "companion" ? "companion" : "primary"}
                          sourcePageCount={pageCount}
                          currentPage={pg.page_num}
                          targetEditionId={compareEditionId}
                          targetShortLabel={compareShort}
                          targetPageCount={comparePageCount}
                          targetOcrCoveredPages={activeParallelCovered}
                          targetTotalPages={activeParallelTotal}
                          match={segMatch}
                          loading={effectiveParallelLoading}
                          error={activeParallelError}
                          isContinuationFlipped={!isFirstFrag}
                          onFlip={() => updateSegmentStateWithAnchor(segId, "flipped")}
                          onExpand={() => updateSegmentStateWithAnchor(segId, "expanded")}
                          onCollapse={() => updateSegmentStateWithAnchor(segId, "collapsed")}
                          onPinned={bumpParallelRevision}
                          onRetry={bumpParallelRevision}
                          onOpenSourcePage={(edId, pgNum) => void handleOpenSourcePage(edId, pgNum)}
                        />
                      </div>
                    );
                  }

                  let renderedEl: React.ReactNode;
                  if (blk.kind === "heading") {
                    const Tag = blk.level <= 1 ? "h2" : blk.level === 2 ? "h3" : "h4";
                    renderedEl = (
                      <Tag key={blk.block_id} {...commonProps}>
                        {content}
                      </Tag>
                    );
                  } else if (blk.kind === "quote") {
                    renderedEl = (
                      <blockquote key={blk.block_id} {...commonProps}>
                        {content}
                      </blockquote>
                    );
                  } else if (blk.kind === "list_item") {
                    renderedEl = (
                      <div key={blk.block_id} {...commonProps} className="reflow-list-item">
                        {content}
                      </div>
                    );
                  } else if (blk.kind === "table" && blk.table_rows?.length) {
                    const [headRow, ...bodyRows] = blk.table_rows;
                    const nonEmptyHead = (headRow ?? []).filter(c => c.trim().length > 0);
                    const dataLikeHeadCount = nonEmptyHead.filter(c =>
                      /^(?:\d{1,4}(?:[,.\s–—-]|$)|(?:IX|IV|V|VI|VII|VIII|X|Tim|Men|Grg|Phd|Phlb)\s+\d)/i.test(c.trim())
                    ).length;
                    const hasHeaderRow =
                      bodyRows.length > 0 &&
                      nonEmptyHead.length > 0 &&
                      dataLikeHeadCount / nonEmptyHead.length <= 0.5;
                    renderedEl = (
                      <div key={blk.block_id} {...commonProps} className="reflow-table-wrap">
                        <table className="reflow-table">
                          {hasHeaderRow && headRow ? (
                            <thead>
                              <tr>
                                {headRow.map((cell, ci) => (
                                  <th key={ci}>{cell}</th>
                                ))}
                              </tr>
                            </thead>
                          ) : null}
                          <tbody>
                            {(hasHeaderRow ? bodyRows : blk.table_rows).map((row, ri) => (
                              <tr key={ri}>
                                {row.map((cell, ci) => (
                                  <td key={ci}>{cell}</td>
                                ))}
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    );
                  } else if (blk.kind === "footnote") {
                    renderedEl = (
                      <p key={blk.block_id} {...commonProps}>
                        {content}
                      </p>
                    );
                  } else {
                    const isChinese = CJK_RE.test(blk.text);
                    renderedEl = (
                      <p
                        key={blk.block_id}
                        {...commonProps}
                        data-continued={blk.continued_from_prev ? "true" : undefined}
                        className={isChinese && !blk.continued_from_prev ? "reflow-indent" : undefined}
                      >
                        {content}
                      </p>
                    );
                  }

                  if (blk.kind === "footnote") {
                    return renderedEl;
                  }

                  const showParallelPill = Boolean(parallelEnabled && segId && compareEditionId && isFirstFrag);
                  const showScholiaPill = blk.kind !== "table" || blockScholia.length > 0 || composerHere;

                  return (
                    <div
                      key={parallelEnabled && segId ? `seg-${blk.block_id}` : `blk-${blk.block_id}`}
                      data-segment-id={parallelEnabled && segId ? segId : undefined}
                      data-parallel-state={parallelEnabled && segId ? parallelState : undefined}
                      className={
                        parallelEnabled && segId
                          ? "reflow-block-wrap reflow-segment-wrap"
                          : "reflow-block-wrap"
                      }
                    >
                      {renderedEl}
                      {showParallelPill || showScholiaPill ? (
                        <div className="reflow-block-gutter select-none" data-parallel-controls="true" data-scholia-controls="true">
                          {showParallelPill && segId ? (
                            <button
                              type="button"
                              data-parallel-pill={segId}
                              aria-label={`对照 ${compareShort}`}
                              aria-pressed={parallelState !== "collapsed"}
                              title={
                                parallelState === "collapsed"
                                  ? `展开 ${compareShort} 段落对照`
                                  : `收起 ${compareShort} 对照`
                              }
                              onMouseUp={(e) => e.stopPropagation()}
                              onClick={(e) => {
                                e.stopPropagation();
                                updateSegmentStateWithAnchor(
                                  segId,
                                  parallelState === "collapsed" ? "expanded" : "collapsed"
                                );
                              }}
                              className="reflow-parallel-pill"
                            >
                              {compareShort}
                            </button>
                          ) : null}
                          {showScholiaPill ? (
                            <button
                              type="button"
                              data-scholia-pill={blk.block_id}
                              data-has-notes={blockScholia.length > 0 ? "true" : undefined}
                              aria-label={
                                blockScholia.length > 0
                                  ? `疏注 ${blockScholia.length} 条`
                                  : "添加段下夹批"
                              }
                              aria-pressed={scholiaExpanded}
                              title={
                                blockScholia.length > 0
                                  ? scholiaExpanded
                                    ? "收起本段疏注"
                                    : `展开本段 ${blockScholia.length} 条疏注`
                                  : "在此段下方写一条原地夹批"
                              }
                              onMouseUp={(e) => e.stopPropagation()}
                              onClick={(e) => {
                                e.stopPropagation();
                                if (blockScholia.length === 0) {
                                  if (composerHere) {
                                    setActiveScholiaComposer(null);
                                  } else {
                                    openScholiaComposer(pg.page_num, blk.block_id, segId, null);
                                  }
                                } else {
                                  toggleScholiaWithAnchor(pg.page_num, blk.block_id, !scholiaExpanded);
                                }
                              }}
                              className="reflow-scholia-pill"
                            >
                              {blockScholia.length > 0 ? `注 ${blockScholia.length}` : "+ 注"}
                            </button>
                          ) : null}
                        </div>
                      ) : null}
                      {parallelEnabled && segId && compareEditionId && parallelState === "expanded" && isLastFrag ? (
                        <ParallelBlockCard
                          mode="expanded"
                          bookId={bookId}
                          sourceEditionId={editionId}
                          sourceSegmentId={segId}
                          sourceText={blk.text}
                          sourceDocSlot={editionId === "companion" ? "companion" : "primary"}
                          sourcePageCount={pageCount}
                          currentPage={pg.page_num}
                          targetEditionId={compareEditionId}
                          targetShortLabel={compareShort}
                          targetPageCount={comparePageCount}
                          targetOcrCoveredPages={activeParallelCovered}
                          targetTotalPages={activeParallelTotal}
                          match={segMatch}
                          loading={effectiveParallelLoading}
                          error={activeParallelError}
                          onFlip={() => updateSegmentStateWithAnchor(segId, "flipped")}
                          onExpand={() => updateSegmentStateWithAnchor(segId, "expanded")}
                          onCollapse={() => updateSegmentStateWithAnchor(segId, "collapsed")}
                          onPinned={bumpParallelRevision}
                          onRetry={bumpParallelRevision}
                          onOpenSourcePage={(edId, pgNum) => void handleOpenSourcePage(edId, pgNum)}
                        />
                      ) : null}
                      {scholiaExpanded && (blockScholia.length > 0 || composerHere) ? (
                        <ParagraphScholia
                          bookId={bookId}
                          pageNum={pg.page_num}
                          pageLabel={pg.page_label}
                          editionId={editionId}
                          blockId={blk.block_id}
                          segmentId={segId}
                          items={blockScholia}
                          composerOpen={composerHere}
                          composerContext={composerHere ? activeScholiaComposer.context : null}
                          onRequestAdd={() => openScholiaComposer(pg.page_num, blk.block_id, segId, null)}
                          onCloseComposer={() => {
                            captureBlockAnchor(`[data-reflow-page="${pg.page_num}"] [data-block-id="${blk.block_id}"]`);
                            setActiveScholiaComposer((cur) => (cur?.key === blkKey ? null : cur));
                          }}
                          onCollapse={() => {
                            if (composerHere) {
                              setActiveScholiaComposer(null);
                            }
                            toggleScholiaWithAnchor(pg.page_num, blk.block_id, false);
                          }}
                          onAskScholium={(hl) => handleAskScholium(hl, blk.text, pg.page_num, blk.block_id, segId)}
                          onExpandToModal={(sel, draft) => study.current?.("记录想法", sel, draft)}
                        />
                      ) : null}
                    </div>
                  );
                };

                const isQuietBreak =
                  !fullPageBreaks &&
                  prevPg !== null &&
                  pg.source !== "scan_only" &&
                  pg.source !== "ocr_machine" &&
                  pg.chapter_title === prevPg.chapter_title;
                const pageTagText = isMarkdown
                  ? `MD · p.${pg.page_label || pg.page_num}`
                  : isEpub
                    ? `EPUB · p.${pg.page_num}`
                    : hasMappedOverlay
                      ? pg.from_overlay
                        ? `PDF p.${pg.page_num} · 精排`
                        : `PDF p.${pg.page_num}`
                      : hasOverlay
                        ? `MD 精排 · p.${pg.page_num}`
                        : `PDF p.${pg.page_num}`;

                return (
                  <section
                    key={pg.page_num}
                    data-reflow-page={pg.page_num}
                    data-ocr-revision={pg.ocr_revision ?? undefined}
                    data-seamless-continuation={isSeamlessContinuation ? "true" : undefined}
                    className={
                      isSeamlessContinuation
                        ? "!mt-1 space-y-4"
                        : isQuietBreak
                          ? "!mt-3 space-y-4"
                          : "space-y-4"
                    }
                  >
                    {/* 页码分界条（连续阅读模式下淡化为页边小标，不割裂正文） */}
                    <div
                      data-reflow-page-header="true"
                      data-compact={isQuietBreak || isSeamlessContinuation ? "true" : undefined}
                      className={
                        isQuietBreak || isSeamlessContinuation
                          ? "flex items-center justify-end gap-2 text-[10px] opacity-60 hover:opacity-100 transition-opacity font-index select-none -mb-2"
                          : "flex flex-wrap items-center justify-between gap-2 border-b pb-1.5 text-[11px] font-index select-none"
                      }
                      style={{
                        borderColor: "var(--border-hairline)",
                        color: "var(--text-muted)",
                      }}
                    >
                      <div className="flex items-center gap-2 min-w-0">
                        <span style={{ color: "var(--accent-vermilion)" }}>
                          {pageTagText}
                        </span>
                        {!(isQuietBreak || isSeamlessContinuation) && pg.chapter_title ? (
                          <span className="truncate font-sans">{pg.chapter_title}</span>
                        ) : null}
                        {pg.source === "ocr_reviewed" && (
                          <span className="px-1 border border-[var(--border-hairline)] rounded-[2px]">
                            人工校订 OCR
                          </span>
                        )}
                        {pg.source === "ocr_machine" && (
                          <span className="px-1 border border-[var(--border-hairline)] rounded-[2px]">
                            OCR 转写 · 待核对
                          </span>
                        )}
                      </div>
                      {!isEpub && (!hasOverlay || hasMappedOverlay) && (
                        <button
                          type="button"
                          onClick={() => onSwitchToPdf(pg.page_num)}
                          className="inline-flex items-center gap-1 cursor-pointer hover:underline shrink-0"
                          style={{ color: "var(--accent-gold)" }}
                          title="切换回原版 PDF 核对这一页的排版与脚注"
                        >
                          <BookOpenCheck size={12} />
                          核对原页
                        </button>
                      )}
                    </div>

                    {pg.source === "scan_only" || pg.blocks.length === 0 ? (
                      <div
                        className="border p-4 text-xs flex flex-wrap items-center justify-between gap-3 rounded-[2px] select-none"
                        style={{
                          borderColor: "var(--border-hairline)",
                          backgroundColor: "var(--bg-surface)",
                          color: "var(--text-secondary)",
                        }}
                      >
                        <div className="flex items-center gap-2">
                          <FileImage size={15} />
                          <span>第 {pg.page_num} 页暂无可重排文字（扫描图像或空白页）。</span>
                        </div>
                        {!isEpub && (
                          <button
                            type="button"
                            onClick={() => onSwitchToPdf(pg.page_num)}
                            className="border px-2.5 py-1 rounded-[2px] cursor-pointer"
                            style={{
                              borderColor: "var(--border-hairline)",
                              backgroundColor: "var(--bg-elevated)",
                              color: "var(--text-primary)",
                            }}
                          >
                            切换到原版 PDF 查看此页
                          </button>
                        )}
                      </div>
                    ) : (
                      <>
                        {bodyBlocks.map(renderBlock)}
                        {footnotes.length > 0 && (
                          <aside className="reflow-footnotes" aria-label={`第 ${pg.page_num} 页脚注`}>
                            {footnotes.map(renderBlock)}
                          </aside>
                        )}
                      </>
                    )}
                  </section>
                );
              })}
            </div>
          )}

          {windowRange[1] < pageCount && (
            <div className="flex justify-center pt-2">
              <button
                type="button"
                disabled={loading}
                onClick={loadMore}
                className="inline-flex items-center gap-1 border px-3 py-1 text-xs rounded-[2px] cursor-pointer disabled:opacity-50"
                style={{
                  borderColor: "var(--border-hairline)",
                  color: "var(--text-secondary)",
                  backgroundColor: "var(--bg-surface)",
                }}
              >
                <ChevronDown size={13} />
                加载后续页面（第 {windowRange[1] + 1} 页起）
              </button>
            </div>
          )}
        </div>

        {/* 划词悬浮工具条 */}
        {popover ? (
          <div
            data-selection-tools
            className={
              "fixed z-50 -translate-x-1/2 flex items-center gap-1 text-sm " +
              (popover.below ? "flex-col" : "-translate-y-full flex-col-reverse")
            }
            style={{ left: popover.x, top: popover.y, width: popover.width, maxHeight: popover.maxHeight }}
          >
            <div className="flex shrink-0 flex-wrap justify-center items-center gap-1 px-1 py-1 shadow-sm rounded-sm bg-[var(--border-heavy)] text-[var(--bg-canvas)]">
              <button
                type="button"
                onClick={handleAskSelection}
                className="px-2 py-0.5 text-xs hover:opacity-80 cursor-pointer"
              >
                追问此段
              </button>
              <span className="opacity-30">|</span>
              <button
                type="button"
                onClick={() => studySelection("选段翻译")}
                className="px-1 py-1 text-xs cursor-pointer"
              >
                翻译
              </button>
              {!popover.fromParallelCard &&
              (!popover.selection.edition_id ||
                popover.selection.edition_id === "primary" ||
                popover.selection.edition_id === editionId) ? (
                <>
                  <button
                    type="button"
                    onClick={openScholiaFromPopover}
                    className="px-1 py-1 text-xs cursor-pointer"
                    title="在该段下方原地展开夹批"
                  >
                    夹批
                  </button>
                  <button
                    type="button"
                    onClick={openInlineCreate}
                    className="px-1 py-1 text-xs cursor-pointer"
                  >
                    笔记
                  </button>
                </>
              ) : null}
              {popover.selection.ocr_revision && (
                <span className="text-[10px]">OCR 转写</span>
              )}
              <button
                type="button"
                onClick={handleSearchTerm}
                className="px-2 py-0.5 text-xs hover:opacity-80 cursor-pointer"
              >
                查术语
              </button>
              {(!popover.selection.edition_id || popover.selection.edition_id === "primary") ? (
                <>
                  <span className="opacity-30">|</span>
                  <button
                    type="button"
                    disabled={saving}
                    onClick={() => void handleSaveHighlight()}
                    className="px-2 py-0.5 text-xs hover:opacity-80 cursor-pointer"
                  >
                    高亮保存
                  </button>
                </>
              ) : null}
            </div>
            {saveError && <span role="alert" className="bg-[var(--bg-elevated)]">{saveError}</span>}
            <QuickDefinition
              text={popover.selection.selected_text}
              expand={handleSearchTerm}
            />
            {popover.selection.selected_text.trim().length <= 32 &&
              !/[\r\n]/.test(popover.selection.selected_text.trim()) && (
                <TermContextCard
                  bookId={bookId}
                  query={popover.selection.selected_text}
                  sourceEditionId={popover.selection.edition_id ?? editionId}
                  sourceSegmentId={popover.selection.segment_id}
                  sourcePageNum={popover.selection.page_num}
                  targetEditionId={
                    popover.selection.edition_id && popover.selection.edition_id !== editionId
                      ? editionId
                      : compareEditionId ?? undefined
                  }
                  variant="popover"
                  onExpandToSidebar={handleSearchTerm}
                  onJumped={() => {
                    setPopover(null);
                    window.getSelection()?.removeAllRanges();
                  }}
                />
              )}
          </div>
        ) : null}

        {/* 高亮保存后轻提示 */}
        {highlightToast ? (
          <div
            data-highlight-toast="true"
            role="status"
            className={
              "fixed z-50 -translate-x-1/2 rounded-[2px] border px-2.5 py-1 shadow-sm text-xs flex items-center gap-2 whitespace-nowrap " +
              (highlightToast.below ? "" : "-translate-y-full")
            }
            style={{
              left: highlightToast.x,
              top: highlightToast.y,
              borderColor: "var(--accent-gold)",
              backgroundColor: "var(--bg-elevated)",
              color: "var(--text-primary)",
            }}
          >
            <span>已高亮</span>
            <button
              type="button"
              onClick={() => {
                const targetHl =
                  highlights.find((h) => h.highlight_id === highlightToast.highlight.highlight_id) ??
                  highlightToast.highlight;
                const box = anchorNotePopover(
                  new DOMRect(highlightToast.x - 40, highlightToast.y - 10, 80, 20)
                );
                setHighlightToast(null);
                setInlineNote({
                  mode: "inspect",
                  highlight: targetHl,
                  anchor: box,
                });
              }}
              className="underline cursor-pointer"
              style={{ color: "var(--accent-gold)" }}
            >
              补写笔记
            </button>
          </div>
        ) : null}

        {/* 原地轻量批注 / 高亮回看编辑气泡 */}
        {activeInlineNote ? (
          activeInlineNote.mode === "create" ? (
            <InlineNotePopover
              key={`create-${activeInlineNote.selection.page_num}-${activeInlineNote.selection.selected_text.slice(0, 24)}`}
              mode="create"
              bookId={bookId}
              anchor={activeInlineNote.anchor}
              selection={activeInlineNote.selection}
              onClose={() => setInlineNote(null)}
              onDirtyChange={setInlineNoteDirty}
              onExpandToModal={(draft) => {
                const sel = activeInlineNote.selection;
                setInlineNote(null);
                study.current?.("记录想法", sel, draft);
              }}
            />
          ) : (
            <InlineNotePopover
              key={`inspect-${activeInlineNote.highlight.highlight_id}`}
              mode="inspect"
              bookId={bookId}
              anchor={activeInlineNote.anchor}
              highlight={activeInlineNote.highlight}
              onClose={() => setInlineNote(null)}
              onDirtyChange={setInlineNoteDirty}
            />
          )
        ) : null}

        {/* 原地脚注 / 尾注浮层 */}
        {notePopover ? (
          <div
            data-note-popover="true"
            role="dialog"
            aria-label={`注释 ${notePopover.note.label}`}
            onMouseEnter={clearHoverTimers}
            onMouseLeave={() => {
              if (!notePopover.pinned) cancelHoverNote();
            }}
            className={
              "fixed z-50 -translate-x-1/2 rounded-[2px] border p-3 shadow-md text-xs space-y-2 " +
              (notePopover.below ? "" : "-translate-y-full")
            }
            style={{
              left: notePopover.x,
              top: notePopover.y,
              width: notePopover.width,
              borderColor: "var(--border-heavy)",
              backgroundColor: "var(--bg-elevated)",
              color: "var(--text-primary)",
            }}
          >
            <div className="flex items-center justify-between gap-2 border-b pb-1.5 border-[var(--border-hairline)]">
              <div className="flex items-center gap-2">
                <span className="font-index font-semibold" style={{ color: "var(--accent-vermilion)" }}>
                  注 {notePopover.note.label}
                </span>
                <span className="px-1.5 py-0.5 text-[10px] rounded-[2px] bg-[var(--bg-surface)] text-[var(--text-secondary)]">
                  {notePopover.note.source === "page_footnote"
                    ? "本页脚注"
                    : notePopover.note.source === "chapter_endnote"
                    ? "章末注释"
                    : notePopover.note.source === "endnote_backref"
                    ? "正文出处"
                    : notePopover.note.source === "markdown_note"
                    ? "Markdown 注释"
                    : "EPUB 注释"}
                </span>
              </div>
              <button
                type="button"
                aria-label="关闭注释浮层"
                onClick={() => setNotePopover(null)}
                className="cursor-pointer p-0.5 text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
              >
                <X size={13} />
              </button>
            </div>
            <div className="max-h-48 overflow-y-auto leading-relaxed whitespace-pre-wrap break-words font-sans">
              {notePopover.note.text}
            </div>
            {notePopover.note.source === "endnote_backref" ? (
              <div className="flex justify-end pt-1 border-t border-[var(--border-hairline)]">
                <button
                  type="button"
                  onClick={() => handleClickBackref(notePopover.note)}
                  className="text-[11px] cursor-pointer underline"
                  style={{ color: "var(--accent-vermilion)" }}
                >
                  回到正文 p.{notePopover.note.target_page}
                </button>
              </div>
            ) : notePopover.note.target_page !== notePopover.pageNum ? (
              <div className="flex justify-end pt-1 border-t border-[var(--border-hairline)]">
                <button
                  type="button"
                  onClick={() => {
                    const target = notePopover.note.target_page;
                    const fromPage = notePopover.pageNum;
                    const label = notePopover.note.label;
                    const rawMarker = notePopover.note.raw_marker;
                    setNotePopover(null);
                    setJumpReturn({ fromPage, toPage: target, label, rawMarker });
                    jumpToPage(target, null, slot);
                  }}
                  className="text-[11px] cursor-pointer underline"
                  style={{ color: "var(--accent-gold)" }}
                >
                  跳至注释页 p.{notePopover.note.target_page}
                </button>
              </div>
            ) : null}
          </div>
        ) : null}

        {/* 原地术语轻提示浮层 */}
        {termPopover ? (
          <div
            data-term-popover="true"
            role="dialog"
            aria-label={`术语 ${termPopover.entry.standard_zh}`}
            className={
              "fixed z-50 -translate-x-1/2 rounded-[2px] border p-3 shadow-md text-xs space-y-2 " +
              (termPopover.below ? "" : "-translate-y-full")
            }
            style={{
              left: termPopover.x,
              top: termPopover.y,
              width: termPopover.width,
              borderColor: "var(--border-heavy)",
              backgroundColor: "var(--bg-elevated)",
              color: "var(--text-primary)",
            }}
          >
            <div className="flex items-start justify-between gap-2 border-b pb-1.5 border-[var(--border-hairline)]">
              <div className="min-w-0">
                <strong className="font-editorial text-sm">{termPopover.entry.standard_zh}</strong>
                {termPopover.entry.original_term ? (
                  <p className="font-term text-[11px] truncate" style={{ color: "var(--accent-gold)" }}>
                    {termPopover.entry.original_term}
                  </p>
                ) : null}
              </div>
              <button
                type="button"
                aria-label="关闭术语浮层"
                onClick={() => setTermPopover(null)}
                className="cursor-pointer p-0.5 text-[var(--text-secondary)] hover:text-[var(--text-primary)] shrink-0"
              >
                <X size={13} />
              </button>
            </div>
            <p className="max-h-36 overflow-y-auto leading-relaxed break-words text-[var(--text-primary)]">
              {termPopover.entry.book_specific_sense}
            </p>
            <TermContextCard
              bookId={bookId}
              query={termPopover.entry.standard_zh}
              sourceEditionId={editionId}
              sourceSegmentId={termPopover.segmentId}
              sourcePageNum={termPopover.pageNum}
              targetEditionId={compareEditionId ?? undefined}
              variant="popover"
              onJumped={() => setTermPopover(null)}
            />
            <div className="flex flex-wrap items-center gap-1.5 pt-1">
              <EvidenceBadge tier={termPopover.entry.evidence_tier} compact />
              {Array.from(
                new Set([termPopover.entry.first_page, ...(termPopover.entry.key_pages ?? [])])
              )
                .filter((p) => p > 0)
                .slice(0, 6)
                .map((p) => (
                  <PageAnchor
                    key={p}
                    pageNum={p}
                    onJump={(n, el) => {
                      const entry = termPopover.entry;
                      setTermPopover(null);
                      jumpToPage(
                        n,
                        null,
                        slot,
                        {
                          phrase: entry.standard_zh,
                          altPhrases: splitTermForms(entry.original_term),
                          search: true,
                        },
                        el
                      );
                    }}
                  />
                ))}
            </div>
            <div className="flex justify-end pt-1 border-t border-[var(--border-hairline)]">
              <button
                type="button"
                onClick={() => {
                  setDictionaryContext({
                    sourceEditionId: editionId,
                    sourceSegmentId: termPopover.segmentId,
                    sourcePageNum: termPopover.pageNum,
                    targetEditionId: compareEditionId ?? undefined,
                  });
                  setDictionaryQuery(termPopover.entry.standard_zh);
                  setRightCollapsed(false);
                  setActiveRightTab("glossary");
                  setTermPopover(null);
                }}
                className="text-[11px] cursor-pointer underline"
                style={{ color: "var(--accent-gold)" }}
              >
                在术语速查中展开 ›
              </button>
            </div>
          </div>
        ) : null}
      </div>
    </>
  );
}
