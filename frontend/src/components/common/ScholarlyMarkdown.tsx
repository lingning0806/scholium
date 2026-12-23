import React, { createContext, useContext } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import type { EvidenceTier } from "../../types/bookpack";
import { EvidenceBadge, PageAnchor } from "./EvidenceBadge";
import { formatDisplayMarkdown } from "./markdownFormat";

type JumpHandler = (
  pageNum: number,
  quote?: string,
  sourceEl?: HTMLElement | null,
  editionLabel?: string
) => void;

const JumpHandlerContext = createContext<JumpHandler>(() => {});
const StreamingContext = createContext<boolean>(false);
const REMARK_PLUGINS = [remarkGfm];

const TOKEN_RE =
  /(\[\[ed:[^\]:]+:\d+\]\]|\[\[p:\d+\]\]|\[原书页码实证\]|\[原书实证(?:\s*p\.\d+)?\]|\[本地库原典实查\]|\[术语库命中\]|\[个人笔记\]|\[外部背景\/模型解释\])/g;

function parseInlineTokens(
  text: string,
  onJumpPage: JumpHandler,
  streaming = false
): React.ReactNode[] {
  // Normalize legacy anchors only in rendered text, keeping stored Markdown intact.
  const parts = text.replace(
    /\[\[p[:：]\s*(\d+)\]\]|\[p[.:：]?\s*(\d+)\](?!\()|\[页\s*(\d+)\]/gi,
    (_, a, b, c) => `[[p:${Number(a || b || c)}]]`
  ).split(TOKEN_RE);
  return parts.map((part, idx) => {
    const editionMatch = part.match(/^\[\[ed:([^\]:]+):(\d+)\]\]$/);
    if (editionMatch) {
      const before = parts[idx - 1] ?? "";
      const quoted = before.match(/(?:「([^」]{2,512})」|“([^”]{2,512})”|"([^"]{2,512})")\s*(?:[（(]\s*)?$/);
      const quote = quoted?.slice(1).find(Boolean)?.trim().replace(/\s+/g, " ") || undefined;
      const edLabel = editionMatch[1];
      return (
        <PageAnchor
          key={`ed-${idx}`}
          pageNum={Number(editionMatch[2])}
          editionLabel={edLabel}
          disabled={streaming}
          titleOverride={streaming ? "回答完成后核验版本页码即可跳转" : undefined}
          onJump={(pg, el) => {
            if (!streaming) onJumpPage(pg, quote, el, edLabel);
          }}
        />
      );
    }
    const pageMatch = part.match(/^\[\[p:(\d+)\]\]$/);
    if (pageMatch) {
      const before = parts[idx - 1] ?? "";
      const quoted = before.match(/(?:「([^」]{2,512})」|“([^”]{2,512})”|"([^"]{2,512})")\s*(?:[（(]\s*)?$/);
      const quote = quoted?.slice(1).find(Boolean)?.trim().replace(/\s+/g, " ") || undefined;
      return (
        <PageAnchor
          key={`pg-${idx}`}
          pageNum={Number(pageMatch[1])}
          onJump={(pg, el) => onJumpPage(pg, quote, el)}
        />
      );
    }
    if (part.startsWith("[原书页码实证]") || part.startsWith("[原书实证")) {
      const pMatch = part.match(/p\.(\d+)/);
      return (
        <span key={`ev-${idx}`} className="inline-flex items-center gap-0.5 mx-0.5">
          <EvidenceBadge tier={"book_text" satisfies EvidenceTier} />
          {pMatch ? (
            <PageAnchor pageNum={Number(pMatch[1])} onJump={(pg, el) => onJumpPage(pg, undefined, el)} />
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
    if (part === "[个人笔记]") {
      return (
        <span key={`ev-${idx}`} className="mx-0.5 inline-block">
          <EvidenceBadge tier="personal_note" />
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
  onJumpPage: JumpHandler,
  streaming = false
): React.ReactNode {
  return React.Children.map(children, (child) => {
    if (typeof child === "string") {
      return parseInlineTokens(child, onJumpPage, streaming);
    }
    if (React.isValidElement<{ children?: React.ReactNode }>(child)) {
      if (child.props?.children) {
        return React.cloneElement(child, {
          ...child.props,
          children: renderWithScholarlyNodes(child.props.children, onJumpPage, streaming),
        });
      }
    }
    return child;
  });
}

function ScholarlyBlock({
  Tag,
  className,
  children,
}: {
  Tag: "p" | "li" | "blockquote" | "strong" | "em" | "h1" | "h2" | "h3";
  className?: string;
  children?: React.ReactNode;
}) {
  const onJumpPage = useContext(JumpHandlerContext);
  const streaming = useContext(StreamingContext);
  return <Tag className={className}>{renderWithScholarlyNodes(children, onJumpPage, streaming)}</Tag>;
}

const SCHOLARLY_COMPONENTS: Components = {
  // A guide or reply must not contact an image host just by being opened.
  img: ({ alt }) => (
    <span className="text-xs text-[var(--text-secondary)]">
      〔未加载图片{alt ? " · " + alt : ""}〕
    </span>
  ),
  a: ({ href, children }) => (
    <a className="underline" href={href} rel="noreferrer noopener" target="_blank">
      {children}
    </a>
  ),
  p: ({ children }) => <ScholarlyBlock Tag="p">{children}</ScholarlyBlock>,
  li: ({ children }) => <ScholarlyBlock Tag="li">{children}</ScholarlyBlock>,
  blockquote: ({ children }) => (
    <ScholarlyBlock Tag="blockquote">{children}</ScholarlyBlock>
  ),
  strong: ({ children }) => <ScholarlyBlock Tag="strong">{children}</ScholarlyBlock>,
  em: ({ children }) => (
    <ScholarlyBlock Tag="em" className="font-term">
      {children}
    </ScholarlyBlock>
  ),
  h1: ({ children }) => <ScholarlyBlock Tag="h1">{children}</ScholarlyBlock>,
  h2: ({ children }) => <ScholarlyBlock Tag="h2">{children}</ScholarlyBlock>,
  h3: ({ children }) => <ScholarlyBlock Tag="h3">{children}</ScholarlyBlock>,
};

export function ScholarlyMarkdown({
  content,
  onJumpPage,
  variant = "editorial",
  streaming = false,
}: {
  content: string;
  onJumpPage: JumpHandler;
  variant?: "editorial" | "qa" | "sidebar";
  streaming?: boolean;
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
      <StreamingContext.Provider value={streaming}>
        <JumpHandlerContext.Provider value={onJumpPage}>
          <ReactMarkdown remarkPlugins={REMARK_PLUGINS} components={SCHOLARLY_COMPONENTS}>
            {displayContent}
          </ReactMarkdown>
        </JumpHandlerContext.Provider>
      </StreamingContext.Provider>
    </div>
  );
}
