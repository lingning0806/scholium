import { CornerUpLeft } from "lucide-react";
import { memo, type Ref, useCallback, useImperativeHandle, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import {
  GlobalWorkerOptions,
  TextLayer,
  getDocument,
  type PDFDocumentProxy,
  type PDFPageProxy,
} from "pdfjs-dist";
import "pdfjs-dist/web/pdf_viewer.css";
import pdfWorker from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { paintPage, type PageTone } from "./pageTone";
import { anchorNotePopover, InlineNotePopover, type InlineNoteAnchor } from "./InlineNotePopover";
import { StudyTools, type StudyHandle } from "./StudyTools";
import { QuickDefinition } from "./Dictionary";
import { anchorSelectionPopover, collapseCjkSpaces, TermContextCard } from "./TermContextCard";
import { OcrLayer, selectedOcrRows } from "./OcrLayer";
import { usePageOcr } from "./usePageOcr";
import { citationRects } from "./citationRects";
import { api } from "../../api/client";
import { useReaderStore } from "../../store/readerStore";
import { highlightEditionId, type DocSlot, type HighlightItem, type SelectionContext } from "../../types/bookpack";
import { isImeEvent } from "../../utils/ime";

GlobalWorkerOptions.workerSrc = pdfWorker;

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

interface PdfOverlayItem {
  segmentId: string;
  bbox: number[];
  text: string;
  shortLabel: string;
  targetEditionId: string;
  targetPage: number | null;
  confidence: number;
  lowConfidence: boolean;
}

interface PdfPageCanvasProps {
  scanBook: string | null;
  editionId: string;
  pdfDoc: PDFDocumentProxy;
  pageNum: number;
  zoom: number;
  isVisibleWindow: boolean;
  baseWidth: number;
  defaultRatio: number;
  fitWidth: number;
  tone: PageTone;
  onScale?: (scale: number) => void;
  highlights: HighlightItem[];
  phraseRects?: number[][];
  onLayer?: (layer: HTMLDivElement | null) => void;
  pulseBbox: number[] | null;
  pulseWholePage: boolean;
  bilingualItems?: PdfOverlayItem[];
  onJumpParallel?: (editionId: string, pageNum: number) => void;
  onReportVisible: (pageNum: number, ratio: number) => void;
  onTextSelected: (popover: PopoverState) => void;
  onInspectHighlight: (hl: HighlightItem, rect: DOMRect) => void;
}

// PDF widths are in points. Bound the automatic mode only; manual zoom goes to 240%.
const AUTO_ZOOM_LIMIT = 1.5;
const AUTO_PAPER_WIDTH = 800;
const noHighlights: HighlightItem[] = [];
const PdfPageCanvas = memo(function PdfPageCanvas({
  scanBook,
  editionId,
  pdfDoc,
  pageNum,
  zoom: manualZoom,
  fitWidth,
  baseWidth,
  tone,
  onScale,
  isVisibleWindow,
  defaultRatio,
  highlights,
  phraseRects,
  onLayer,
  pulseBbox,
  pulseWholePage,
  bilingualItems,
  onJumpParallel,
  onReportVisible,
  onTextSelected,
  onInspectHighlight,
}: PdfPageCanvasProps) {
  const [openOverlayId, setOpenOverlayId] = useState<string | null>(null);
  const { record } = usePageOcr(isVisibleWindow ? scanBook : null, pageNum, editionId);
  const wrapperRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const textLayerRef = useRef<HTMLDivElement | null>(null);
  const [natural, setNatural] = useState<{ w: number; h: number }>();
  const size = natural ?? { w: baseWidth, h: baseWidth * defaultRatio };
  const zoom = fitWidth ? Math.min(AUTO_ZOOM_LIMIT, Math.min(fitWidth, AUTO_PAPER_WIDTH) / size.w) : manualZoom;
  const original = useRef<HTMLCanvasElement | null>(null);
  const currentTone = useRef(tone);

  useLayoutEffect(() => {
    currentTone.current = tone;
    if (original.current && canvasRef.current) paintPage(original.current, canvasRef.current, tone);
  }, [tone]);

  useLayoutEffect(() => { onScale?.(zoom); }, [zoom, onScale]);

  // 视口交叉监测：驱动虚拟化渲染与当前页码追踪
  useEffect(() => {
    const el = wrapperRef.current;
    if (!el) return;
    const obs = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          onReportVisible(pageNum, entry.isIntersecting ? entry.intersectionRatio : 0);
        }
      },
      { threshold: [0, 0.15, 0.4, 0.7] }
    );
    obs.observe(el);
    return () => obs.disconnect();
  }, [pageNum, onReportVisible]);

  // Keep a smaller raster window for image-only pages.
  useEffect(() => {
    if (!isVisibleWindow) return;
    let cancelled = false;
    let renderTask: { cancel: () => void; promise: Promise<void> } | null = null;
    let textLayer: TextLayer | null = null;
    let scanPage: PDFPageProxy | undefined;
    let raw: HTMLCanvasElement | undefined;
    const output = canvasRef.current;

    const renderPage = async () => {
      try {
        const page: PDFPageProxy = await pdfDoc.getPage(pageNum);
        if (cancelled) return;
        if (scanBook) scanPage = page;
        const unit = page.getViewport({ scale: 1 });
        setNatural(prev => prev?.w === unit.width && prev.h === unit.height
          ? prev : { w: unit.width, h: unit.height });
        const viewport = page.getViewport({ scale: zoom });

        const canvas = canvasRef.current;
        const tlContainer = textLayerRef.current;
        if (!canvas) return;

        // Keep the pristine bitmap only for pages inside the render window.
        raw = document.createElement("canvas");
        const dpr = Math.min(Math.max(1.5, window.devicePixelRatio || 1), Math.sqrt(6000000 / (viewport.width * viewport.height)));
        raw.width = Math.ceil(viewport.width * dpr);
        raw.height = Math.ceil(viewport.height * dpr);
        const ctx = raw.getContext("2d", { willReadFrequently: true });
        if (!ctx) return;
        renderTask = page.render({
          canvasContext: ctx, canvas: raw, viewport,
          transform: [dpr, 0, 0, dpr, 0, 0],
        });
        await renderTask.promise;
        if (cancelled) return;
        original.current = raw;
        paintPage(raw, canvas, currentTone.current);

        if (!tlContainer) {
          // Scans use our independent OCR overlay. The decoded PDF image
          // and display list can be released as soon as the bitmap is painted.
          page.cleanup();
          return;
        }
        tlContainer.innerHTML = "";
        tlContainer.style.setProperty("--scale-factor", String(zoom));
        tlContainer.style.setProperty("--total-scale-factor", String(viewport.scale));
        const textContent = await page.getTextContent();
        if (cancelled) return;

        textLayer = new TextLayer({
          textContentSource: textContent,
          container: tlContainer,
          viewport,
        });
        // PDF.js rotates the entire layer around its origin. Its layout box
        // must keep the unrotated dimensions even in landscape viewports.
        const sideways = viewport.rotation % 180 !== 0;
        tlContainer.style.width = (sideways ? viewport.height : viewport.width) + "px";
        tlContainer.style.height = (sideways ? viewport.width : viewport.height) + "px";
        await textLayer.render();
        if (cancelled || !onLayer) return;
        // Browser font substitution can stretch long spans. Preserve PDF.js
        // item widths so Range offsets stay aligned with the painted glyphs.
        let i = 0;
        for (const item of textContent.items) {
          if (!("str" in item)) continue;
          const span = textLayer.textDivs[i++];
          if (span?.textContent === item.str && item.width > 0 && !item.transform[1]) {
            span.dataset.pdfWidth = String(item.width * viewport.scale);
          }
        }
        onLayer(tlContainer);
      } catch {
        // A page without a usable text layer can still use a stored block.
        if (!cancelled && textLayerRef.current) onLayer?.(textLayerRef.current);
      }
    };

    void renderPage();

    return () => {
      cancelled = true;
      original.current = null;
      try {
        if (!scanBook) onLayer?.(null);
        renderTask?.cancel();
        textLayer?.cancel();
        scanPage?.cleanup();
      } catch {
        // The document may already have been destroyed.
      } finally {
        // Detached canvas backing stores can outlive their DOM nodes by
        // hundreds of pages. Release both surfaces before the next render.
        if (raw) raw.width = raw.height = 0;
        if (output) {
          output.width = output.height = 0;
          delete output.dataset.tone;
        }
      }
    };
  }, [pdfDoc, pageNum, zoom, isVisibleWindow, onLayer, scanBook]);

  const handleMouseUp = () => {
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || !wrapperRef.current) return;
    const rawTxt = sel.toString().trim();
    const txt = collapseCjkSpaces(rawTxt);
    if (txt.length < 2) return;

    const range = sel.getRangeAt(0);
    if (!wrapperRef.current.contains(range.commonAncestorContainer)) return;

    const pageRect = wrapperRef.current.getBoundingClientRect();
    if (pageRect.width <= 0 || pageRect.height <= 0) return;

    const rawRects = scanBook ? selectedOcrRows(wrapperRef.current, range) : Array.from(range.getClientRects()).filter(
      (r) => r.width > 1 && r.height > 1
    );
    if (scanBook && (!record || !rawRects.length)) return;
    const normRects = (scanBook ? rawRects : rawRects.slice(0, 24)).map((r) => [
      Number(Math.max(0, Math.min(1, (r.left - pageRect.left) / pageRect.width)).toFixed(4)),
      Number(Math.max(0, Math.min(1, (r.top - pageRect.top) / pageRect.height)).toFixed(4)),
      Number(Math.max(0, Math.min(1, (r.right - pageRect.left) / pageRect.width)).toFixed(4)),
      Number(Math.max(0, Math.min(1, (r.bottom - pageRect.top) / pageRect.height)).toFixed(4)),
    ]);

    const first = rawRects[0] ?? range.getBoundingClientRect();
    const pane = wrapperRef.current.parentElement!.getBoundingClientRect();
    const last = rawRects.at(-1) ?? first;
    const hasContextCard = txt.length <= 32 && !/[\r\n]/.test(txt);
    const pos = anchorSelectionPopover(first, last, pane, hasContextCard);
    onTextSelected({
      ...pos,
      anchorRect: {
        left: first.left,
        top: first.top,
        width: Math.max(24, first.width),
        height: Math.max(16, last.bottom - first.top),
      },
      selection: {
        doc_slot: "primary",
        edition_id: editionId !== "primary" ? editionId : undefined,
        page_num: pageNum,
        selected_text: txt,
        ocr_revision: scanBook ? record?.revision : undefined,
        rects: normRects,
      },
    });
  };

  const handleClick = (e: React.MouseEvent<HTMLDivElement>) => {
    if (!highlights.length || !wrapperRef.current) return;
    const sel = window.getSelection();
    if (sel && !sel.isCollapsed && sel.toString().trim()) return;
    if (e.target instanceof Element && e.target.closest("button")) return;
    const rect = wrapperRef.current.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const nx = (e.clientX - rect.left) / rect.width;
    const ny = (e.clientY - rect.top) / rect.height;
    const hit = highlights.find((hl) =>
      hl.rects.some(
        (r) =>
          nx >= r[0] - 0.005 &&
          nx <= r[2] + 0.005 &&
          ny >= r[1] - 0.005 &&
          ny <= r[3] + 0.005
      )
    );
    if (hit) {
      e.stopPropagation();
      onInspectHighlight(hit, new DOMRect(e.clientX - 12, e.clientY - 12, 24, 24));
    }
  };

  return (
    <div
      ref={wrapperRef}
      data-page-num={pageNum}
      onMouseUp={handleMouseUp}
      onClick={handleClick}
      className={`scholium-pdf-page relative mx-auto mb-9 border select-text ${
        pulseWholePage ? "scholium-jump-pulse" : ""
      }`}
      style={{
        width: size.w * zoom,
        height: size.h * zoom,
        backgroundColor: "var(--bg-paper-page)",
        borderColor: "var(--border-hairline)",
        boxShadow: "var(--pdf-page-shadow)",
      }}
    >
      {isVisibleWindow ? (
        <>
          <canvas
            ref={canvasRef}
            className="block w-full h-full"
          />
          {scanBook
            ? <OcrLayer key={record?.revision + ":" + zoom} record={record} width={size.w*zoom} height={size.h*zoom} onLayer={onLayer}/>
            : <div ref={textLayerRef} className="textLayer" />}
        </>
      ) : (
        <div
          className="h-full w-full flex items-center justify-center font-index text-xs"
          style={{ color: "var(--text-muted)" }}
        >
          第 {pageNum} 页
        </div>
      )}

      {/* 持久用户高亮叠加层 */}
      <div className="pointer-events-none absolute inset-0">
        {highlights.map((hl) => {
          const hasNote = Boolean(hl.note?.trim() || hl.study?.translation?.trim());
          const borderColor =
            hl.color === "vermilion"
              ? "var(--accent-vermilion)"
              : hl.color === "slate"
              ? "var(--accent-slate)"
              : "var(--accent-gold)";
          const lastRect = hl.rects.at(-1);
          return (
            <div key={hl.highlight_id}>
              {hl.rects.map((r, idx) => (
                <div
                  key={`${hl.highlight_id}-${idx}`}
                  data-highlight-id={hl.highlight_id}
                  data-has-note={hasNote ? "true" : undefined}
                  className="absolute"
                  style={{
                    left: `${r[0] * 100}%`,
                    top: `${r[1] * 100}%`,
                    width: `${Math.max(0.01, r[2] - r[0]) * 100}%`,
                    height: `${Math.max(0.01, r[3] - r[1]) * 100}%`,
                    backgroundColor:
                      hl.color === "vermilion"
                        ? "rgba(158, 62, 45, 0.22)"
                        : hl.color === "slate"
                        ? "rgba(67, 86, 109, 0.22)"
                        : "rgba(150, 111, 45, 0.24)",
                    borderBottom: hasNote ? `2px solid ${borderColor}` : `1px solid ${borderColor}`,
                  }}
                />
              ))}
              {hasNote && lastRect ? (
                <button
                  type="button"
                  aria-label="查看高亮批注"
                  title={hl.note ? hl.note.slice(0, 60) : "查看高亮批注"}
                  onClick={(e) => {
                    e.stopPropagation();
                    onInspectHighlight(hl, e.currentTarget.getBoundingClientRect());
                  }}
                  className="pointer-events-auto absolute w-3.5 h-3.5 rounded-full flex items-center justify-center text-[8px] cursor-pointer shadow-xs"
                  style={{
                    left: `min(calc(100% - 14px), ${lastRect[2] * 100}%)`,
                    top: `max(0px, calc(${lastRect[1] * 100}% - 6px))`,
                    backgroundColor: borderColor,
                    color: "var(--bg-canvas)",
                  }}
                >
                  •
                </button>
              ) : null}
            </div>
          );
        })}

        {/* 反向跳转定位脉冲框 */}
        {phraseRects?.map(([x, y, right, bottom], i) => (
          <div key={i} data-citation-fragment={i} className="absolute rounded-sm"
            style={{
              left: x * 100 + "%", top: y * 100 + "%",
              width: (right - x) * 100 + "%", height: (bottom - y) * 100 + "%",
              background: "var(--citation-wash)",
              boxShadow: "inset 0 -1.5px var(--citation-line)",
            }}
          />
        ))}
        {pulseBbox ? (
          <div
            className="scholium-jump-pulse absolute border-2"
            style={{
              left: `${pulseBbox[0] * 100}%`,
              top: `${pulseBbox[1] * 100}%`,
              width: `${Math.max(0.02, pulseBbox[2] - pulseBbox[0]) * 100}%`,
              height: `${Math.max(0.02, pulseBbox[3] - pulseBbox[1]) * 100}%`,
              borderColor: "var(--accent-vermilion)",
            }}
          />
        ) : null}

        {/* 原图透明双语叠层（默认仅显示边角胶囊，点击展开半透明对照译文，绝不阻挡划词） */}
        {bilingualItems?.map((item) => {
          const isOpen = openOverlayId === item.segmentId;
          const topPct = Math.max(0, Math.min(96, item.bbox[1] * 100));
          const leftPct = Math.max(2, Math.min(90, item.bbox[0] * 100));
          const widthPct = Math.max(24, Math.min(96 - leftPct, (item.bbox[2] - item.bbox[0]) * 100));
          const cardTopPct = Math.min(78, Math.max(4, item.bbox[3] * 100 + 0.6));
          return (
            <div key={item.segmentId} data-pdf-bilingual-segment={item.segmentId}>
              <button
                type="button"
                aria-expanded={isOpen}
                aria-label={`${isOpen ? "收起" : "展开"} ${item.shortLabel} 叠译`}
                title={isOpen ? "收起对照译文" : `点击展开 ${item.shortLabel} 对照译文`}
                onClick={(e) => {
                  e.stopPropagation();
                  setOpenOverlayId((cur) => (cur === item.segmentId ? null : item.segmentId));
                }}
                className="pointer-events-auto absolute px-1.5 py-0.5 rounded-[3px] border text-[9.5px] font-index leading-none shadow-xs cursor-pointer transition-opacity opacity-80 hover:opacity-100"
                style={{
                  left: `max(2px, calc(${item.bbox[0] * 100}% - 26px))`,
                  top: `${topPct}%`,
                  borderColor: item.lowConfidence ? "var(--accent-vermilion)" : "var(--accent-gold)",
                  backgroundColor: isOpen ? "var(--accent-gold)" : "var(--bg-elevated)",
                  color: isOpen ? "var(--bg-canvas)" : item.lowConfidence ? "var(--accent-vermilion)" : "var(--accent-gold)",
                }}
              >
                {item.shortLabel}
              </button>
              {isOpen ? (
                <div
                  data-pdf-bilingual-card="true"
                  onClick={(e) => e.stopPropagation()}
                  className="pointer-events-auto absolute z-30 rounded-md border p-2.5 shadow-md text-[11.5px] leading-relaxed overflow-y-auto max-h-[34%]"
                  style={{
                    left: `${leftPct}%`,
                    top: `${cardTopPct}%`,
                    width: `${widthPct}%`,
                    minWidth: "180px",
                    borderColor: item.lowConfidence ? "var(--accent-vermilion)" : "var(--accent-gold)",
                    backgroundColor: "color-mix(in srgb, var(--bg-elevated) 92%, transparent)",
                    backdropFilter: "blur(6px)",
                    color: "var(--text-primary)",
                  }}
                >
                  <div className="flex items-center justify-between gap-2 mb-1 text-[10px] font-index" style={{ color: "var(--text-muted)" }}>
                    <span>
                      {item.shortLabel}
                      {item.targetPage ? ` p.${item.targetPage}` : ""}
                      {item.lowConfidence ? " · 低置信" : ` · ${Math.round(item.confidence * 100)}%`}
                    </span>
                    <div className="flex items-center gap-2 shrink-0">
                      {item.targetPage && onJumpParallel ? (
                        <button
                          type="button"
                          onClick={() => onJumpParallel(item.targetEditionId, item.targetPage!)}
                          className="cursor-pointer hover:underline"
                          style={{ color: "var(--accent-gold)" }}
                        >
                          跳转
                        </button>
                      ) : null}
                      <button
                        type="button"
                        onClick={() => setOpenOverlayId(null)}
                        className="cursor-pointer hover:underline"
                      >
                        收起
                      </button>
                    </div>
                  </div>
                  <p className="whitespace-pre-wrap select-text">{item.text}</p>
                </div>
              ) : null}
            </div>
          );
        })}
      </div>

      {/* 页码角标 */}
      <div
        className="pointer-events-none absolute -bottom-6 right-0 font-index text-[10.5px]"
        style={{ color: "var(--text-muted)" }}
      >
        PDF {pageNum}
      </div>
    </div>
  );
});

export function PdfPane({
  bookId,
  slot = "primary",
  editionId = "primary",
  fit, tone, onScale, captureZoom, onShowSidebar, study, bilingualOverlay = false,
}: {
  study: { current: StudyHandle | null };
  captureZoom: Ref<() => void>;
  onShowSidebar?: () => void;
  fit: boolean;
  tone: PageTone;
  onScale: (zoom: number) => void;
  bookId: string;
  slot?: DocSlot;
  editionId?: string;
  bilingualOverlay?: boolean;
}) {
  const {
    manifest,
    panes,
    highlights,
    pendingJump,
    jumpReturn,
    setJumpReturn,
    jumpToPage,
    jumpToEditionPage,
    compareEditionId,
    parallelRevision,
    setCurrentPage,
    setActiveSelection,
    setDictionaryQuery,
    setDictionaryContext,
    setRightCollapsed,
    setActiveRightTab,
    refreshHighlights,
    contentRevision,
    refreshSource,
  } = useReaderStore();

  const paneState = panes[slot] ?? panes.primary;
  const activeDoc =
    editionId !== "primary"
      ? manifest?.editions?.find((e) => e.edition_id === editionId)?.doc
      : slot === "primary"
        ? manifest?.primary_doc
        : manifest?.companion_doc;
  const pageCount = activeDoc?.page_count ?? 1;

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

  const containerRef = useRef<HTMLDivElement | null>(null);
  const [pdfDoc, setPdfDoc] = useState<PDFDocumentProxy | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadErrorKind, setLoadErrorKind] = useState<"pdf_changed" | "other" | null>(null);
  const [syncingSource, setSyncingSource] = useState(false);
  const [baseWidth, setBaseWidth] = useState(612);
  const [available, setAvailable] = useState(0);
  // The scroll offset includes every previous page. Anchor to the visible
  // page itself before either a manual zoom or a change in fitted width.
  const anchor = useRef<{ page: HTMLElement; fraction: number; center: number } | null>(null);
  const capture = useMemo(() => () => {
    const el = containerRef.current;
    if (!el) return;
    const bounds = el.getBoundingClientRect();
    const x = bounds.left + el.clientWidth / 2;
    // The settings popover can be above the page at this point.
    const pageAt = (dy: number) => document.elementsFromPoint(x, bounds.top + dy).find(
      (node): node is HTMLElement => node instanceof HTMLElement && node.hasAttribute("data-page-num") && el.contains(node)
    );
    // At the end of a short book the scroll position is clamped. The top
    // pixel can be on the previous page even though the whole current page
    // fits. Scaling that previous tail can push the reader back a page.
    const current = useReaderStore.getState().panes[slot]?.currentPage;
    const active = el.querySelector<HTMLElement>(`[data-page-num="${current}"]`);
    const rect = active?.getBoundingClientRect();
    if (active && rect && rect.top >= bounds.top && rect.bottom <= bounds.bottom + 1) {
      anchor.current = { page: active, fraction: 0, center: .5 };
    } else {
      const page = pageAt(32) ?? pageAt(64);
      if (page) {
        const r = page.getBoundingClientRect();
        anchor.current = { page, fraction: (bounds.top - r.top) / r.height, center: (x - r.left) / r.width };
      }
    }
    setPopover(null);
  }, [slot]);
  useImperativeHandle(captureZoom, () => capture, [capture]);
  useLayoutEffect(() => {
    const el = containerRef.current!;
    let width = 0;
    const measure = () => {
      if (el.clientWidth === width) return;
      width = el.clientWidth;
      if (fit && !anchor.current) capture();
      setAvailable(Math.max(1, width - 36));
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [capture, fit]);
  useLayoutEffect(() => {
    const el = containerRef.current;
    const mark = anchor.current;
    anchor.current = null;
    if (!el || !mark || !el.contains(mark.page)) return;
    const rect = mark.page.getBoundingClientRect();
    el.scrollTop += rect.top - el.getBoundingClientRect().top + mark.fraction * rect.height;
    el.scrollLeft += rect.left - el.getBoundingClientRect().left + mark.center * rect.width - el.clientWidth / 2;
  }, [available, fit, paneState.zoom]);
  const [defaultRatio, setDefaultRatio] = useState(1.414);
  // Until the PDF mounts there are no visibility measurements. A synthetic
  // first page here can overwrite the saved location during a slow fetch.
  const [visibleMap, setVisibleMap] = useState<Record<number, number>>({});
  const [popover, setPopover] = useState<PopoverState | null>(null);
  const [inlineNote, setInlineNote] = useState<InlineNoteState | null>(null);
  const [inlineNoteDirty, setInlineNoteDirty] = useState(false);
  const [highlightToast, setHighlightToast] = useState<HighlightToastState | null>(null);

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

  const handleInspectHighlight = useCallback((hl: HighlightItem, rect: DOMRect) => {
    setPopover(null);
    setHighlightToast(null);
    setInlineNote((cur) => {
      if (cur?.mode === "inspect" && cur.highlight.highlight_id === hl.highlight_id) return null;
      return {
        mode: "inspect",
        highlight: hl,
        anchor: anchorNotePopover(rect),
      };
    });
  }, []);
  useEffect(() => {
    if (!popover) return;
    const close = () => setPopover(null);
    const outside = (e: PointerEvent) => {
      if (!(e.target instanceof Element && e.target.closest("[data-selection-tools]"))) close();
    };
    const escape = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || isImeEvent(e)) return;
      e.preventDefault();
      e.stopPropagation();
      close();
    };
    window.addEventListener("resize", close);
    document.addEventListener("pointerdown", outside);
    document.addEventListener("keydown", escape, true);
    return () => {
      window.removeEventListener("resize", close);
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("keydown", escape, true);
    };
  }, [popover]);
  const [activePulse, setActivePulse] = useState<{
    pageNum: number;
    bbox: number[] | null;
  } | null>(null);

  // 加载只读 Range 流式 PDF
  useEffect(() => {
    let cancelled = false;
    setPdfDoc(null);
    setLoadError(null);
    setLoadErrorKind(null);
    // A large scan can occupy hundreds of MiB before decoding. Let PDF.js
    // request the ranges it needs instead of streaming the entire file.
    const ranged = pageCount >= 100 && !!activeDoc?.textless_pages?.length;
    const versionKey = `${activeDoc?.sha256 || ""}-${contentRevision}`;
    const url = api.pdfUrl(
      bookId,
      slot,
      editionId !== "primary" ? editionId : undefined,
      versionKey
    );
    const pdfjsBase = new URL("pdfjs/", document.baseURI).href;
    const pdfjsAssets = {
      wasmUrl: `${pdfjsBase}wasm/`,
      cMapUrl: `${pdfjsBase}cmaps/`,
      cMapPacked: true,
      standardFontDataUrl: `${pdfjsBase}standard_fonts/`,
      iccUrl: `${pdfjsBase}iccs/`,
    };
    const controller = new AbortController();
    let task: ReturnType<typeof getDocument> | undefined;
    async function load() {
      const size = activeDoc?.file_size_bytes ?? 0;
      // A quick return to the shelf can cancel PDF.js's network reader twice
      // while it waits for headers. Own the cancellable fetch for small books.
      if (!ranged && slot === "primary" && size > 0 && size <= 16 * 1024 * 1024) {
        const response = await fetch(url, { signal: controller.signal });
        if (!response.ok) {
          const isChanged = response.headers.get("X-Source-Issue") === "pdf_changed";
          const err = new Error(
            isChanged
              ? "原始 PDF 已更新，请点击「同步最新 PDF」刷新本版本"
              : "无法打开 PDF，请检查原件路径和读取权限。"
          ) as Error & { sourceIssue?: string };
          if (isChanged) err.sourceIssue = "pdf_changed";
          throw err;
        }
        if (Number(response.headers.get("content-length")) === size) {
          const data = await response.arrayBuffer();
          if (cancelled) return;
          task = getDocument({ data, ...pdfjsAssets });
        } else {
          await response.body?.cancel();
        }
      }
      if (cancelled) return;
      task ??= getDocument({
        url, ...pdfjsAssets,
        rangeChunkSize: ranged ? 524288 : 262144,
        disableStream: ranged, disableAutoFetch: ranged,
      });
      const doc = await task.promise;
      if (cancelled) return;
      try {
        const p1 = await doc.getPage(1);
        if (cancelled) return;
        const vp = p1.getViewport({ scale: 1 });
        if (vp.width > 0) {
          setBaseWidth(vp.width);
          setDefaultRatio(vp.height / vp.width);
        }
      } catch {
        // Continue with the default page ratio.
      }
      if (!cancelled) setPdfDoc(doc);
    }
    void load().catch(async (err) => {
      if (cancelled) return;
      const issue = (err as { sourceIssue?: string } | null)?.sourceIssue;
      if (issue === "pdf_changed") {
        setLoadErrorKind("pdf_changed");
        setLoadError(err instanceof Error ? err.message : "原始 PDF 已更新，请点击「同步最新 PDF」刷新本版本");
        return;
      }
      try {
        const h = await api.textHealth(bookId, editionId);
        if (!cancelled && h.source_issue === "pdf_changed") {
          setLoadErrorKind("pdf_changed");
          setLoadError(h.source_error || "原始 PDF 已更新，请点击「同步最新 PDF」刷新本版本");
          return;
        }
      } catch {
        // Fall through to standard error reporting.
      }
      if (!cancelled) {
        setLoadErrorKind("other");
        setLoadError(err instanceof Error ? err.message : "PDF 加载失败");
      }
    });
    return () => {
      cancelled = true;
      controller.abort();
      void task?.destroy().catch(error => {
        if (error?.name !== "AbortError") console.warn("PDF cleanup failed", error);
      });
    };
  }, [bookId, slot, editionId, pageCount, activeDoc?.textless_pages?.length, activeDoc?.file_size_bytes, activeDoc?.sha256, contentRevision]);

  const handleSyncSource = useCallback(async () => {
    setSyncingSource(true);
    try {
      await refreshSource(bookId, editionId);
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : "同步失败，请重试");
    } finally {
      setSyncingSource(false);
    }
  }, [bookId, editionId, refreshSource]);

  const jump = pendingJump?.docSlot === slot ? pendingJump : null;
  const openingJump = useRef(jump);
  const [layer, setLayer] = useState<HTMLDivElement | null>(null);
  const [choice, setChoice] = useState({ nonce: 0, index: 0 });
  const index = choice.nonce === jump?.nonce ? choice.index : 0;
  const [nextLayer, setNextLayer] = useState<HTMLDivElement | null>(null);
  const citation = index >= 0 ? jump?.citation : undefined;
  const segments = citation?.segments;
  const phrase = citation?.phrase;
  const start = jump?.pageNum ?? 0;
  const readyLayer = layer?.closest<HTMLElement>("[data-page-num]")?.dataset.pageNum === String(start)
    ? layer : null;
  const continuation = nextLayer?.closest<HTMLElement>("[data-page-num]")?.dataset.pageNum === String(start + 1)
    ? nextLayer : null;
  const staleOcr = !!citation?.ocrRevision && !!readyLayer &&
    readyLayer.dataset.ocrRevision !== citation.ocrRevision;
  const hits = useMemo(() => {
    if (!citation || citation.unverified || staleOcr || !readyLayer) return [];
    const candidates = [segments?.[0] ?? citation.phrase, ...(citation.altPhrases ?? [])].filter(
      Boolean
    );
    for (const candidate of candidates) {
      const matched = citationRects(readyLayer, candidate, citation.search);
      if (matched.length > 0) return matched;
    }
    return [];
  }, [readyLayer, citation, segments, staleOcr]);
  const second = useMemo(
    () => segments && continuation ? citationRects(continuation, segments[1])[0] : undefined,
    [continuation, segments]
  );
  const waiting = !!citation && !citation.unverified &&
    (!readyLayer || (!!segments && start < pageCount && !continuation));
  const selected = segments ? (second && hits.at(-1)) : hits[index];
  const onSecond = !!segments && !!selected && index === 1;
  const focusPage = start + (onSecond ? 1 : 0);
  const failure = citation && !waiting && !selected;

  // The page box is available before PDF.js returns the text layer. Move
  // there once, before visibility observers can persist the previous page.
  // A later text-layer rebuild (e.g. fitting the scrollbar) is not a new jump.
  const positioned = useRef<typeof jump>(null);
  useLayoutEffect(() => {
    if (!jump || !pdfDoc || index < 0 || (waiting && positioned.current === jump)) return;
    const container = containerRef.current;
    const target = container?.querySelector<HTMLElement>(`[data-page-num="${focusPage}"]`);
    if (!container || !target) return;
    positioned.current = jump;
    const bbox = waiting || staleOcr ? null : (onSecond ? second : selected)?.[0] ?? jump.bbox;
    const page = target.getBoundingClientRect();
    const offset = page.top - container.getBoundingClientRect().top;
    const center = bbox ? (bbox[1] + bbox[3]) * page.height / 2 : 0;
    const x = bbox ? (bbox[0] + bbox[2]) * page.width / 2 : 0;
    container.scrollBy({
      top: offset + Math.max(-16, center - container.clientHeight / 2),
      left: bbox ? page.left - container.getBoundingClientRect().left + x - container.clientWidth / 2 : 0,
      // Animating across hundreds of pages causes each intermediate window
      // to request OCR, decode bitmaps and repaint, even for a single jump.
      behavior: waiting || jump.resume || (jump === openingJump.current && !jump.citation) ||
        Math.abs(offset) > 2 * container.clientHeight ||
        window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
    });
    if (waiting) return;
    if (!selected && !jump.resume) {
      setActivePulse({ pageNum: jump.pageNum, bbox: bbox ?? null });
      const timer = setTimeout(() => setActivePulse(null), 2600);
      return () => {
        clearTimeout(timer);
        setActivePulse(null);
      };
    }
    setActivePulse(null);
  }, [jump, pdfDoc, selected, index, waiting, second, onSecond, focusPage, staleOcr]);

  const handleReportVisible = useMemo(
    () => (pageNum: number, ratio: number) => {
      setVisibleMap((prev) => {
        if (ratio <= 0) {
          if (!(pageNum in prev)) return prev;
          const next = { ...prev };
          delete next[pageNum];
          return next;
        }
        return { ...prev, [pageNum]: ratio };
      });
    },
    []
  );

  // 根据可视比例更新当前阅读页码
  useEffect(() => {
    if (!pdfDoc) return;
    // Only a new measurement may change progress, never the stale ratios
    // from before a jump. Prefer the requested page on a visibility tie.
    const current = useReaderStore.getState().panes[slot]?.currentPage;
    if (!current) return;
    let best = current;
    for (const [page, ratio] of Object.entries(visibleMap)) {
      if (ratio > (visibleMap[best] ?? 0)) best = Number(page);
    }
    if (best !== current) setCurrentPage(slot, best);
  }, [pdfDoc, visibleMap, setCurrentPage, slot]);

  const visibleAnchor = paneState.currentPage;
  const [overlayByPage, setOverlayByPage] = useState<Record<number, PdfOverlayItem[]>>({});
  const loadedOverlayPagesRef = useRef<Set<number>>(new Set());

  useEffect(() => {
    loadedOverlayPagesRef.current = new Set();
    setOverlayByPage({});
  }, [bookId, editionId, compareEditionId, parallelRevision, contentRevision, bilingualOverlay]);

  useEffect(() => {
    if (!bilingualOverlay || !compareEditionId || !pdfDoc || slot !== "primary") return;
    const from = Math.max(1, visibleAnchor - 1);
    const to = Math.min(pageCount, visibleAnchor + 1);
    const missing: number[] = [];
    for (let pg = from; pg <= to; pg++) {
      if (!loadedOverlayPagesRef.current.has(pg)) missing.push(pg);
    }
    if (!missing.length) return;
    const reqStart = missing[0];
    const reqEnd = missing[missing.length - 1];
    missing.forEach((pg) => loadedOverlayPagesRef.current.add(pg));
    let cancelled = false;
    const controller = new AbortController();
    void Promise.all([
      api.getReflowPages(bookId, reqStart, reqEnd, slot, controller.signal, editionId !== "primary" ? editionId : undefined),
      api.getParallelSegments(bookId, compareEditionId, reqStart, reqEnd, editionId),
    ])
      .then(([rfPages, parResp]) => {
        if (cancelled) return;
        const matchBySeg = new Map<string, typeof parResp.matches[number]>();
        for (const m of parResp.matches) {
          if ((m.status === "matched" || m.status === "low_confidence") && m.combined_text.trim()) {
            matchBySeg.set(m.source_segment_id, m);
          }
        }
        const nextEntries: Record<number, PdfOverlayItem[]> = {};
        for (const rp of rfPages) {
          const items: PdfOverlayItem[] = [];
          const seenSeg = new Set<string>();
          for (const blk of rp.blocks) {
            if (!blk.segment_id || seenSeg.has(blk.segment_id) || blk.bbox.length !== 4) continue;
            const m = matchBySeg.get(blk.segment_id);
            if (!m) continue;
            seenSeg.add(blk.segment_id);
            const firstTarget = m.target_segments[0];
            items.push({
              segmentId: blk.segment_id,
              bbox: blk.bbox,
              text: m.combined_text.trim(),
              shortLabel: parResp.target_short_label || "译",
              targetEditionId: compareEditionId,
              targetPage: firstTarget?.start_page ?? null,
              confidence: m.confidence,
              lowConfidence: m.status === "low_confidence" || Boolean(m.ocr_low_confidence),
            });
          }
          nextEntries[rp.page_num] = items;
        }
        setOverlayByPage((prev) => ({ ...prev, ...nextEntries }));
      })
      .catch(() => {
        if (!cancelled) {
          missing.forEach((pg) => loadedOverlayPagesRef.current.delete(pg));
        }
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [bilingualOverlay, compareEditionId, pdfDoc, slot, bookId, editionId, visibleAnchor, pageCount, parallelRevision, contentRevision]);
  const pageNumbers = useMemo(
    () => Array.from({ length: pageCount }, (_, i) => i + 1),
    [pageCount]
  );

  const scanned = useMemo(() => new Set(activeDoc?.textless_pages), [activeDoc]);
  const highlightsByPage = useMemo(() => {
    const map: Record<number, HighlightItem[]> = {};
    const targetEdition = editionId !== "primary" ? editionId : slot;
    for (const h of highlights) {
      if (highlightEditionId(h) === targetEdition) {
        (map[h.page_num] ??= []).push(h);
      }
    }
    return map;
  }, [highlights, slot, editionId]);

  const handleAskSelection = () => {
    if (!popover) return;
    setActiveSelection({
      ...popover.selection,
      doc_slot: slot,
      edition_id: editionId !== "primary" ? editionId : undefined,
    });
    onShowSidebar?.();
    setRightCollapsed(false);
    setActiveRightTab("qa");
    setPopover(null);
    window.getSelection()?.removeAllRanges();
  };

  const handleSaveHighlight = async () => {
    if (!popover) return;
    const savedAnchor = popover.anchorRect;
    const created = await api.addHighlight(bookId, {
      doc_slot: slot,
      edition_id: editionId !== "primary" ? editionId : undefined,
      page_num: popover.selection.page_num,
      text: popover.selection.selected_text,
      ocr_revision: popover.selection.ocr_revision,
      rects: popover.selection.rects,
      color: "gold",
    });
    await refreshHighlights(bookId);
    const box = anchorNotePopover(
      new DOMRect(savedAnchor.left, savedAnchor.top, savedAnchor.width, savedAnchor.height),
      60
    );
    setPopover(null);
    window.getSelection()?.removeAllRanges();
    setHighlightToast({ highlight: created, x: box.x, y: box.y, below: box.below });
  };

  const openInlineCreate = () => {
    if (!popover) return;
    const r = popover.anchorRect;
    setHighlightToast(null);
    setInlineNote({
      mode: "create",
      selection: {
        ...popover.selection,
        edition_id: editionId !== "primary" ? editionId : undefined,
      },
      anchor: anchorNotePopover(new DOMRect(r.left, r.top, r.width, r.height)),
    });
    setPopover(null);
    window.getSelection()?.removeAllRanges();
  };

  const studySelection = (section:"选段翻译"|"记录想法") => {
    if (!popover) return;
    study.current?.(section, {
      ...popover.selection,
      edition_id: editionId !== "primary" ? editionId : undefined,
    });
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
    });
    setDictionaryQuery(sel.selected_text.trim().slice(0, 100));
    onShowSidebar?.();
    setRightCollapsed(false);
    setActiveRightTab("glossary");
    setPopover(null);
    // A stale native selection would turn the next drag into a text drag on Windows.
    window.getSelection()?.removeAllRanges();
  };

  return (
    <>
    <StudyTools control={study} pdf={pdfDoc} page={paneState.currentPage}
      connect={()=>{onShowSidebar?.();useReaderStore.getState().requestConnection();}}/>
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
    {jump && failure && (
      <div role="status" className="flex shrink-0 items-center justify-center gap-2 border-b px-2 py-1 text-xs"
        style={{ background: "var(--bg-elevated)", color: "var(--accent-vermilion)", borderColor: "currentColor" }}>
        <span>{citation.ocrRevision ? "未匹配当前 OCR 转写，请对照原图" : citation.unverified ? "引文未通过原文核验" : segments ? "未能完整定位跨页引文" : "未找到精确引文"}
          ，仅定位到第 {start} 页{jump.bbox && !staleOcr ? "的文本块" : ""}。</span>
        <button aria-label="关闭定位提示" className="cursor-pointer p-1"
          onClick={() => setChoice({ nonce: jump.nonce, index: -1 })}>×</button>
      </div>
    )}
    {jump && selected && (
      <div role="group" aria-label="页内引文定位"
        className="citation-strip flex shrink-0 items-center justify-center gap-2 px-3 py-2 text-xs whitespace-nowrap">
        {citation?.ocrRevision && <span>{citation.quality === "reviewed" ? "人工校订" : citation.quality === "low" ? "OCR · 低置信度" : "OCR · 待核对"}</span>}
        <span className="citation-quote min-w-0 truncate" title={phrase}>{phrase}</span>
        {segments && <button className="cursor-pointer whitespace-nowrap underline"
          onClick={() => setChoice({ nonce: jump.nonce, index: onSecond ? 0 : 1 })}>
          {onSecond ? "返回" : "续见"}第 {onSecond ? start : start + 1} 页
        </button>}
        {!segments && hits.length > 1 && <>
          <button aria-label="上一处引文" className="cursor-pointer p-1"
            onClick={() => setChoice({ nonce: jump.nonce, index: (index + hits.length - 1) % hits.length })}>‹</button>
          <span aria-live="polite">{index + 1} / {hits.length}</span>
          <button aria-label="下一处引文" className="cursor-pointer p-1"
            onClick={() => setChoice({ nonce: jump.nonce, index: (index + 1) % hits.length })}>›</button>
        </>}
        <button aria-label="关闭引文定位" className="cursor-pointer p-1"
          onClick={() => setChoice({ nonce: jump.nonce, index: -1 })}>×</button>
      </div>
    )}
    <div
      ref={containerRef}
      onScroll={() => {
        if (popover) setPopover(null);
        if (highlightToast) setHighlightToast(null);
        if (inlineNote?.mode === "inspect" && !inlineNoteDirty) setInlineNote(null);
      }}
      className="relative min-h-0 flex-1 overflow-auto overscroll-contain px-4 py-4"
    >
      {loadError ? (
        <div
          className="mx-auto max-w-md mt-16 border p-5 text-sm space-y-3"
          style={{
            borderColor: loadErrorKind === "pdf_changed" ? "var(--accent-gold)" : "var(--accent-vermilion)",
            backgroundColor: "var(--bg-elevated)",
          }}
        >
          <p
            className="font-semibold"
            style={{ color: loadErrorKind === "pdf_changed" ? "var(--accent-gold)" : "var(--accent-vermilion)" }}
          >
            {loadErrorKind === "pdf_changed" ? "检测到原 PDF 已更新" : "PDF 加载失败"}
          </p>
          <p className="text-xs leading-relaxed" style={{ color: "var(--text-secondary)" }}>
            {loadError}
          </p>
          {loadErrorKind === "pdf_changed" && (
            <button
              type="button"
              disabled={syncingSource}
              onClick={() => void handleSyncSource()}
              className="cursor-pointer rounded-sm px-3.5 py-2 text-xs text-white disabled:opacity-50"
              style={{ background: "var(--accent-gold)" }}
            >
              {syncingSource ? "正在同步最新 PDF…" : "同步最新 PDF"}
            </button>
          )}
        </div>
      ) : !pdfDoc ? (
        <div
          className="mt-20 text-center font-index text-xs"
          style={{ color: "var(--text-muted)" }}
        >
          正在流式载入原始 PDF 页面…
        </div>
      ) : (
        pageNumbers.map((pg) => (
          <PdfPageCanvas
            key={pg}
            pdfDoc={pdfDoc}
            editionId={editionId}
            scanBook={
              slot === "primary" && (activeDoc?.has_text_layer === false || scanned.has(pg))
                ? bookId
                : null
            }
            pageNum={pg}
            zoom={paneState.zoom}
            isVisibleWindow={Math.abs(pg - visibleAnchor) <= (scanned.has(pg) ? 1 : 2) || (!!phrase && start === pg) || (!!segments && start + 1 === pg)}
            onLayer={phrase && start === pg ? setLayer : segments && start + 1 === pg ? setNextLayer : undefined}
            phraseRects={start === pg ? selected : selected && start + 1 === pg ? second : undefined}
            defaultRatio={defaultRatio}
            baseWidth={baseWidth}
            fitWidth={fit ? available : 0}
            onScale={pg === visibleAnchor ? onScale : undefined}
            tone={tone}
            highlights={highlightsByPage[pg] ?? noHighlights}
            pulseBbox={
              !selected && activePulse && activePulse.pageNum === pg ? activePulse.bbox : null
            }
            pulseWholePage={Boolean(
              !selected && activePulse && activePulse.pageNum === pg && !activePulse.bbox
            )}
            bilingualItems={bilingualOverlay ? overlayByPage[pg] : undefined}
            onJumpParallel={(targetEd, targetPg) => void jumpToEditionPage(targetEd, targetPg)}
            onReportVisible={handleReportVisible}
            onTextSelected={setPopover}
            onInspectHighlight={handleInspectHighlight}
          />
        ))
      )}

      {/* 划词悬浮工具条 */}
      {popover ? (
        <div data-selection-tools
          className={"fixed z-50 -translate-x-1/2 flex items-center gap-1 text-sm " +
            (popover.below ? "flex-col" : "-translate-y-full flex-col-reverse")}
          style={{ left: popover.x, top: popover.y, width: popover.width, maxHeight: popover.maxHeight }}>
          <div className="flex shrink-0 flex-wrap justify-center items-center gap-1 px-1 py-1 shadow-sm rounded-sm bg-[var(--border-heavy)] text-[var(--bg-canvas)]">
          <button
            type="button"
            onClick={handleAskSelection}
            className="px-2 py-0.5 text-xs hover:opacity-80 cursor-pointer"
          >
            追问此段
          </button>
          <span className="opacity-30">|</span>
          <button type="button" onClick={()=>studySelection("选段翻译")} className="px-1 py-1 text-xs cursor-pointer">翻译</button>
          <button type="button" onClick={openInlineCreate} className="px-1 py-1 text-xs cursor-pointer">笔记</button>
          {popover.selection.ocr_revision && <span className="text-[10px]">OCR 转写</span>}<button
            type="button"
            onClick={handleSearchTerm}
            className="px-2 py-0.5 text-xs hover:opacity-80 cursor-pointer"
          >
            查术语
          </button>
          <span className="opacity-30">|</span>
          <button
            type="button"
            onClick={() => void handleSaveHighlight()}
            className="px-2 py-0.5 text-xs hover:opacity-80 cursor-pointer"
          >
            高亮保存
          </button>
          </div>
          <QuickDefinition text={popover.selection.selected_text} expand={handleSearchTerm}/>
          {popover.selection.selected_text.trim().length <= 32 &&
            !/[\r\n]/.test(popover.selection.selected_text.trim()) && (
              <TermContextCard
                bookId={bookId}
                query={popover.selection.selected_text}
                sourceEditionId={popover.selection.edition_id ?? editionId}
                sourceSegmentId={popover.selection.segment_id}
                sourcePageNum={popover.selection.page_num}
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
    </div>
    </>
  );
}
