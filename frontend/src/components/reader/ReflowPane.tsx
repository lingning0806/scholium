import { BookOpenCheck, ChevronDown, ChevronUp, FileImage } from "lucide-react";
import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { api } from "../../api/client";
import type { CitationTarget } from "../../store/readerStore";
import { useReaderStore } from "../../store/readerStore";
import type {
  DocSlot,
  HighlightItem,
  ReflowBlock,
  ReflowPage,
  SelectionContext,
} from "../../types/bookpack";
import { watchOcrRevisions } from "./usePageOcr";
import { QuickDefinition } from "./Dictionary";
import { StudyTools, type StudyHandle } from "./StudyTools";

interface PopoverState {
  x: number;
  y: number;
  below: boolean;
  width: number;
  selection: SelectionContext;
}

interface TextSpanMark {
  start: number;
  end: number;
  kind: "citation" | "highlight";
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
  function add(needle: string, kind: TextSpanMark["kind"], rects?: number[][]) {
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
    for (const block of blocks) {
      if (offset >= match[1]) break;
      const start = Math.max(0, match[0] - offset);
      const end = Math.min(block.text.length, match[1] - offset);
      if (start < end) {
        const marks = byBlock.get(block.block_id) ?? [];
        marks.push({ start, end, kind });
        byBlock.set(block.block_id, marks);
      }
      offset += block.text.length + 1;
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
    if (h.text && (!h.ocr_revision || h.ocr_revision === page.ocr_revision)) add(h.text, "highlight", h.rects);
  }
  return byBlock;
}

function renderMarkedText(text: string, spans: TextSpanMark[] = [], citationNonce = 0): React.ReactNode {
  if (!spans.length) return text;

  // Keep highest-priority non-overlapping spans (citation wins over saved highlight).
  spans.sort((a, b) => {
    if (a.start !== b.start) return a.start - b.start;
    if (a.kind !== b.kind) return a.kind === "citation" ? -1 : 1;
    return b.end - a.end;
  });
  const merged: TextSpanMark[] = [];
  for (const s of spans) {
    const prev = merged[merged.length - 1];
    if (!prev || s.start >= prev.end) {
      merged.push(s);
    } else if (s.kind === "citation" && prev.kind !== "citation") {
      merged.pop();
      merged.push(s);
    }
  }

  const out: React.ReactNode[] = [];
  let cursor = 0;
  merged.forEach((m, idx) => {
    if (m.start > cursor) out.push(text.slice(cursor, m.start));
    const slice = text.slice(m.start, m.end);
    if (m.kind === "citation") {
      out.push(
        <mark key={`c-${idx}-${citationNonce}`} data-reflow-citation="true">
          {slice}
        </mark>
      );
    } else {
      out.push(
        <mark key={`h-${idx}`} data-reflow-highlight="true">
          {slice}
        </mark>
      );
    }
    cursor = m.end;
  });
  if (cursor < text.length) out.push(text.slice(cursor));
  return out;
}

const CJK_RE = /[\u4e00-\u9fff]/;

export function ReflowPane({
  study,
  bookId,
  slot = "primary",
  dockLeft = false,
  onSwitchToPdf,
}: {
  study: React.RefObject<StudyHandle | null>;
  bookId: string;
  slot?: DocSlot;
  dockLeft?: boolean;
  onSwitchToPdf: (pageNum: number) => void;
}) {
  const manifest = useReaderStore(s => s.manifest);
  const panes = useReaderStore(s => s.panes);
  const highlights = useReaderStore(s => s.highlights);
  const pendingJump = useReaderStore(s => s.pendingJump);
  const { setCurrentPage, setActiveSelection, setRightCollapsed, setActiveRightTab,
    setDictionaryQuery, refreshHighlights } = useReaderStore.getState();

  const paneState = panes[slot] ?? panes.primary;
  const doc = slot === "primary" ? manifest?.primary_doc : manifest?.companion_doc;
  const pageCount = doc?.page_count ?? 1;
  const containerRef = useRef<HTMLDivElement | null>(null);
  const cacheRef = useRef<Map<number, ReflowPage>>(new Map());
  const visibleRef = useRef<Record<number, number>>({});
  const suppressObserverUntil = useRef<number>(0);
  const prependAnchorRef = useRef<{ prevHeight: number } | null>(null);

  const initialCenter = paneState.currentPage || 1;
  const [windowRange, setWindowRange] = useState<[number, number]>(() => [
    Math.max(1, initialCenter - 2),
    Math.min(pageCount, initialCenter + 8),
  ]);
  const [pages, setPages] = useState<ReflowPage[]>([]);
  const [revision, setRevision] = useState(0);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [popover, setPopover] = useState<PopoverState | null>(null);
  const [dismissedNonce, setDismissedNonce] = useState<number>(0);

  // A prior PDF jump may predate manual scrolling before the mode switch.
  const staleOpeningNonce = useRef(pendingJump?.pageNum !== initialCenter ? pendingJump?.nonce : undefined);
  const activeJump = pendingJump?.docSlot === slot && pendingJump.nonce !== staleOpeningNonce.current
    ? pendingJump : null;
  const citationBannerVisible =
    Boolean(activeJump?.citation?.phrase) && dismissedNonce !== activeJump?.nonce;

  const handledJumpRef = useRef<number>(0);
  const mountedAnchorRef = useRef(false);

  // Reset cache cleanly on book switch.
  useEffect(() => {
    cacheRef.current = new Map();
    visibleRef.current = {};
    setPages([]);
    setPopover(null);
    setLoadError(null);
    prependAnchorRef.current = null;
    mountedAnchorRef.current = false;
    handledJumpRef.current = 0;
    const cur = useReaderStore.getState().panes[slot]?.currentPage || 1;
    const start = Math.max(1, cur - 2);
    const end = Math.min(pageCount, cur + 8);
    setWindowRange(range => range[0] === start && range[1] === end ? range : [start, end]);
  }, [bookId, slot, pageCount]);

  // The next page also depends on the corrected page's sentence ending.
  useEffect(() => watchOcrRevisions((book, page) => {
    if (book !== bookId || slot !== "primary") return;
    cacheRef.current.delete(page);
    cacheRef.current.delete(page + 1);
    if (page <= windowRange[1] && page + 1 >= windowRange[0]) {
      setPopover(null);
      setRevision(value => value + 1);
    }
  }), [bookId, slot, windowRange]);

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
      for (let i = 0; i < missing.length;) {
        const cur = missing[i++];
        let batchEnd = cur;
        while (missing[i] === batchEnd + 1 && batchEnd - cur < 29) batchEnd = missing[i++];
        const fetched = await api.getReflowPages(bookId, cur, batchEnd, slot, controller.signal);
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
          prependAnchorRef.current = null;
          setLoadError(err instanceof Error ? err.message : "重排内容加载失败");
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });

    return () => {
      controller.abort();
    };
  }, [bookId, slot, windowRange, pageCount, revision]);

  // Keep scroll steady when prepending earlier pages.
  useLayoutEffect(() => {
    const anchor = prependAnchorRef.current;
    const el = containerRef.current;
    if (!anchor || !el) return;
    const diff = el.scrollHeight - anchor.prevHeight;
    if (diff > 0) {
      el.scrollTop += diff;
    }
    prependAnchorRef.current = null;
  }, [pages]);

  // Handle jumps from TOC, page box, search, or prelude citations.
  useEffect(() => {
    if (!activeJump || handledJumpRef.current === activeJump.nonce) return;
    const target = Math.max(1, Math.min(pageCount, activeJump.pageNum));
    const [wStart, wEnd] = windowRange;
    if (target < wStart || target > wEnd ||
        (activeJump.citation?.segments && target === wEnd && wEnd < pageCount)) {
      prependAnchorRef.current = null;
      suppressObserverUntil.current = Date.now() + 600;
      setWindowRange([Math.max(1, target - 2), Math.min(pageCount, target + 8)]);
      return;
    }

    const container = containerRef.current;
    if (!container) return;
    const section = container.querySelector<HTMLElement>(`[data-reflow-page="${target}"]`);
    if (!section) return;
    if (activeJump.citation?.segments && target < pageCount &&
        !container.querySelector(`[data-reflow-page="${target + 1}"]`)) return;

    handledJumpRef.current = activeJump.nonce;
    mountedAnchorRef.current = true;
    suppressObserverUntil.current = Date.now() + 500;
    const mark = section.querySelector<HTMLElement>('[data-reflow-citation="true"]');
    const anchorEl = mark ?? section;
    const cRect = container.getBoundingClientRect();
    const aRect = anchorEl.getBoundingClientRect();
    const delta = mark
      ? aRect.top - cRect.top - container.clientHeight * 0.35
      : aRect.top - cRect.top - 12;
    container.scrollBy({ top: delta, behavior: "instant" });
  }, [activeJump, pages, windowRange, pageCount]);

  // Scroll to currentPage on initial switch into reflow mode.
  useEffect(() => {
    if (mountedAnchorRef.current || !pages.length || activeJump) return;
    const container = containerRef.current;
    const target = container?.querySelector<HTMLElement>(
      `[data-reflow-page="${initialCenter}"]`
    );
    if (!container || !target) return;
    mountedAnchorRef.current = true;
    suppressObserverUntil.current = Date.now() + 400;
    const cRect = container.getBoundingClientRect();
    const tRect = target.getBoundingClientRect();
    container.scrollBy({ top: tRect.top - cRect.top - 12, behavior: "instant" });
  }, [pages, initialCenter, activeJump]);

  // Track visible page ratios to keep TOC, page box, and progress synced.
  useEffect(() => {
    const container = containerRef.current;
    if (!container || !pages.length) return;
    visibleRef.current = {};
    const obs = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          const pg = Number((entry.target as HTMLElement).dataset.reflowPage);
          if (!pg) continue;
          if (entry.isIntersecting) {
            visibleRef.current[pg] = entry.intersectionRatio;
          } else {
            delete visibleRef.current[pg];
          }
        }
        if (Date.now() < suppressObserverUntil.current) return;
        const cur = useReaderStore.getState().panes[slot]?.currentPage || 1;
        let best = cur;
        for (const [k, ratio] of Object.entries(visibleRef.current)) {
          if (ratio > (visibleRef.current[best] ?? 0)) {
            best = Number(k);
          }
        }
        if (best !== cur) setCurrentPage(slot, best);
      },
      { root: container, threshold: [0, 0.15, 0.4, 0.7] }
    );
    const sections = container.querySelectorAll<HTMLElement>("[data-reflow-page]");
    sections.forEach((sec) => obs.observe(sec));
    return () => obs.disconnect();
  }, [pages, slot, setCurrentPage]);

  const highlightsByPage = useMemo(() => {
    const map: Record<number, HighlightItem[]> = {};
    for (const h of highlights) {
      if (h.doc_slot !== slot) continue;
      (map[h.page_num] ??= []).push(h);
    }
    return map;
  }, [highlights, slot]);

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

  const loadEarlier = useCallback(() => {
    if (windowRange[0] <= 1 || loading) return;
    if (containerRef.current) {
      prependAnchorRef.current = { prevHeight: containerRef.current.scrollHeight };
    }
    setWindowRange(([s, e]) => [Math.max(1, s - 10), e]);
  }, [windowRange, loading]);

  const loadMore = useCallback(() => {
    if (windowRange[1] >= pageCount || loading) return;
    setWindowRange(([s, e]) => [s, Math.min(pageCount, e + 10)]);
  }, [windowRange, pageCount, loading]);

  const handleMouseUp = (event: React.MouseEvent) => {
    if ((event.target as Element).closest("[data-selection-tools]")) return;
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

    const pageEl = el.closest<HTMLElement>("[data-reflow-page]");
    if (!pageEl) return;
    const pgNum = Number(pageEl.dataset.reflowPage);
    if (!pgNum) return;

    const rects = Array.from(pageEl.querySelectorAll<HTMLElement>("[data-block-bbox]"))
      .filter(block => range.intersectsNode(block))
      .map(block => JSON.parse(block.dataset.blockBbox!) as number[]);
    if (!rects.length) return;
    const ocrRevision = pageEl.dataset.ocrRevision || undefined;

    const rawRects = Array.from(range.getClientRects()).filter((r) => r.width > 1 && r.height > 1);
    const first = rawRects[0] ?? range.getBoundingClientRect();
    const last = rawRects.at(-1) ?? first;
    const pane = containerRef.current.getBoundingClientRect();
    const above = first.top - 9;
    const below = above < pane.top + 152 && last.bottom + 152 <= pane.bottom;
    const width = Math.min(356, pane.width - 12);
    const y = below ? last.bottom + 7 : Math.max(pane.top + 39, above);
    setPopover({
      x: Math.max(
        pane.left + width / 2 + 6,
        Math.min(pane.right - width / 2 - 6, first.left + first.width / 2)
      ),
      below,
      width,
      y,
      selection: {
        doc_slot: slot,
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
    setSaving(true);
    try {
      await api.addHighlight(bookId, {
        doc_slot: popover.selection.doc_slot,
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
      setPopover(null);
      window.getSelection()?.removeAllRanges();
    }
  };

  const studySelection = (section: "选段翻译" | "记录想法") => {
    if (!popover) return;
    study.current?.(section, popover.selection);
    setPopover(null);
    window.getSelection()?.removeAllRanges();
  };

  const handleSearchTerm = () => {
    if (!popover) return;
    setDictionaryQuery(popover.selection.selected_text.trim().slice(0, 100));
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
          <button
            type="button"
            onClick={() => onSwitchToPdf(activeJump.pageNum)}
            className="cursor-pointer underline whitespace-nowrap"
            style={{ color: "var(--accent-gold)" }}
          >
            核对原页
          </button>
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

      <div
        ref={containerRef}
        onScroll={() => {
          if (popover) setPopover(null);
        }}
        onMouseUp={handleMouseUp}
        className="reflow-desk relative min-h-0 flex-1 overflow-auto py-4"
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
              {pages.map((pg) => {
                const marks = marksByPage.get(pg.page_num) ?? new Map<string, TextSpanMark[]>();
                const bodyBlocks = pg.blocks.filter((b) => b.kind !== "footnote");
                const footnotes = pg.blocks.filter((b) => b.kind === "footnote");

                const renderBlock = (blk: ReflowBlock) => {
                  const label = blk.margin_markers?.join(" · ");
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
                      {renderMarkedText(blk.text, marks.get(blk.block_id), activeJump?.nonce)}
                    </>
                  );
                  const commonProps = {
                    "data-block-id": blk.block_id,
                    "data-block-bbox": JSON.stringify(blk.bbox),
                  };
                  if (blk.kind === "heading") {
                    const Tag = blk.level <= 1 ? "h2" : "h3";
                    return (
                      <Tag key={blk.block_id} {...commonProps}>
                        {content}
                      </Tag>
                    );
                  }
                  if (blk.kind === "quote") {
                    return (
                      <blockquote key={blk.block_id} {...commonProps}>
                        {content}
                      </blockquote>
                    );
                  }
                  if (blk.kind === "footnote") {
                    return (
                      <p key={blk.block_id} {...commonProps}>
                        {content}
                      </p>
                    );
                  }
                  const isChinese = CJK_RE.test(blk.text);
                  return (
                    <p
                      key={blk.block_id}
                      {...commonProps}
                      data-continued={blk.continued_from_prev ? "true" : undefined}
                      className={isChinese && !blk.continued_from_prev ? "reflow-indent" : undefined}
                    >
                      {content}
                    </p>
                  );
                };

                return (
                  <section
                    key={pg.page_num}
                    data-reflow-page={pg.page_num}
                    data-ocr-revision={pg.ocr_revision ?? undefined}
                    className="space-y-4"
                  >
                    {/* 页码分界条（支持一键回跳核对原页） */}
                    <div
                      data-reflow-page-header="true"
                      className="flex flex-wrap items-center justify-between gap-2 border-b pb-1.5 text-[11px] font-index select-none"
                      style={{
                        borderColor: "var(--border-hairline)",
                        color: "var(--text-muted)",
                      }}
                    >
                      <div className="flex items-center gap-2 min-w-0">
                        <span style={{ color: "var(--accent-vermilion)" }}>
                          PDF p.{pg.page_num}
                        </span>
                        {pg.chapter_title ? (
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
            style={{ left: popover.x, top: popover.y, width: popover.width }}
          >
            <div className="flex flex-wrap justify-center items-center gap-1 px-1 py-1 shadow-sm rounded-sm bg-[var(--border-heavy)] text-[var(--bg-canvas)]">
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
              <button
                type="button"
                onClick={() => studySelection("记录想法")}
                className="px-1 py-1 text-xs cursor-pointer"
              >
                笔记
              </button>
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
              <span className="opacity-30">|</span>
              <button
                type="button"
                disabled={saving}
                onClick={() => void handleSaveHighlight()}
                className="px-2 py-0.5 text-xs hover:opacity-80 cursor-pointer"
              >
                高亮保存
              </button>
            </div>
            {saveError && <span role="alert" className="bg-[var(--bg-elevated)]">{saveError}</span>}
            <QuickDefinition
              text={popover.selection.selected_text}
              expand={handleSearchTerm}
            />
          </div>
        ) : null}
      </div>
    </>
  );
}
