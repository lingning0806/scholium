import { ChevronDown, ChevronRight, RefreshCw } from "lucide-react";
import { useMemo, useState } from "react";
import { useReaderStore } from "../../store/readerStore";
import type { TocNode } from "../../types/bookpack";
import { ScholarlyMarkdown } from "../common/ScholarlyMarkdown";

function flattenToc(nodes: TocNode[]): TocNode[] {
  const out: TocNode[] = [];
  for (const n of nodes) {
    out.push(n);
    if (n.children?.length) {
      out.push(...flattenToc(n.children));
    }
  }
  return out;
}

function normalizeTitle(t: string): string {
  return t.replace(/\s+/g, "").toLowerCase();
}

function TocItem({
  node,
  currentPage,
  onJump,
}: {
  node: TocNode;
  currentPage: number;
  onJump: (p: number) => void;
}) {
  const isCurrent = currentPage >= node.start_page && currentPage <= node.end_page;
  return (
    <div className="min-w-0">
      <button
        type="button"
        onClick={() => onJump(node.start_page)}
        title={node.title}
        className="w-full text-left py-1.5 pr-2.5 flex items-baseline justify-between gap-2 text-xs transition-colors cursor-pointer min-w-0"
        style={{
          paddingLeft: `${Math.max(10, node.level * 12)}px`,
          color: isCurrent ? "var(--text-primary)" : "var(--text-secondary)",
          fontWeight: isCurrent ? 600 : 400,
          backgroundColor: isCurrent ? "var(--accent-gold-soft)" : "transparent",
          borderLeft: isCurrent
            ? "2px solid var(--accent-gold)"
            : "2px solid transparent",
        }}
      >
        <span className="truncate min-w-0">{node.title}</span>
        <span className="font-index text-[10px] shrink-0" style={{ color: "var(--text-muted)" }}>
          {node.start_page}
        </span>
      </button>
      {node.children.map((child) => (
        <TocItem
          key={child.node_id}
          node={child}
          currentPage={currentPage}
          onJump={onJump}
        />
      ))}
    </div>
  );
}

export function TocSidebar() {
  const {
    activeBookId,
    toc,
    prelude,
    panes,
    jumpToPage,
    reparseToc,
    setViewMode,
    setRightCollapsed,
    setActiveRightTab,
  } = useReaderStore();
  const [reparsing, setReparsing] = useState(false);
  const [reparseHint, setReparseHint] = useState<string | null>(null);
  const [briefOpen, setBriefOpen] = useState(true);
  const currentPage = panes.primary.currentPage;

  const activeTocNode = useMemo(() => {
    const flat = flattenToc(toc?.nodes ?? []);
    let best: TocNode | null = null;
    for (const node of flat) {
      if (currentPage >= node.start_page && currentPage <= node.end_page) {
        if (!best || node.level >= best.level) {
          best = node;
        }
      }
    }
    return best;
  }, [toc, currentPage]);

  const activeBrief = prelude?.chapter_briefs.find(
    (b) => currentPage >= b.start_page && currentPage <= b.end_page
  );

  const briefTitleMismatch =
    Boolean(activeTocNode && activeBrief) &&
    normalizeTitle(activeTocNode!.title) !== normalizeTitle(activeBrief!.title);

  const jumpFromBrief = (pg: number, quote?: string) => {
    const ref = prelude?.inline_citations?.find(c => c.page_num === pg && c.requested_quote === quote);
    jumpToPage(pg, ref?.bbox, "primary", quote ? {
      phrase: quote, segments: ref?.segments, unverified: !ref?.verified,
    } : undefined);
  };

  const handleReparse = async () => {
    if (!activeBookId || reparsing) return;
    setReparsing(true);
    setReparseHint(null);
    try {
      const next = await reparseToc(activeBookId);
      setReparseHint(`已识别 ${next.nodes.length} 节`);
      setTimeout(() => setReparseHint(null), 2600);
    } catch (err) {
      setReparseHint(err instanceof Error ? err.message : "重解析失败");
    } finally {
      setReparsing(false);
    }
  };

  return (
    <aside
      className="h-full w-full min-w-0 flex flex-col border-r overflow-hidden"
      style={{
        borderColor: "var(--border-hairline)",
        backgroundColor: "var(--bg-surface)",
      }}
    >
      {/* 目录树 */}
      <div className="flex-1 min-w-0 overflow-y-auto overflow-x-hidden py-3">
        <div className="px-3 pb-2 flex items-center justify-between gap-1 min-w-0">
          <span
            className="font-index text-[10.5px] uppercase tracking-wider truncate"
            style={{ color: "var(--text-muted)" }}
          >
            目录 · CONTENTS
          </span>
          <button
            type="button"
            onClick={() => void handleReparse()}
            disabled={reparsing || !activeBookId}
            title="不修改原 PDF，重新识别章节目录"
            className="p-1 rounded-[2px] border cursor-pointer disabled:opacity-40 flex items-center gap-1 text-[10px] font-index shrink-0"
            style={{
              borderColor: "var(--border-hairline)",
              color: "var(--text-secondary)",
              backgroundColor: "var(--bg-elevated)",
            }}
          >
            <RefreshCw size={11} className={reparsing ? "animate-spin" : ""} />
            {reparseHint ? <span>{reparseHint}</span> : null}
          </button>
        </div>
        {toc?.nodes.length ? (
          toc.nodes.map((n) => (
            <TocItem
              key={n.node_id}
              node={n}
              currentPage={currentPage}
              onJump={(p) => jumpToPage(p)}
            />
          ))
        ) : (
          <div className="px-3 text-xs" style={{ color: "var(--text-muted)" }}>
            无目录条目
          </div>
        )}
      </div>

      {/* 当前章微导读卡（随翻页联动，严格禁止横向溢出） */}
      {activeBrief && <div
        className={`border-t min-w-0 overflow-x-hidden ${briefOpen ? "max-h-[48%] overflow-y-auto" : "shrink-0"}`}
        style={{
          borderColor: "var(--border-hairline)",
          backgroundColor: "var(--bg-elevated)",
        }}
      >
        <button
          type="button"
          onClick={() => setBriefOpen((v) => !v)}
          className="w-full px-3 py-2 flex items-center justify-between gap-2 cursor-pointer"
        >
          <span
            className="inline-flex items-center gap-1 font-index text-[10.5px] uppercase tracking-wider min-w-0 truncate"
            style={{ color: "var(--accent-gold)" }}
          >
            {briefOpen ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
            <span>当前章微导读卡</span>
          </span>
          <span className="font-index text-[10.5px] shrink-0" style={{ color: "var(--text-muted)" }}>
            p.{currentPage}
          </span>
        </button>

        {briefOpen ? (
          <div className="px-3 pb-3 space-y-2 min-w-0 break-words">
                <div className="space-y-0.5 min-w-0">
                  <div className="font-editorial text-[13.5px] font-semibold leading-snug break-words">
                    {activeTocNode?.title || activeBrief.title}
                  </div>
                  {activeTocNode ? (
                    <div className="font-index text-[10px]" style={{ color: "var(--text-muted)" }}>
                      p.{activeTocNode.start_page}–{activeTocNode.end_page}
                    </div>
                  ) : null}
                </div>

                <ScholarlyMarkdown
                  variant="sidebar"
                  content={activeBrief.core_thesis}
                  onJumpPage={jumpFromBrief}
                />
                {activeBrief.argument_steps.length > 0 && (
                  <details className="text-xs">
                    <summary className="cursor-pointer text-[var(--accent-gold)]">展开论证与回读问题</summary>
                    {activeBrief.argument_steps.map((step, i) => <ScholarlyMarkdown key={i}
                      content={step} variant="sidebar" onJumpPage={jumpFromBrief} />)}
                  </details>
                )}

                {activeBrief.polemical_targets.length > 0 ? (
                  <div className="text-[11px] leading-relaxed break-words" style={{ color: "var(--text-secondary)" }}>
                    <span className="font-semibold" style={{ color: "var(--text-primary)" }}>
                      交锋对象：
                    </span>
                    {activeBrief.polemical_targets.join("、")}
                  </div>
                ) : null}

                {activeBrief.key_terms.length > 0 ? (
                  <div className="flex flex-wrap gap-1 pt-0.5">
                    {activeBrief.key_terms.map((term) => (
                      <button
                        key={term}
                        type="button"
                        onClick={() => {
                          setRightCollapsed(false);
                          setActiveRightTab("glossary");
                        }}
                        className="font-term text-[10.5px] border px-1.5 py-0.5 rounded-[2px] cursor-pointer max-w-full truncate"
                        style={{
                          borderColor: "var(--border-hairline)",
                          backgroundColor: "var(--bg-surface)",
                        }}
                      >
                        {term}
                      </button>
                    ))}
                  </div>
                ) : null}

                {briefTitleMismatch ? (
                  <button
                    type="button"
                    onClick={() => setViewMode("prelude")}
                    className="w-full text-left border px-2 py-1 rounded-[2px] text-[10.5px] leading-snug cursor-pointer"
                    style={{
                      borderColor: "var(--border-hairline)",
                      backgroundColor: "var(--bg-surface)",
                      color: "var(--accent-gold)",
                    }}
                  >
                    目录已更新，可前往导读台按新章节重新生成微导读卡 →
                  </button>
                ) : null}
          </div>
        ) : null}
      </div>}
    </aside>
  );
}
