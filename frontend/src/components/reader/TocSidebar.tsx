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
    activeBookId, toc, prelude, panes, jumpToPage, reparseToc, setViewMode,
    setRightCollapsed, setActiveRightTab, setDictionaryQuery,
  } = useReaderStore();
  const [reparsing, setReparsing] = useState(false);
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

  async function handleReparse() {
    if (!activeBookId || reparsing) return;
    setReparsing(true);
    try {
      const next = await reparseToc(activeBookId);
      setReparseHint("已识别 " + flattenToc(next.nodes).length + " 节");
      setTimeout(() => setReparseHint(""), 2600);
    } catch (err) {
      setReparseHint(err instanceof Error ? err.message : "重解析失败");
    } finally { setReparsing(false); }
  }

  return <aside aria-label="章节导航"
    className="h-full min-w-0 flex flex-col border-r border-[var(--border-hairline)] bg-[var(--bg-elevated)]">
    <div className="flex items-center border-b border-[var(--border-hairline)] px-2 gap-2 shrink-0">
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
      {tab==="toc" && <button type="button" onClick={()=>void handleReparse()}
        disabled={reparsing || !activeBookId} aria-label="重新识别章节目录"
        title="不修改原 PDF，重新识别章节目录"
        className="p-1.5 rounded-sm cursor-pointer disabled:opacity-40 text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]">
        <RefreshCw size={13} className={reparsing ? "animate-spin" : ""}/>
      </button>}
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
      {!nodes.length && <p className="px-3 py-2 text-xs text-[var(--text-secondary)]">无目录条目</p>}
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
