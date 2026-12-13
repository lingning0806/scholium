import { Fragment, memo, useLayoutEffect, useRef } from "react";
import type { OcrWord, PageOcr } from "../../types/bookpack";

function tokens(line: PageOcr["lines"][number]): OcrWord[] {
  const words = line.words;
  // Overlapping or right-to-left boxes are safer as one selectable line.
  if (!words?.length || words.some((word, i) => i && word.bbox[0] < words[i-1].bbox[2])) return [line];
  return words;
}

// Keep one rectangle per selected row. Browser ranges also report the
// parent boxes of fully selected tokens, which would darken long selections.
export function selectedOcrRows(page: HTMLElement, range: Range): DOMRect[] {
  const rows: DOMRect[] = [];
  for (const line of page.querySelectorAll<HTMLElement>("[data-ocr-line]")) {
    if (!range.intersectsNode(line)) continue;
    const rects: DOMRect[] = [];
    for (const token of line.querySelectorAll("[data-ocr-token]")) {
      const text = token.firstChild;
      if (!text || !range.intersectsNode(text)) continue;
      const part = document.createRange();
      part.selectNodeContents(text);
      if (range.startContainer === text) part.setStart(text, range.startOffset);
      if (range.endContainer === text) part.setEnd(text, range.endOffset);
      if (!part.collapsed) rects.push(part.getBoundingClientRect());
    }
    if (!rects.length) continue;
    const left = Math.min(...rects.map(r => r.left));
    const right = Math.max(...rects.map(r => r.right));
    const box = line.getBoundingClientRect();
    rows.push(new DOMRect(left, box.top, right-left, box.height));
  }
  return rows;
}

// Raster boxes already include rotation. Measure the actual fallback font
// rather than assuming macOS and Windows have equal metrics.
export const OcrLayer = memo(function OcrLayer({ record, width, height, onLayer }: {
  record: PageOcr | null | undefined;
  width: number;
  height: number;
  onLayer?: (layer: HTMLDivElement | null) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const layer = ref.current;
    if (!layer || record === undefined) return;
    const spans = Array.from(layer.querySelectorAll<HTMLElement>("[data-ocr-token]"));
    const widths = spans.map(span => span.offsetWidth || 1);
    spans.forEach((span, i) => {
      span.style.transform = "scaleX(" + (Number(span.dataset.ocrToken) * width / widths[i]) + ")";
      span.style.marginRight = (Number(span.dataset.advance) * width - widths[i]) + "px";
    });
    onLayer?.(layer);
    return () => onLayer?.(null);
  }, [record, width, height, onLayer]);
  return (
    <div ref={ref} className="absolute inset-0 overflow-hidden select-text" data-ocr-revision={record?.revision}
      style={{ forcedColorAdjust: "none" }}>
      {record?.lines.map((line, i) => {
        const [x, y, , bottom] = line.bbox;
        const words = tokens(line);
        let offset = 0;
        return <Fragment key={i}>
          {i > 0 && <br/>}
          <span data-ocr-line={i} className="absolute cursor-text whitespace-pre text-transparent"
            style={{ left: x*100 + "%", top: y*100 + "%", fontFamily: "Arial, sans-serif",
              fontSize: 0, lineHeight: 1 }}>
            {words.map(({text, bbox: [left, , right]}, j) => {
              const space = line.text[offset] === " " ? " " : "";
              offset += space.length + text.length;
              return <Fragment key={j}>{space}<span className="inline-block origin-top-left"
                data-ocr-token={right-left} data-advance={(words[j+1]?.bbox[0] ?? right)-left}
                style={{fontSize: (bottom-y)*height}}>{text}</span></Fragment>;
            })}
          </span>
        </Fragment>;
      })}
    </div>
  );
});
