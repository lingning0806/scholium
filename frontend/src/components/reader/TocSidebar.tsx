import { ArrowRight, RefreshCw } from "lucide-react";
import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { useReaderStore } from "../../store/readerStore";
import type { TocNode } from "../../types/bookpack";
import { ScholarlyMarkdown } from "../common/ScholarlyMarkdown";

function flattenToc(nodes: TocNode[]): TocNode[] {
  return nodes.flatMap(node => [node, ...flattenToc(node.children ?? [])]);
}

function normalizeTitle(t: string): string {
  return t.replace(/\s+/g, "").toLowerCase();
}

type Tab = "toc" | "chapter";

export function TocSidebar({
  onShowTerms,
  onTabChange,
}: {
  onShowTerms: () => void;
  onTabChange?: (tab: Tab) => void;
}) {
  const {
    activeBookId, activeEditionId, manifest, editions, toc, prelude, panes, jumpToPage, reparseToc, setViewMode,
    setRightCollapsed, setActiveRightTab, setDictionaryQuery,
  } = useReaderStore();
  const [reparsing, setReparsing] = useState(false);
  const [scanningOcrToc, setScanningOcrToc] = useState(false);
  const [reparseHint, setReparseHint] = useState("");
  const [tab, setTab] = useState<Tab>("toc");
  const currentPage = panes.primary.currentPage;
  const nodes = useMemo(() => flattenToc(toc?.nodes ?? []), [toc]);
  const containsPage = (n: {start_page: number; end_page: number}) =>
    currentPage >= n.start_page && currentPage <= n.end_page;
  const active = nodes.reduce<TocNode | undefined>((best, node) =>
    containsPage(node) && (!best || node.level >= best.level) ? node : best, undefined);
  const briefs = prelude?.chapter_briefs.filter(containsPage) ?? [];
  // A chapter may cover many subsections. Keep its own title and range in that case.
  const brief = briefs.find(b => b.node_id === active?.node_id) ??
    briefs.sort((a,b) => (a.end_page-a.start_page) - (b.end_page-b.start_page))[0];
  const matchingNode = brief && nodes.find(n=>n.node_id === brief.node_id);
  const mismatch = matchingNode && normalizeTitle(matchingNode.title) !== normalizeTitle(brief.title);

  const list = useRef<HTMLDivElement>(null);
  const row = useRef<HTMLButtonElement>(null);
  const browsing = useRef(false);
  const chapter = useRef<HTMLDivElement>(null);

  function browse() {
    // Cancel a pending animation when a wheel, touch or scrollbar takes over.
    const el = list.current;
    if (el && !browsing.current) el.scrollTo({top:el.scrollTop, behavior:"instant"});
    browsing.current = true;
  }

  useLayoutEffect(() => {
    const el = list.current;
    if (tab !== "toc" || !el) return;
    const reveal = (animate: boolean) => {
      const button = row.current;
      if (!button || browsing.current) return;
      const bounds = el.getBoundingClientRect();
      const item = button.getBoundingClientRect();
      const delta = item.top < bounds.top ? item.top - bounds.top - 8 :
        item.bottom > bounds.bottom ? item.bottom - bounds.bottom + 8 : 0;
      if (delta) el.scrollBy({
        // On long jumps leave context on both sides of the new section.
        top: Math.abs(delta) >= el.clientHeight ? item.top - bounds.top - el.clientHeight * .4 : delta,
        behavior: animate && Math.abs(delta) < el.clientHeight &&
          !window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "smooth" : "instant",
      });
    };
    reveal(true);
    let height = el.clientHeight;
    const observer = new ResizeObserver(() => {
      if (height !== el.clientHeight) { height = el.clientHeight; reveal(false); }
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, [tab, currentPage, active?.node_id]);

  useLayoutEffect(() => {
    if (chapter.current) chapter.current.scrollTop = 0;
  }, [brief?.node_id]);

  function selectTab(next: Tab) {
    browsing.current = false;
    setTab(next);
    onTabChange?.(next);
  }

  const jumpFromBrief = (pg: number, quote?: string, sourceEl?: HTMLElement | null) => {
    const ref = prelude?.inline_citations?.find(c => c.page_num === pg && c.requested_quote === quote);
    jumpToPage(pg, ref?.bbox, "primary", quote ? {
      phrase: quote, segments: ref?.segments, unverified: !ref?.verified,
    } : undefined, sourceEl);
  };

  const currentDocMeta = useMemo(() => {
    if (activeEditionId === "primary") {
      return {
        hasTextLayer: manifest?.primary_doc.has_text_layer ?? true,
        sourceType: manifest?.primary_doc.source_type ?? "pdf",
        tocSource: manifest?.primary_doc.toc_source ?? "pdf_outline",
      };
    }
    const edSummary = editions.find(e => e.edition_id === activeEditionId);
    const edManifest = manifest?.editions?.find(e => e.edition_id === activeEditionId);
    return {
      hasTextLayer: edSummary?.has_text_layer ?? edManifest?.doc.has_text_layer ?? true,
      sourceType: edSummary?.source_type ?? edManifest?.doc.source_type ?? "pdf",
      tocSource: edManifest?.doc.toc_source ?? "pdf_outline",
    };
  }, [activeEditionId, manifest, editions]);
  const currentHasTextLayer = currentDocMeta.hasTextLayer;
  const showScanTocFallback =
    currentDocMeta.sourceType === "pdf" &&
    nodes.length > 0 &&
    (currentDocMeta.tocSource === "heuristic" || currentDocMeta.tocSource === "ocr_headings");

  async function handleReparse(scanTocOcr = false) {
    if (!activeBookId || reparsing) return;
    setReparsing(true);
    setScanningOcrToc(scanTocOcr);
    if (scanTocOcr) setReparseHint("正在扫描前部目录页，请稍候…");
    try {
      const next = await reparseToc(activeBookId, { edition: activeEditionId, scanTocOcr });
      const count = flattenToc(next.nodes).length;
      setReparseHint(
        count > 0
          ? `已识别 ${count} 节`
          : currentHasTextLayer
            ? "未识别到目录条目"
            : "暂未从前 20 页或已识别内容发现目录，可先 OCR 目录页或对齐主版后重试"
      );
      setTimeout(() => setReparseHint(""), count > 0 ? 2600 : 4200);
    } catch (err) {
      setReparseHint(err instanceof Error ? err.message : "重解析失败");
    } finally {
      setReparsing(false);
      setScanningOcrToc(false);
    }
  }

  return <aside aria-label="章节导航"
    className="h-full min-w-0 flex flex-col border-r border-[var(--border-hairline)] bg-[var(--bg-elevated)]">
    <div className="relative flex items-center border-b border-[var(--border-hairline)] px-2 gap-2 shrink-0">
      <div role="tablist" aria-label="阅读导航" className="flex flex-1 text-xs"
        onKeyDown={e=>{
          if (!["ArrowLeft","ArrowRight","Home","End"].includes(e.key)) return;
          e.preventDefault();
          const next = e.key === "Home" ? "toc" : e.key === "End" ? "chapter" : tab === "toc" ? "chapter" : "toc";
          selectTab(next);
          document.getElementById("nav-tab-"+next)?.focus({preventScroll:true});
        }}>
        {(["toc","chapter"] as const).map(id=>
          <button key={id} role="tab" id={"nav-tab-"+id} aria-selected={tab===id}
            aria-controls={"nav-panel-"+id} tabIndex={tab===id ? 0 : -1}
            className="reader-nav-tab" onClick={()=>selectTab(id)}>
            {id==="toc" ? "目录" : "本章导读"}
          </button>)}
      </div>
      {tab==="toc" && <>
        <button type="button" onClick={()=>void handleReparse()}
          disabled={reparsing || !activeBookId} aria-label="重新识别章节目录"
          aria-describedby="toc-reparse-tip"
          className="peer p-1.5 rounded-sm cursor-pointer disabled:opacity-40 text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]">
          <RefreshCw size={13} className={reparsing ? "animate-spin" : ""}/>
        </button>
        <span id="toc-reparse-tip" role="tooltip"
          className="pointer-events-none absolute right-2 top-full mt-1 z-30 max-w-[calc(100%-1rem)] rounded-sm bg-[var(--text-primary)] px-2 py-1 text-[11px] leading-snug text-[var(--bg-elevated)] shadow-[var(--shadow-card-hover)] opacity-0 -translate-y-0.5 transition-[opacity,transform] duration-150 delay-75 motion-reduce:transition-none motion-reduce:translate-y-0 peer-hover:opacity-100 peer-hover:translate-y-0 peer-focus-visible:opacity-100 peer-focus-visible:translate-y-0">
          重新识别章节目录（不修改原 PDF）
        </span>
      </>}
    </div>
    {reparseHint && <p role="status" className="text-xs break-words p-2">{reparseHint}</p>}
    <div ref={list} id="nav-panel-toc" role="tabpanel" aria-labelledby="nav-tab-toc"
      hidden={tab!=="toc"} className="flex-1 min-h-0 overflow-y-auto overscroll-contain py-2"
      onWheel={browse} onPointerDown={browse} onPointerLeave={()=>{browsing.current=false;}}
      onKeyDown={browse} onBlur={e=>{if (!e.currentTarget.contains(e.relatedTarget)) browsing.current=false;}}>
      {nodes.map(node => {
        const current = node === active;
        return <button key={node.node_id} ref={current ? row : undefined} type="button"
          aria-current={current ? "location" : undefined} data-active-toc={current || undefined}
          onClick={()=>{browsing.current=false; jumpToPage(node.start_page);}} title={node.title}
          className="reader-toc-row"
          style={{paddingLeft: 12 + Math.min(5,Math.max(0,node.level-1))*13}}>
          <span className="truncate">{node.title}</span>
          <span className="font-index text-[11px] shrink-0">{node.start_page}</span>
        </button>;
      })}
      {showScanTocFallback && (
        <div className="px-3 pt-2 mt-1 border-t border-[var(--border-hairline)] text-[11px] text-[var(--text-secondary)]">
          <button
            type="button"
            data-scan-ocr-toc-fallback="true"
            disabled={reparsing || !activeBookId}
            onClick={() => void handleReparse(true)}
            className="underline cursor-pointer hover:text-[var(--accent-gold)] disabled:opacity-50"
          >
            {scanningOcrToc ? "正在扫描目录页…" : "目录识别不准？扫描前部目录页重建"}
          </button>
        </div>
      )}
      {!nodes.length && (
        <div className="px-3 py-2 space-y-2 text-xs text-[var(--text-secondary)]">
          <p>
            {!currentHasTextLayer
              ? "当前版本为纯扫描 PDF（无内置文字层），可定向识别前部印刷目录页，或从已 OCR / 已对齐版本生成目录。"
              : "无目录条目"}
          </p>
          {!currentHasTextLayer ? (
            <div className="flex flex-col gap-1.5">
              <button
                type="button"
                data-scan-ocr-toc-btn="true"
                disabled={reparsing || !activeBookId}
                onClick={() => void handleReparse(true)}
                className="w-full text-left px-2.5 py-1.5 rounded-sm border cursor-pointer disabled:opacity-50"
                style={{
                  borderColor: "var(--accent-gold)",
                  backgroundColor: "var(--accent-gold-soft)",
                  color: "var(--accent-gold)",
                }}
              >
                {scanningOcrToc ? "正在扫描目录页…" : "扫描目录页生成目录"}
              </button>
              <button
                type="button"
                data-extract-ocr-toc-btn="true"
                disabled={reparsing || !activeBookId}
                onClick={() => void handleReparse(false)}
                className="w-full text-left px-2.5 py-1.5 rounded-sm border cursor-pointer disabled:opacity-50"
                style={{
                  borderColor: "var(--border-hairline)",
                  backgroundColor: "var(--bg-canvas)",
                  color: "var(--text-primary)",
                }}
              >
                {reparsing && !scanningOcrToc ? "正在提取…" : "从已识别/主版提取"}
              </button>
            </div>
          ) : (
            <button
              type="button"
              disabled={reparsing || !activeBookId}
              onClick={() => void handleReparse(false)}
              className="underline cursor-pointer text-[var(--accent-gold)] disabled:opacity-50"
            >
              重新识别目录
            </button>
          )}
        </div>
      )}
    </div>

    <div id="nav-panel-chapter" role="tabpanel" aria-labelledby="nav-tab-chapter"
      hidden={tab!=="chapter"} tabIndex={0} ref={chapter}
      className="flex-1 min-h-0 overflow-y-auto overscroll-contain px-4 py-4 text-sm leading-relaxed break-words">
      {tab==="chapter" && <>
        <button className="inline-flex gap-1.5 items-center text-xs cursor-pointer text-[var(--accent-gold)] hover:underline"
          onClick={()=>setViewMode("prelude",brief?.node_id)}>
          {brief ? "在导读台全宽查看" : "前往导读台"}<ArrowRight size={13}/>
        </button>
        {brief ? <article key={brief.node_id} className="mt-4 space-y-4">
          <div>
            <h2 className="font-editorial font-semibold text-lg">{brief.title}</h2>
            <p className="font-index text-xs text-[var(--text-secondary)] mt-1">p.{brief.start_page}–{brief.end_page}</p>
          </div>
          {mismatch && <p className="text-xs text-[var(--accent-vermilion)]">导读标题与当前目录不同，请对照原文核查。</p>}
          <ScholarlyMarkdown variant="sidebar" content={brief.core_thesis} onJumpPage={jumpFromBrief}/>
          {brief.argument_steps.length > 0 && <details>
            <summary className="cursor-pointer text-[var(--accent-gold)]">展开论证与回读问题</summary>
            {brief.argument_steps.map((step,i)=>
              <ScholarlyMarkdown key={i} content={step} variant="sidebar" onJumpPage={jumpFromBrief}/>)}
          </details>}
          {brief.polemical_targets.length > 0 && <p>交锋对象　{brief.polemical_targets.join("、")}</p>}
          <div className="flex flex-wrap gap-2">{brief.key_terms.map((term,i)=>
            <button key={i} className="text-xs border border-[var(--border-hairline)] rounded-sm px-2 py-1 max-w-full truncate cursor-pointer"
              onClick={()=>{ onShowTerms(); setDictionaryQuery(term); setRightCollapsed(false); setActiveRightTab("glossary"); }}>
              {term}
            </button>)}</div>
        </article> : <p className="mt-5 text-[var(--text-secondary)]">第 {currentPage} 页暂无对应章节导读。</p>}
      </>}
    </div>
  </aside>;
}
