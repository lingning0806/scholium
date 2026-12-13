import React from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { EvidenceTier } from "../../types/bookpack";
import { EvidenceBadge, PageAnchor } from "./EvidenceBadge";
import { formatDisplayMarkdown } from "./markdownFormat";

const TOKEN_RE =
  /(\[\[p:\d+\]\]|\[原书页码实证\]|\[原书实证(?:\s*p\.\d+)?\]|\[本地库原典实查\]|\[术语库命中\]|\[外部背景\/模型解释\])/g;

function parseInlineTokens(
  text: string,
  onJumpPage: (pageNum: number, quote?: string) => void
): React.ReactNode[] {
  // Normalize legacy anchors only in rendered text, keeping stored Markdown intact.
  const parts = text.replace(
    /\[\[p[:：]\s*(\d+)\]\]|\[p[.:：]?\s*(\d+)\](?!\()|\[页\s*(\d+)\]/gi,
    (_, a, b, c) => `[[p:${Number(a || b || c)}]]`
  ).split(TOKEN_RE);
  return parts.map((part, idx) => {
    const pageMatch = part.match(/^\[\[p:(\d+)\]\]$/);
    if (pageMatch) {
      const before = parts[idx - 1] ?? "";
      const quoted = before.match(/(?:「([^」]{2,512})」|“([^”]{2,512})”|"([^"]{2,512})")\s*(?:[（(]\s*)?$/);
      const quote = quoted?.slice(1).find(Boolean)?.trim().replace(/\s+/g, " ") || undefined;
      return (
        <PageAnchor
          key={`pg-${idx}`}
          pageNum={Number(pageMatch[1])}
          onJump={pg => onJumpPage(pg, quote)}
        />
      );
    }
    if (part.startsWith("[原书页码实证]") || part.startsWith("[原书实证")) {
      const pMatch = part.match(/p\.(\d+)/);
      return (
        <span key={`ev-${idx}`} className="inline-flex items-center gap-0.5 mx-0.5">
          <EvidenceBadge tier={"book_text" satisfies EvidenceTier} />
          {pMatch ? (
            <PageAnchor pageNum={Number(pMatch[1])} onJump={onJumpPage} />
          ) : null}
        </span>
      );
    }
    if (part === "[本地库原典实查]") {
      return (
        <span key={`ev-${idx}`} className="mx-0.5 inline-block">
          <EvidenceBadge tier="local_library" />
        </span>
      );
    }
    if (part === "[术语库命中]") {
      return (
        <span key={`ev-${idx}`} className="mx-0.5 inline-block">
          <EvidenceBadge tier="term_bank" />
        </span>
      );
    }
    if (part === "[外部背景/模型解释]") {
      return (
        <span key={`ev-${idx}`} className="mx-0.5 inline-block">
          <EvidenceBadge tier="model_inference" />
        </span>
      );
    }
    return <React.Fragment key={`tx-${idx}`}>{part}</React.Fragment>;
  });
}

function renderWithScholarlyNodes(
  children: React.ReactNode,
  onJumpPage: (pageNum: number, quote?: string) => void
): React.ReactNode {
  return React.Children.map(children, (child) => {
    if (typeof child === "string") {
      return parseInlineTokens(child, onJumpPage);
    }
    if (React.isValidElement<{ children?: React.ReactNode }>(child)) {
      if (child.props?.children) {
        return React.cloneElement(child, {
          ...child.props,
          children: renderWithScholarlyNodes(child.props.children, onJumpPage),
        });
      }
    }
    return child;
  });
}

export function ScholarlyMarkdown({
  content,
  onJumpPage,
  variant = "editorial",
}: {
  content: string;
  onJumpPage: (pageNum: number, quote?: string) => void;
  variant?: "editorial" | "qa" | "sidebar";
}) {
  const cls =
    variant === "editorial"
      ? "editorial-prose"
      : variant === "sidebar"
        ? "sidebar-prose"
        : "qa-prose";
  const displayContent = formatDisplayMarkdown(content);
  return (
    <div className={cls}>
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          // A guide or reply must not contact an image host just by being opened.
          img: ({ alt }) => <span className="text-xs text-[var(--text-secondary)]">〔未加载图片{alt ? " · "+alt : ""}〕</span>,
          a: ({ href, children }) => <a className="underline" href={href} rel="noreferrer noopener" target="_blank">{children}</a>,
          p: ({ children }) => <p>{renderWithScholarlyNodes(children, onJumpPage)}</p>,
          li: ({ children }) => <li>{renderWithScholarlyNodes(children, onJumpPage)}</li>,
          blockquote: ({ children }) => (
            <blockquote>{renderWithScholarlyNodes(children, onJumpPage)}</blockquote>
          ),
          strong: ({ children }) => (
            <strong>{renderWithScholarlyNodes(children, onJumpPage)}</strong>
          ),
          em: ({ children }) => (
            <em className="font-term">{renderWithScholarlyNodes(children, onJumpPage)}</em>
          ),
          h1: ({ children }) => <h1>{renderWithScholarlyNodes(children, onJumpPage)}</h1>,
          h2: ({ children }) => <h2>{renderWithScholarlyNodes(children, onJumpPage)}</h2>,
          h3: ({ children }) => <h3>{renderWithScholarlyNodes(children, onJumpPage)}</h3>,
        }}
      >
        {displayContent}
      </ReactMarkdown>
    </div>
  );
}
