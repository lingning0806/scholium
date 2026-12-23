import {
  ArrowLeft,
  Columns2,
  Languages,
  Maximize2,
  NotebookPen,
  BookMarked,
  Contrast,
  ScanText,
  type LucideIcon,
  Minus,
  Moon,
  PanelLeft,
  PanelRight,
  Plus,
  Search,
  Sun,
  X,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { ReadingSettings, readPreference, savePreference } from "../common/ReadingSettings";
import { TextRepair } from "../common/TextRepair";
import { api } from "../../api/client";
import { getEffectivePageCount, useReaderStore } from "../../store/readerStore";
import type { SearchHit } from "../../types/bookpack";
import { isImeEvent } from "../../utils/ime";
import { useOcrProgress } from "./OcrProgress";
import type { StudyHandle } from "./StudyTools";
import { CitationConnector } from "./CitationConnector";
import { EditionManagerModal } from "./EditionManagerModal";
import { PdfPane } from "./PdfPane";
import { QaSidebar } from "./QaSidebar";
import { ReflowPane } from "./ReflowPane";
import { TocSidebar } from "./TocSidebar";

function ReadingTool({ label, short, icon: Icon, title, onClick }: {
  label: string; short: string; icon: LucideIcon; title?: string; onClick: () => void;
}) {
  const [before, after] = label.split(short);
  return <button type="button" aria-label={label} title={title ?? label} onClick={onClick}
    className="inline-flex items-center gap-1 border border-transparent px-2 py-1 rounded-md cursor-pointer transition-colors text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]">
    <Icon size={14}/>
    <span className="tool-name"><span className="tool-extra">{before}</span>{short}<span className="tool-extra">{after}</span></span>
  </button>;
}

function Divider({ side, value, min, limit, change, onCollapse }: {
  side: "left" | "right";
  value: number;
  min: number;
  limit: number;
  change: (n: number) => void;
  onCollapse?: () => void;
}) {
  const start = useRef({ x: 0, width: 0 });
  const prevBodyRef = useRef<{ cursor: string; userSelect: string } | null>(null);
  const [dragging, setDragging] = useState(false);
  const left = side === "left";
  const direction = left ? 1 : -1;
  const collapseThreshold = left ? 130 : 190;
  const resize = (n: number) => change(Math.max(min, Math.min(limit, n)));
  const reset = () => change(left ? 276 : 396);
  const endDrag = () => {
    setDragging(false);
    if (prevBodyRef.current) {
      document.body.style.cursor = prevBodyRef.current.cursor;
      document.body.style.userSelect = prevBodyRef.current.userSelect;
      prevBodyRef.current = null;
    }
  };
  useEffect(() => endDrag, []);
  return <div role="separator" aria-label={left ? "目录宽度" : "伴读宽度"} aria-orientation="vertical"
    aria-valuenow={value} aria-valuemin={min} aria-valuemax={limit}
    tabIndex={0} title="拖动调整宽度，拖窄自动收起，双击恢复默认宽度"
    className={`w-1 cursor-col-resize hover:bg-[var(--accent-gold)] focus-visible:bg-[var(--accent-gold)] shrink-0 touch-none relative transition-colors before:absolute before:-inset-x-1 before:inset-y-0 before:z-10 ${dragging ? "bg-[var(--accent-gold)]" : ""}`}
    onDoubleClick={reset}
    onKeyDown={e => {
      if (e.key === "Enter") reset();
      else if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        e.preventDefault();
        resize(value + direction * (e.key === "ArrowLeft" ? -16 : 16));
      }
    }}
    onPointerDown={e => {
      if (e.button !== 0) return;
      start.current = { x: e.clientX, width: value };
      prevBodyRef.current = {
        cursor: document.body.style.cursor,
        userSelect: document.body.style.userSelect,
      };
      document.body.style.cursor = "col-resize";
      document.body.style.userSelect = "none";
      setDragging(true);
      e.currentTarget.setPointerCapture(e.pointerId);
    }}
    onPointerMove={e => {
      if (!e.currentTarget.hasPointerCapture(e.pointerId)) return;
      const raw = Math.round(start.current.width + direction * (e.clientX - start.current.x));
      if (onCollapse && raw < collapseThreshold) {
        if (e.currentTarget.hasPointerCapture(e.pointerId)) {
          e.currentTarget.releasePointerCapture(e.pointerId);
        }
        change(start.current.width);
        endDrag();
        onCollapse();
        return;
      }
      resize(raw);
    }}
    onPointerUp={endDrag}
    onPointerCancel={endDrag}
    onLostPointerCapture={endDrag}/>;
}

export function ReaderWorkbench() {
  const {
    theme,
    toggleTheme,
    manifest,
    editions,
    activeEditionId,
    compareEditionId,
    interleavedMode,
    contentRevision,
    panes,
    leftCollapsed,
    rightCollapsed,
    leftWidth,
    rightWidth,
    setLeftCollapsed,
    setRightCollapsed,
    setActiveRightTab,
    setLeftWidth,
    setRightWidth,
    setViewMode,
    setZoom,
    setCompareEdition,
    setInterleavedMode,
    jumpToPage,
    jumpToEditionPage,
    closeBook,
  } = useReaderStore();

  const [width, setWidth] = useState(window.innerWidth);
  const [focus, setFocus] = useState(false);
  useEffect(() => {
    function toggle(e: KeyboardEvent) {
      if ((e.key !== "F8" && e.key !== "Escape") || e.repeat || isImeEvent(e) || e.ctrlKey || e.altKey || e.metaKey || e.shiftKey ||
          document.querySelector("dialog[open], :popover-open, [data-inline-note-popover='true'], [data-scholia-composer='true'], [data-selection-tools]")) return;
      if (e.key === "F8") {
        e.preventDefault();
        setFocus(v => !v);
      } else if (e.key === "Escape") setFocus(false);
    }
    window.addEventListener("keydown", toggle);
    return () => window.removeEventListener("keydown", toggle);
  }, []);
  useEffect(() => {
    const left = Number(readPreference("scholium.width.left"));
    const right = Number(readPreference("scholium.width.right"));
    if (left >= 180 && left <= 480) setLeftWidth(left);
    if (right >= 280 && right <= 680) setRightWidth(right);
  }, [setLeftWidth, setRightWidth]);
  useEffect(() => {
    const timer = setTimeout(() => {
      savePreference("scholium.width.left", String(leftWidth));
      savePreference("scholium.width.right", String(rightWidth));
    }, 180);
    return () => clearTimeout(timer);
  }, [leftWidth, rightWidth]);

  const [showToc, setShowToc] = useState(false);
  const workbenchRef = useRef<HTMLDivElement | null>(null);
  const [original, setOriginal] = useState(() => readPreference("scholium.pdf.tone") === "original");
  const fitKey = "scholium.pdf.fit." + manifest?.book_id;
  const modeKey = "scholium.reader.mode." + manifest?.book_id;
  const [renderMode, setRenderMode] = useState<"pdf" | "reflow">(() =>
    readPreference(modeKey) === "reflow" ? "reflow" : "pdf"
  );
  useEffect(() => {
    setRenderMode(readPreference(modeKey) === "reflow" ? "reflow" : "pdf");
  }, [modeKey]);
  const switchRenderMode = (next: "pdf" | "reflow") => {
    setRenderMode(next);
    savePreference(modeKey, next);
  };
  const [fit, setFit] = useState(() => {
    const saved = readPreference(fitKey);
    return saved === "auto" || (!saved && panes.primary.zoom === 1.15);
  });
  const [scale, setScale] = useState(panes.primary.zoom);
  useEffect(() => {
    const resize = () => { setWidth(window.innerWidth); setShowToc(false); };
    window.addEventListener("resize", resize);
    return () => window.removeEventListener("resize", resize);
  }, []);
  const stacked = width < 560;
  // In compact windows the two side panels share a slot. Keep their saved
  // widths intact so that widening the window restores the preferred layout.
  const compact = width < 1120;
  const hideLeft = focus || leftCollapsed || (compact && !showToc);
  const hideRight = focus || rightCollapsed || (compact && !hideLeft);
  const minimumDocument = Math.min(540, Math.floor(width / 2));
  const remaining = width - minimumDocument;
  const tocLimit = Math.min(480, Math.max(180, remaining - (hideRight ? 4 : 360 + 8)));
  const tocWidth = Math.min(leftWidth, tocLimit);
  const sidebarLimit = Math.min(680, Math.max(280, remaining - (hideLeft ? 4 : tocWidth + 8)));
  const sidebarWidth = Math.min(rightWidth, sidebarLimit);
  const captureZoom = useRef<() => void>(null);
  const study = useRef<StudyHandle>(null);
  const changeScale = (step: number) => {
    if (step === 0 && fit) return;
    if ((step < 0 && scale <= .6) || (step > 0 && scale >= 2.4)) return;
    captureZoom.current?.();
    setFit(step === 0);
    savePreference(fitKey, step === 0 ? "auto" : "manual");
    setZoom("primary", step ? scale + step : 1.15);
  };

  const [pageInput, setPageInput] = useState("");
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const [searchHits, setSearchHits] = useState<SearchHit[]>([]);
  const [searchEditionId, setSearchEditionId] = useState<string>("primary");
  const searchSeqRef = useRef(0);
  const activeScanDoc =
    activeEditionId === "primary"
      ? manifest?.primary_doc
      : manifest?.editions?.find((e) => e.edition_id === activeEditionId)?.doc;
  const activeIsStructured =
    activeScanDoc?.source_type === "epub" || activeScanDoc?.source_type === "markdown";
  const activeEffectiveMode: "pdf" | "reflow" = activeIsStructured ? "reflow" : renderMode;
  const useUnmappedOverlayToc =
    activeEffectiveMode === "reflow" &&
    Boolean(
      activeScanDoc?.source_type === "pdf" &&
        activeScanDoc.reflow_overlay &&
        !activeScanDoc.reflow_overlay.page_mapped
    );
  const prevOverlayTocRef = useRef<{
    bookId: string | null;
    editionId: string;
    overlay: boolean;
    contentRevision: number;
  } | null>(null);
  useEffect(() => {
    const bookId = manifest?.book_id ?? null;
    const prev = prevOverlayTocRef.current;
    prevOverlayTocRef.current = {
      bookId,
      editionId: activeEditionId,
      overlay: useUnmappedOverlayToc,
      contentRevision,
    };
    if (!bookId) return;
    const sameScope = prev?.bookId === bookId && prev?.editionId === activeEditionId;
    const overlayChanged = sameScope && prev?.overlay !== useUnmappedOverlayToc;
    const contentChanged = sameScope && prev?.contentRevision !== contentRevision;
    if (!useUnmappedOverlayToc && !overlayChanged && !contentChanged) return;
    let cancelled = false;
    void api
      .getToc(bookId, activeEditionId !== "primary" ? activeEditionId : undefined, useUnmappedOverlayToc)
      .then((nextToc) => {
        if (cancelled) return;
        const st = useReaderStore.getState();
        if (st.activeBookId === bookId && st.activeEditionId === activeEditionId) {
          useReaderStore.setState({ toc: nextToc });
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [manifest?.book_id, activeEditionId, useUnmappedOverlayToc, contentRevision]);
  useOcrProgress(
    activeScanDoc &&
      activeScanDoc.source_type !== "epub" &&
      activeScanDoc.source_type !== "markdown" &&
      (!activeScanDoc.has_text_layer || !!activeScanDoc.textless_pages?.length)
      ? manifest?.book_id ?? null
      : null,
    activeEditionId
  );
  const [searchError, setSearchError] = useState("");
  const [searching, setSearching] = useState(false);
  const [editionModalOpen, setEditionModalOpen] = useState(false);
  const [pdfBilingualOverlay, setPdfBilingualOverlay] = useState(false);

  useEffect(() => {
    setPdfBilingualOverlay(false);
  }, [manifest?.book_id, activeEditionId, compareEditionId]);

  useEffect(() => {
    searchSeqRef.current += 1;
    setSearchOpen(false);
    setSearchHits([]);
    setSearchError("");
    setSearching(false);
    setSearchEditionId(activeEditionId);
  }, [manifest?.book_id, activeEditionId, contentRevision]);

  if (!manifest) return null;

  const activeEditionEntry =
    activeEditionId !== "primary"
      ? manifest.editions?.find((e) => e.edition_id === activeEditionId)
      : undefined;
  const activeDoc = activeEditionEntry?.doc ?? manifest.primary_doc;
  const isEpub = activeDoc.source_type === "epub" || activeDoc.source_type === "markdown";
  const effectiveMode: "pdf" | "reflow" = isEpub ? "reflow" : renderMode;
  const pageCount = getEffectivePageCount(activeDoc, effectiveMode);
  const curPage = panes.primary.currentPage;

  const activeSummary = editions.find((e) => e.edition_id === activeEditionId);
  const activeShort =
    activeSummary?.short_label ?? (activeDoc.language.toLowerCase().startsWith("en") ? "EN" : "ZH");
  const compareCandidates = editions.filter(
    (e) => e.edition_id !== activeEditionId && (activeEditionId === "primary" || e.edition_id === "primary")
  );
  const compareSummary = compareCandidates.find((e) => e.edition_id === compareEditionId);

  const handlePageSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const num = Number(pageInput);
    if (!Number.isNaN(num) && num >= 1) {
      jumpToPage(Math.min(pageCount, Math.round(num)));
      setPageInput("");
    }
  };

  const handleSearch = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!searchQuery.trim()) return;
    const reqBookId = manifest.book_id;
    const reqEditionId = activeEditionId;
    const seq = ++searchSeqRef.current;
    setSearching(true);
    setSearchError("");
    try {
      const hits = await api.searchBook(
        reqBookId,
        searchQuery.trim(),
        reqEditionId !== "primary" ? reqEditionId : undefined
      );
      if (
        searchSeqRef.current !== seq ||
        useReaderStore.getState().activeBookId !== reqBookId ||
        useReaderStore.getState().activeEditionId !== reqEditionId
      ) {
        return;
      }
      setSearchEditionId(reqEditionId);
      setSearchHits(hits);
      if (!hits.length) setSearchError("未命中。未识别的扫描页尚无可检索文字。");
    } catch {
      if (searchSeqRef.current !== seq) return;
      setSearchHits([]);
      setSearchError("检索失败，请检查逐页文本。");
    } finally {
      if (searchSeqRef.current === seq) setSearching(false);
    }
  };

  return (
    <div
      className="h-screen flex flex-col overflow-hidden"
      style={{ backgroundColor: "var(--bg-canvas)", color: "var(--text-primary)" }}
    >
      {/* 顶部纤细阅读工具栏 */}
      {focus ? <header className="flex items-center justify-between gap-3 px-4 py-1 text-xs text-[var(--text-secondary)]">
        <span className="truncate">{manifest.title}</span>
        <span className="ml-auto shrink-0">{curPage} / {pageCount}</span>
        <button type="button" className="cursor-pointer shrink-0 py-1 hover:underline"
          onClick={() => setFocus(false)}>退出沉浸 · Esc</button>
      </header> : <header
        className="reader-bar border-b px-3.5 py-2 flex items-center justify-between gap-2 shrink-0 text-xs"
        style={{ borderColor: "var(--border-subtle)", backgroundColor: "var(--bg-elevated)" }}
      >
        <div className="flex items-center gap-2 shrink-0 xl:shrink xl:min-w-0">
          <button
            type="button"
            onClick={closeBook}
            className="inline-flex items-center gap-1 border border-transparent px-2 py-1 rounded-md cursor-pointer transition-colors text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
          >
            <ArrowLeft size={12} />
            书架
          </button>

          <div className="editorial-segment">
            <button
              type="button"
              title="导读台"
              data-active="false"
              onClick={() => setViewMode("prelude")}
              className="px-2.5 py-1 cursor-pointer"
            >
              导读台
            </button>
            <button
              type="button"
              data-active="true"
              className="px-2.5 py-1"
            >
              精读台
            </button>
          </div>

          <button
            type="button"
            onClick={() => {
              if (compact) setShowToc(hideLeft);
              setLeftCollapsed(!hideLeft);
            }}
            title="折叠/展开左栏" aria-label="目录" aria-expanded={!hideLeft}
            className="border border-transparent p-1.5 rounded-md cursor-pointer transition-colors text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
          >
            <PanelLeft size={14} />
          </button>

          <span className="font-editorial font-semibold truncate max-w-[14vw] max-xl:hidden">
            {manifest.title}
          </span>
        </div>

        {/* 中央页码与缩放控件 */}
        <div className="flex items-center gap-2">
          <form onSubmit={handlePageSubmit} className="inline-flex items-center gap-1">
            <input
              type="text"
              value={pageInput}
              onChange={(e) => setPageInput(e.target.value)}
              aria-label="跳转页码"
              placeholder={String(curPage)}
              className="w-11 border px-1.5 py-0.5 text-center font-index rounded-md transition-colors focus:border-[var(--accent-gold)] focus:outline-none"
              style={{
                borderColor: "var(--border-subtle)",
                backgroundColor: "var(--bg-canvas)",
              }}
            />
            <span className="font-index" style={{ color: "var(--text-secondary)" }}>
              / {pageCount}
            </span>
          </form>

          {!isEpub && (
            <div
              role="group"
              aria-label="阅读视图"
              className="editorial-segment"
            >
              <button
                type="button"
                aria-pressed={effectiveMode === "pdf"}
                data-active={effectiveMode === "pdf" ? "true" : "false"}
                onClick={() => switchRenderMode("pdf")}
                title="按原版 PDF 页面渲染"
                className="px-2.5 py-0.5 cursor-pointer"
              >
                原版
              </button>
              <button
                type="button"
                aria-pressed={effectiveMode === "reflow"}
                data-active={effectiveMode === "reflow" ? "true" : "false"}
                onClick={() => switchRenderMode("reflow")}
                title="按电子书式流式排版自动折行，支持 Aa 调节字体与版心"
                className="px-2.5 py-0.5 cursor-pointer"
              >
                重排
              </button>
            </div>
          )}

          {effectiveMode === "pdf" && (
            <div
              className="inline-flex items-center border rounded-md bg-[var(--bg-canvas)]"
              style={{ borderColor: "var(--border-subtle)" }}
            >
              <button
                type="button"
                aria-label="缩小页面"
                onClick={() => changeScale(-0.15)}
                className="p-1 cursor-pointer"
              >
                <Minus size={12} />
              </button>
              <button type="button" className="px-1.5 cursor-pointer" aria-label="适合页宽"
                title="恢复适读宽度，自动放大最多 150%，可用加号继续放大" aria-pressed={fit} onClick={() => changeScale(0)}>
                {fit ? "适读 · " : ""}{Math.round(scale * 100)}%
              </button>
              <button
                type="button"
                aria-label="放大页面"
                onClick={() => changeScale(0.15)}
                className="p-1 cursor-pointer"
              >
                <Plus size={12} />
              </button>
            </div>
          )}
        </div>

        {/* 右侧工具 */}
        <div className="flex items-center gap-1.5">
          {effectiveMode === "reflow" && compareCandidates.length > 0 && compareEditionId ? (
            <>
              <button
                type="button"
                aria-label="整页双语对照"
                aria-pressed={interleavedMode}
                title={
                  interleavedMode
                    ? "关闭整页对照，恢复平时单语阅读"
                    : `整页按段展开 ${compareSummary?.short_label ?? ""} 对照`
                }
                onClick={() => setInterleavedMode(!interleavedMode)}
                className="inline-flex items-center gap-1 border px-2 py-1 rounded-md cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
                style={{
                  borderColor: interleavedMode ? "var(--accent-gold)" : "transparent",
                  backgroundColor: interleavedMode ? "var(--accent-gold-soft)" : undefined,
                  color: interleavedMode ? "var(--accent-gold)" : "var(--text-secondary)",
                }}
              >
                <Columns2 size={14} />
                <span className="tool-name">
                  <span className="tool-extra">整页</span>对照
                </span>
              </button>
              {compareCandidates.length > 1 ? (
                <select
                  aria-label="切换对照版本"
                  value={compareEditionId}
                  onChange={(e) => setCompareEdition(e.target.value)}
                  className="border px-1.5 py-0.5 rounded-md text-[11px] font-index max-w-[66px]"
                  style={{
                    borderColor: "var(--border-subtle)",
                    backgroundColor: "var(--bg-canvas)",
                    color: "var(--text-primary)",
                  }}
                >
                  {compareCandidates.map((cand) => (
                    <option key={cand.edition_id} value={cand.edition_id}>
                      {cand.short_label}
                    </option>
                  ))}
                </select>
              ) : null}
            </>
          ) : effectiveMode === "pdf" &&
            compareCandidates.length > 0 &&
            compareEditionId &&
            compareSummary?.alignment_status === "ready" ? (
            <button
              type="button"
              aria-label="原图叠译"
              aria-pressed={pdfBilingualOverlay}
              title={
                pdfBilingualOverlay
                  ? "关闭原版 PDF 透明双语叠层"
                  : `在原版 PDF 页面上叠加 ${compareSummary?.short_label ?? ""} 对照译文胶囊（不遮挡原图与划词）`
              }
              onClick={() => setPdfBilingualOverlay((v) => !v)}
              className="inline-flex items-center gap-1 border px-2 py-1 rounded-md cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
              style={{
                borderColor: pdfBilingualOverlay ? "var(--accent-gold)" : "transparent",
                backgroundColor: pdfBilingualOverlay ? "var(--accent-gold-soft)" : undefined,
                color: pdfBilingualOverlay ? "var(--accent-gold)" : "var(--text-secondary)",
              }}
            >
              <Columns2 size={14} />
              <span className="tool-name">
                <span className="tool-extra">原图</span>叠译
              </span>
            </button>
          ) : null}
          <button
            type="button"
            aria-label="多语言版本管理"
            title="管理或切换多语言平行版本（如英文原版、德文原典）"
            onClick={() => setEditionModalOpen(true)}
            className="inline-flex items-center gap-1 border px-2 py-1 rounded-md cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
            style={{
              borderColor: editions.length > 1 ? "var(--border-subtle)" : "transparent",
              backgroundColor: activeEditionId !== "primary" ? "var(--accent-gold-soft)" : undefined,
              color: activeEditionId !== "primary" ? "var(--accent-gold)" : "var(--text-secondary)",
            }}
          >
            <Languages size={14} />
            <span className="tool-name font-index">
              {editions.length > 1 ? (
                `${activeShort}·${editions.length}版`
              ) : (
                <>
                  <span className="tool-extra">多语</span>版本
                </>
              )}
            </span>
          </button>
          <span className="reader-bar-sep" aria-hidden="true" />
          {activeEditionId === "primary" && !isEpub && !!manifest.primary_doc.textless_pages?.length && <ReadingTool label="识别与笔记" short="识别" icon={ScanText}
            title="本地识别、校订和页批注" onClick={() => {
              if (compact) setShowToc(false);
              setRightCollapsed(false);
              setActiveRightTab("marginalia");
            }}/>}
          {!isEpub && <ReadingTool label="脚注与尾注" short="脚注" icon={BookMarked} onClick={()=>study.current?.("脚注与尾注")}/>}
          <ReadingTool label="全书笔记" short="笔记" icon={NotebookPen} onClick={()=>study.current?.("全书笔记")}/>
          <ReadingTool label="全书检索" short="检索" icon={Search} title="搜索全书正文关键词"
            onClick={() => setSearchOpen(v => !v)}/>
          <span className="reader-bar-sep" aria-hidden="true" />

          {effectiveMode === "pdf" && (
            <button type="button" aria-label="PDF 自适应底色" aria-pressed={!original}
              className="border border-transparent px-2 py-1 rounded-md cursor-pointer transition-colors text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
              title={original ? "切换为跟随阅读主题" : "查看原始颜色，适合核对插图与照片"}
              onClick={() => {
                savePreference("scholium.pdf.tone", original ? "auto" : "original");
                setOriginal(!original);
              }}>
              <Contrast className="inline" size={14}/><span className="tool-name tool-extra ml-1">{original ? "PDF 原色" : "随主题"}</span>
            </button>
          )}
          <button type="button" aria-label="沉浸阅读" title="沉浸阅读 (F8)，全屏可按 F11"
            aria-keyshortcuts="F8" onClick={() => setFocus(true)}
            className="border border-transparent p-1.5 rounded-md cursor-pointer transition-colors text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]">
            <Maximize2 size={13}/>
          </button>
          <ReadingSettings
            pdf={effectiveMode === "pdf" ? { scale, fit, change: changeScale } : undefined}
            defaultSection={effectiveMode === "reflow" ? "reflow" : undefined}
            rightInset={hideRight || stacked ? 0 : sidebarWidth}
          />
          <button
            type="button"
            aria-label="切换日夜主题"
            onClick={toggleTheme}
            className="border border-transparent p-1.5 rounded-md cursor-pointer transition-colors text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
          >
            {theme === "paper" ? <Moon size={13} /> : <Sun size={13} />}
          </button>

          <button
            type="button"
            onClick={() => {
              if (compact && !hideLeft) { setShowToc(false); setRightCollapsed(false); }
              else setRightCollapsed(!rightCollapsed);
            }}
            title="折叠/展开右栏" aria-label="伴读与笔记" aria-expanded={!hideRight}
            className="border border-transparent p-1.5 rounded-md cursor-pointer transition-colors text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
          >
            <PanelRight size={14} />
          </button>
        </div>
      </header>}

      <TextRepair key={`${manifest.book_id}:${activeEditionId}`} bookId={manifest.book_id} editionId={activeEditionId} />
      {/* 三栏主工作区 */}
      <div
        ref={workbenchRef}
        className={"relative flex-1 flex overflow-hidden" + (stacked ? " flex-col" : "")}
      >
        {!hideLeft ? (
          <>
            <div style={stacked ? {width:"100%", height:"30%"} : {width:tocWidth}} className="shrink-0 h-full min-w-0 overflow-hidden">
              <TocSidebar onShowTerms={()=>setShowToc(false)}/>
            </div>
            {!stacked && (
              <Divider
                side="left"
                value={tocWidth}
                min={180}
                limit={tocLimit}
                change={setLeftWidth}
                onCollapse={() => { setShowToc(false); setLeftCollapsed(true); }}
              />
            )}
          </>
        ) : null}

        {/* 中栏：主读 PDF.js 阅读区（绝对主角） */}
        <main className="flex-1 flex flex-col min-w-0 overflow-hidden relative bg-[var(--reader-desk)]">

          {/* 浮动全书检索抽屉 */}
          {searchOpen && !focus ? (
            <div
              className="shrink-0 max-h-[35%] flex flex-col border-b"
              style={{
                borderColor: "var(--border-heavy)",
                backgroundColor: "var(--bg-elevated)",
              }}
            >
              <form
                onSubmit={handleSearch}
                className="p-2 border-b flex items-center gap-1.5"
                style={{ borderColor: "var(--border-hairline)" }}
              >
                <input
                  type="text"
                  autoFocus
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder="输入原文或中文关键词检索全书…"
                  className="flex-1 min-w-0 border px-2 py-1 text-xs rounded-[2px]"
                  style={{
                    borderColor: "var(--border-hairline)",
                    backgroundColor: "var(--bg-canvas)",
                  }}
                />
                <button
                  type="submit"
                  className="px-2.5 py-1 text-xs rounded-[2px] cursor-pointer"
                  style={{ backgroundColor: "var(--border-heavy)", color: "var(--bg-canvas)" }}
                >
                  {searching ? "…" : "搜"}
                </button>
                <button
                  type="button"
                  onClick={() => setSearchOpen(false)}
                  className="p-1 cursor-pointer"
                >
                  <X size={13} />
                </button>
              </form>
              <div className="flex-1 overflow-y-auto divide-y" style={{ borderColor: "var(--border-hairline)" }}>
                {searchHits.length === 0 ? (
                  <div className="p-4 text-center text-xs" style={{ color: "var(--text-muted)" }}>
                    {searchError || "检索原生文字及已识别的扫描页，点击结果回看原图。"}
                  </div>
                ) : (
                  searchHits.map((hit, idx) => (
                    <button
                      key={`${hit.page_num}-${idx}`}
                      type="button"
                      onClick={() => {
                        setSearchOpen(false);
                        if (hit.source_kind === "overlay_unmapped" && effectiveMode !== "reflow") {
                          switchRenderMode("reflow");
                        }
                        const cit =
                          hit.ocr && hit.phrase
                            ? {
                                phrase: hit.phrase,
                                ocrRevision: hit.ocr.revision,
                                quality: hit.ocr.quality,
                                search: true,
                              }
                            : undefined;
                        if (searchEditionId !== activeEditionId) {
                          void jumpToEditionPage(searchEditionId, hit.page_num, cit);
                        } else {
                          jumpToPage(hit.page_num, hit.bbox ?? null, "primary", cit);
                        }
                      }}
                      className="w-full text-left p-2.5 text-xs hover:bg-[var(--bg-surface)] cursor-pointer space-y-1"
                    >
                      <div className="font-index text-[10.5px]" style={{ color: "var(--accent-vermilion)" }}>
                        {hit.ocr
                          ? `PDF p.${hit.page_num} · ${
                              hit.ocr.quality === "reviewed"
                                ? "人工校订"
                                : (hit.ocr.quality === "low" ? "低置信度 OCR" : "OCR 待核对") +
                                  " · " +
                                  Math.round(hit.ocr.confidence * 100) +
                                  "%"
                            }`
                          : hit.source_kind === "overlay_unmapped"
                            ? `MD 精排 · p.${hit.page_num}`
                            : hit.source_kind === "overlay_mapped"
                              ? `PDF p.${hit.page_num} · MD 精排`
                              : hit.source_kind === "markdown"
                                ? `MD · p.${hit.page_num}`
                                : hit.source_kind === "epub"
                                  ? `EPUB · p.${hit.page_num}`
                                  : `PDF p.${hit.page_num} · 原生文字`}
                      </div>
                      <div className="line-clamp-2" style={{ color: "var(--text-secondary)" }}>
                        {hit.snippet}
                      </div>
                    </button>
                  ))
                )}
              </div>
            </div>
          ) : null}
          {effectiveMode === "reflow" ? (
            <ReflowPane
              key={`${manifest.book_id}:${activeEditionId}`}
              study={study}
              bookId={manifest.book_id}
              slot="primary"
              editionId={activeEditionId}
              onSwitchToPdf={(pg) => {
                const st = useReaderStore.getState();
                const curDoc =
                  st.activeEditionId === "primary"
                    ? st.manifest?.primary_doc
                    : st.manifest?.editions?.find((e) => e.edition_id === st.activeEditionId)?.doc;
                if (curDoc?.source_type === "epub" || curDoc?.source_type === "markdown") return;
                switchRenderMode("pdf");
                jumpToPage(pg);
              }}
            />
          ) : (
            <PdfPane
              key={`${manifest.book_id}:${activeEditionId}`}
              study={study}
              captureZoom={captureZoom}
              bookId={manifest.book_id}
              slot="primary"
              editionId={activeEditionId}
              fit={fit}
              onShowSidebar={() => { setShowToc(false); setFocus(false); }}
              onScale={setScale}
              tone={original ? "original" : theme}
              bilingualOverlay={pdfBilingualOverlay}
            />
          )}
        </main>

        {!stacked && !hideRight && (
          <Divider
            side="right"
            value={sidebarWidth}
            min={280}
            limit={sidebarLimit}
            change={setRightWidth}
            onCollapse={() => setRightCollapsed(true)}
          />
        )}
        <div hidden={hideRight}
          style={stacked ? {width:"100%",height:"55%"} : {width:sidebarWidth}}
          className="shrink-0 h-full min-w-0 overflow-hidden">
          <QaSidebar />
        </div>
        <CitationConnector
          containerRef={workbenchRef}
          renderMode={effectiveMode}
          stacked={stacked}
        />
      </div>

      <EditionManagerModal
        open={editionModalOpen}
        bookId={manifest.book_id}
        onClose={() => setEditionModalOpen(false)}
      />
    </div>
  );
}
