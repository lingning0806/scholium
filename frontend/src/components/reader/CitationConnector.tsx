import { useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { useReaderStore } from "../../store/readerStore";

interface ConnectorGeometry {
  nonce: number;
  width: number;
  height: number;
  path: string;
  startX: number;
  startY: number;
  endX: number;
  endY: number;
  direction: "left-to-right" | "right-to-left";
}

function clamp(val: number, min: number, max: number): number {
  if (min > max) return (min + max) / 2;
  return Math.max(min, Math.min(max, val));
}

function findScrollContainer(el: HTMLElement, stopAt: HTMLElement): HTMLElement | null {
  let cur: HTMLElement | null = el.parentElement;
  while (cur && cur !== stopAt) {
    const style = getComputedStyle(cur);
    if (/(auto|scroll)/.test(style.overflowY)) {
      return cur;
    }
    cur = cur.parentElement;
  }
  return null;
}

function buildRoundedOrthoPath(points: Array<[number, number]>, maxRadius = 6): string {
  if (points.length < 2) return "";
  let d = `M ${points[0][0].toFixed(1)} ${points[0][1].toFixed(1)}`;
  for (let i = 1; i < points.length - 1; i++) {
    const [x0, y0] = points[i - 1];
    const [x1, y1] = points[i];
    const [x2, y2] = points[i + 1];
    const dx1 = x1 - x0;
    const dy1 = y1 - y0;
    const dx2 = x2 - x1;
    const dy2 = y2 - y1;
    const len1 = Math.hypot(dx1, dy1);
    const len2 = Math.hypot(dx2, dy2);
    if (len1 < 0.5 || len2 < 0.5) continue;
    const r = Math.min(maxRadius, len1 * 0.45, len2 * 0.45);
    if (r < 1) {
      d += ` L ${x1.toFixed(1)} ${y1.toFixed(1)}`;
      continue;
    }
    const bx = x1 - (dx1 / len1) * r;
    const by = y1 - (dy1 / len1) * r;
    const ax = x1 + (dx2 / len2) * r;
    const ay = y1 + (dy2 / len2) * r;
    d += ` L ${bx.toFixed(1)} ${by.toFixed(1)} Q ${x1.toFixed(1)} ${y1.toFixed(1)} ${ax.toFixed(1)} ${ay.toFixed(1)}`;
  }
  const [lx, ly] = points[points.length - 1];
  d += ` L ${lx.toFixed(1)} ${ly.toFixed(1)}`;
  return d;
}

export function CitationConnector({
  containerRef,
  renderMode,
  stacked,
}: {
  containerRef: React.RefObject<HTMLDivElement | null>;
  renderMode: "pdf" | "reflow";
  stacked: boolean;
}) {
  const pendingJump = useReaderStore((s) => s.pendingJump);
  const activeBookId = useReaderStore((s) => s.activeBookId);
  const viewMode = useReaderStore((s) => s.viewMode);
  const leftCollapsed = useReaderStore((s) => s.leftCollapsed);
  const rightCollapsed = useReaderStore((s) => s.rightCollapsed);
  const leftWidth = useReaderStore((s) => s.leftWidth);
  const rightWidth = useReaderStore((s) => s.rightWidth);

  const [dismissedNonce, setDismissedNonce] = useState<number>(0);
  const [settled, setSettled] = useState(false);
  const [geom, setGeom] = useState<ConnectorGeometry | null>(null);
  const linkedElRef = useRef<HTMLElement | null>(null);
  const pathRef = useRef<SVGPathElement | null>(null);
  const lastAnimatedNonce = useRef<number>(0);
  const markerId = useId();
  const jumpTimestampRef = useRef<number>(0);

  const clearLinkedAttr = useCallback(() => {
    if (linkedElRef.current) {
      linkedElRef.current.removeAttribute("data-citation-linked");
      linkedElRef.current = null;
    }
  }, []);

  const activeJump =
    pendingJump &&
    pendingJump.sourceEl &&
    pendingJump.nonce !== dismissedNonce &&
    viewMode === "reader" &&
    !stacked
      ? pendingJump
      : null;

  // Reset dismissal when jumping to a new source anchor; fade intensity after 2.4s.
  useEffect(() => {
    if (!pendingJump?.sourceEl) {
      setSettled(false);
      return;
    }
    jumpTimestampRef.current = Date.now();
    setSettled(false);
    const timer = window.setTimeout(() => setSettled(true), 2400);
    return () => window.clearTimeout(timer);
  }, [pendingJump?.nonce]);

  // Clear connector on book change or leaving reader view.
  useEffect(() => {
    setGeom(null);
    clearLinkedAttr();
  }, [activeBookId, viewMode, renderMode, clearLinkedAttr]);

  // Close when clicking the citation strip close button, pressing Escape, or clicking inside main.
  useEffect(() => {
    if (!activeJump) return;
    const currentNonce = activeJump.nonce;

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setDismissedNonce(currentNonce);
      }
    };

    const onDocClick = (e: MouseEvent) => {
      const target = e.target as Element | null;
      if (!target) return;
      if (target.closest('button[aria-label="关闭引文定位"]')) {
        setDismissedNonce(currentNonce);
        return;
      }
      if (Date.now() - jumpTimestampRef.current < 260) return;
      const root = containerRef.current;
      const mainEl = root?.querySelector("main");
      if (mainEl && mainEl.contains(target) && !target.closest("[data-selection-tools]")) {
        setDismissedNonce(currentNonce);
      }
    };

    window.addEventListener("keydown", onKeyDown);
    document.addEventListener("click", onDocClick, true);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("click", onDocClick, true);
    };
  }, [activeJump, containerRef]);

  const measure = useCallback(() => {
    const root = containerRef.current;
    const srcEl = activeJump?.sourceEl;
    if (!root || !srcEl || !root.contains(srcEl)) {
      clearLinkedAttr();
      setGeom(null);
      return;
    }

    const srcRect = srcEl.getBoundingClientRect();
    if (srcRect.width <= 0 || srcRect.height <= 0) {
      clearLinkedAttr();
      setGeom(null);
      return;
    }

    const rootRect = root.getBoundingClientRect();
    const mainEl = root.querySelector("main");
    if (!mainEl) {
      clearLinkedAttr();
      setGeom(null);
      return;
    }
    const mainRect = mainEl.getBoundingClientRect();

    // Ensure source pill sits inside its scrollable sidebar viewport.
    const srcScroll = findScrollContainer(srcEl, root);
    const srcViewport = srcScroll ? srcScroll.getBoundingClientRect() : rootRect;
    const srcCenterX = srcRect.left + srcRect.width / 2;
    const srcCenterY = srcRect.top + srcRect.height / 2;
    if (srcCenterY < srcViewport.top + 4 || srcCenterY > srcViewport.bottom - 4 ||
        srcCenterX < srcViewport.left || srcCenterX > srcViewport.right) {
      clearLinkedAttr();
      setGeom(null);
      return;
    }

    // Locate target element inside <main>.
    const pg = activeJump.pageNum;
    let dstEl: HTMLElement | null = null;
    if (renderMode === "reflow") {
      dstEl = mainEl.querySelector<HTMLElement>(
        `[data-reflow-page="${pg}"] [data-reflow-citation="true"]`
      );
      if (!dstEl) {
        dstEl =
          mainEl.querySelector<HTMLElement>(
            `[data-reflow-page="${pg}"] [data-reflow-page-header="true"]`
          ) ?? mainEl.querySelector<HTMLElement>(`[data-reflow-page="${pg}"]`);
      }
    } else {
      dstEl = mainEl.querySelector<HTMLElement>(
        `[data-page-num="${pg}"] [data-citation-fragment="0"]`
      );
      if (!dstEl) {
        dstEl =
          mainEl.querySelector<HTMLElement>(`[data-page-num="${pg}"] .scholium-jump-pulse`) ??
          mainEl.querySelector<HTMLElement>(`[data-page-num="${pg}"]`);
      }
    }

    if (!dstEl) {
      clearLinkedAttr();
      setGeom(null);
      return;
    }

    // A wrapped mark's bounding box includes whitespace and sometimes lies
    // under the citation strip. Anchor to a visible text fragment instead.
    const viewport = findScrollContainer(dstEl, mainEl)?.getBoundingClientRect() ?? mainRect;
    const dstRect = Array.from(dstEl.getClientRects()).find(rect =>
      rect.width > 0 && rect.height > 0 &&
      rect.right > viewport.left && rect.left < viewport.right &&
      rect.top + rect.height / 2 >= viewport.top && rect.bottom <= viewport.bottom + 2
    );
    if (!dstRect) {
      clearLinkedAttr();
      setGeom(null);
      return;
    }

    if (linkedElRef.current !== srcEl) {
      clearLinkedAttr();
      srcEl.setAttribute("data-citation-linked", "true");
      linkedElRef.current = srcEl;
    }

    const isFromLeft = srcRect.left + srcRect.width / 2 < mainRect.left + mainRect.width / 2;
    const direction: ConnectorGeometry["direction"] = isFromLeft
      ? "left-to-right"
      : "right-to-left";

    const sx = clamp(
      srcRect.left + srcRect.width / 2 - rootRect.left,
      8,
      rootRect.width - 8
    );
    const sy = clamp(srcRect.bottom + 1 - rootRect.top, 6, rootRect.height - 6);
    const y1 = clamp(sy + 5, 8, srcViewport.bottom - 3 - rootRect.top);

    const sheetEl =
      mainEl.querySelector<HTMLElement>(".reflow-sheet") ??
      mainEl.querySelector<HTMLElement>(`[data-page-num="${pg}"]`);
    const sheetRect = sheetEl?.getBoundingClientRect();

    let seamX: number;
    if (isFromLeft) {
      const gutterRight = sheetRect
        ? Math.max(mainRect.left + 8, Math.min(mainRect.left + 26, sheetRect.left))
        : mainRect.left + 12;
      seamX = (mainRect.left + gutterRight) / 2 - rootRect.left;
    } else {
      const gutterLeft = sheetRect
        ? Math.min(mainRect.right - 8, Math.max(mainRect.right - 26, sheetRect.right))
        : mainRect.right - 12;
      seamX = (gutterLeft + mainRect.right) / 2 - rootRect.left;
    }
    seamX = clamp(seamX, 12, rootRect.width - 12);

    const tx = isFromLeft
      ? clamp(
          dstRect.left + Math.min(dstRect.width * 0.45, 42) - rootRect.left,
          mainRect.left + 14 - rootRect.left,
          dstRect.right - 4 - rootRect.left
        )
      : clamp(
          dstRect.right - Math.min(dstRect.width * 0.45, 42) - rootRect.left,
          dstRect.left + 4 - rootRect.left,
          mainRect.right - 14 - rootRect.left
        );
    const ty = clamp(dstRect.bottom + 2 - rootRect.top, 8, mainRect.bottom - 4 - rootRect.top);
    const y2 = clamp(
      dstRect.bottom + 8 - rootRect.top,
      mainRect.top + 8 - rootRect.top,
      mainRect.bottom - 6 - rootRect.top
    );

    const points: Array<[number, number]> =
      Math.abs(y1 - y2) <= 2
        ? [
            [sx, sy],
            [sx, y1],
            [tx, y1],
            [tx, ty],
          ]
        : [
            [sx, sy],
            [sx, y1],
            [seamX, y1],
            [seamX, y2],
            [tx, y2],
            [tx, ty],
          ];

    const path = buildRoundedOrthoPath(points, 5.5);
    setGeom({
      nonce: activeJump.nonce,
      width: rootRect.width,
      height: rootRect.height,
      path,
      startX: sx,
      startY: sy,
      endX: tx,
      endY: ty,
      direction,
    });
  }, [activeJump, clearLinkedAttr, containerRef, renderMode]);

  useLayoutEffect(() => {
    let raf = 0;
    const schedule = () => {
      if (raf) cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        raf = 0;
        measure();
      });
    };

    const root = containerRef.current;
    if (!root || !activeJump) {
      clearLinkedAttr();
      setGeom(null);
      return;
    }
    schedule();
    // Double-check shortly after jump in case ReflowPane/PdfPane finishes scroll positioning.
    const t1 = window.setTimeout(schedule, 60);
    const t2 = window.setTimeout(schedule, 180);

    const observer = new MutationObserver(records => {
      // Ignore the connector's own SVG updates.
      if (records.some(r => !(r.target instanceof SVGElement))) schedule();
    });
    observer.observe(root, { childList: true, subtree: true });
    const resizeObserver = new ResizeObserver(schedule);
    resizeObserver.observe(root);
    const main = root.querySelector("main");
    if (main) resizeObserver.observe(main);
    const sheet = main?.querySelector(".reflow-sheet");
    if (sheet) resizeObserver.observe(sheet);
    if (activeJump.sourceEl) resizeObserver.observe(activeJump.sourceEl);

    root.addEventListener("scroll", schedule, { capture: true, passive: true });
    window.addEventListener("resize", schedule, { passive: true });
    return () => {
      if (raf) cancelAnimationFrame(raf);
      window.clearTimeout(t1);
      window.clearTimeout(t2);
      observer.disconnect();
      resizeObserver.disconnect();
      root.removeEventListener("scroll", schedule, true);
      window.removeEventListener("resize", schedule);
      clearLinkedAttr();
    };
  }, [
    activeJump,
    containerRef,
    measure,
    clearLinkedAttr,
    leftCollapsed,
    rightCollapsed,
    leftWidth,
    rightWidth,
  ]);

  useLayoutEffect(() => {
    const pathEl = pathRef.current;
    if (!pathEl || !activeJump || geom?.nonce !== activeJump.nonce) return;
    if (lastAnimatedNonce.current === activeJump.nonce) return;
    lastAnimatedNonce.current = activeJump.nonce;
    if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    const len = pathEl.getTotalLength?.();
    if (!len || !Number.isFinite(len)) return;
    pathEl.animate(
      [
        { strokeDasharray: `${len} ${len}`, strokeDashoffset: len },
        { strokeDasharray: `${len} ${len}`, strokeDashoffset: 0 },
      ],
      { duration: 280, easing: "cubic-bezier(0.22, 1, 0.36, 1)" }
    );
  }, [activeJump, geom]);

  if (!activeJump || geom?.nonce !== activeJump.nonce) return null;

  return (
    <svg
      data-citation-connector="true"
      data-direction={geom.direction}
      aria-hidden="true"
      width={geom.width}
      height={geom.height}
      viewBox={`0 0 ${geom.width} ${geom.height}`}
      className="pointer-events-none absolute inset-0 z-30 overflow-hidden"
      style={{
        color: "var(--accent-vermilion)",
        opacity: settled ? 0.42 : 0.82,
        transition: "opacity 450ms ease",
      }}
    >
      <defs>
        <marker
          id={markerId}
          viewBox="0 0 8 8"
          refX="6.2"
          refY="4"
          markerWidth="5.5"
          markerHeight="5.5"
          orient="auto-start-reverse"
        >
          <path d="M 1.2 1.6 L 6.8 4 L 1.2 6.4 z" fill="currentColor" />
        </marker>
      </defs>
      <circle cx={geom.startX} cy={geom.startY} r={2.3} fill="currentColor" opacity={0.9} />
      <path
        ref={pathRef}
        d={geom.path}
        fill="none"
        stroke="currentColor"
        strokeWidth={1.5}
        strokeLinecap="round"
        strokeLinejoin="round"
        markerEnd={`url(#${markerId})`}
      />
    </svg>
  );
}
