// Fold typographic ligatures, line-end hyphenation and spaces around Han text. A normalized
// character can represent part of a glyph, so retain both UTF-16 endpoints.
function foldText(raw: string) {
  const starts: number[] = [];
  const ends: number[] = [];
  let text = "";
  const tokens = /(?<=\p{L})[-‐\u00ad][ \t]*\n\s*(?=\p{L})|\u00ad|(?<=\p{Script=Han})\s+|\s+(?=\p{Script=Han})|(.)/gsu;
  for (const token of raw.matchAll(tokens)) {
    // Only the final alternative captures a character to retain.
    const value = token[1];
    if (!value) continue;
    const expanded = /[ﬀ-ﬆ]/.test(value) ? value.normalize("NFKC") : value;
    text += expanded;
    for (let i = 0; i < expanded.length; i++) {
      starts.push(token.index!);
      ends.push(token.index! + value.length);
    }
  }
  return { text, starts, ends };
}

// PDF.js may split one citation across fonts or lines. Keep offsets in UTF-16,
// like RegExp and Range, and measure each fragment in its own transformed span.
export function citationRects(layer: HTMLElement, phrase: string, substring = false): number[][][] {
  const parts: { node: Text; start: number; end: number }[] = [];
  let text = "";
  const walker = document.createTreeWalker(layer, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (node instanceof HTMLBRElement) text += "\n";
    if (!(node instanceof Text) || !node.length) continue;
    const start = text.length;
    text += node.data;
    parts.push({ node, start, end: text.length });
  }

  const folded = foldText(text);
  const literal = foldText(phrase).text.trim().split(/\s+/)
    .map(word => word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("\\s+");
  if (!literal) return [];
  // Reject partial identifiers (e.g. GW 9 inside GW 90).
  const left = substring || /^\p{Script=Han}/u.test(literal) ? "" : "(?<![A-Za-z0-9_])";
  const right = substring || /\p{Script=Han}$/u.test(literal) ? "" : "(?![A-Za-z0-9_])";
  const pattern = new RegExp(left + literal + right, "gi");
  const page = layer.getBoundingClientRect();
  if (!page.width || !page.height) return [];
  const rotation = Number(layer.dataset.mainRotation || 0);
  const vertical = rotation % 180 !== 0;
  const hits: number[][][] = [];
  let first = 0;
  matches: for (const match of folded.text.matchAll(pattern)) {
    const start = folded.starts[match.index!];
    const end = folded.ends[match.index! + match[0].length - 1];
    while (first < parts.length && parts[first].end <= start) first++;
    const rects: number[][] = [];
    let previous: DOMRect | undefined;
    for (let i = first; i < parts.length && parts[i].start < end; i++) {
      const part = parts[i];
      const range = document.createRange();
      range.setStart(part.node, Math.max(0, start - part.start));
      range.setEnd(part.node, Math.min(end, part.end) - part.start);
      if (!range.toString().trim()) continue;
      const span = part.node.parentElement!;
      const bounds = span.getBoundingClientRect();
      const row = span.closest("[data-ocr-line]")?.getBoundingClientRect() ?? bounds;
      // PDF.js can put adjacent columns in consecutive spans, separated
      // only by a space or BR. Reject gaps wider than two line heights.
      if (previous) {
        const gap = vertical
          ? Math.max(previous.top - row.bottom, row.top - previous.bottom)
          : Math.max(previous.left - row.right, row.left - previous.right);
        const lineHeight = vertical
          ? Math.max(previous.width, row.width)
          : Math.max(previous.height, row.height);
        if (gap > 2 * lineHeight) continue matches;
      }
      previous = row;
      const length = vertical ? bounds.height : bounds.width;
      if (!length) continue;
      const scale = Number(span.dataset.pdfWidth) / length || 1;
      const origin = [bounds.left, bounds.top, bounds.right, bounds.bottom][rotation / 90];
      const correct = (pos: number) => origin + (pos - origin) * scale;
      const x = (pos: number) => ((vertical ? pos : correct(pos)) - page.left) / page.width;
      const y = (pos: number) => ((vertical ? correct(pos) : pos) - page.top) / page.height;
      for (const r of range.getClientRects()) {
        if (!r.width || !r.height) continue;
        rects.push([
          x(r.left), y(r.top),
          x(r.right), y(r.bottom),
        ]);
      }
    }
    if (rects.length) hits.push(rects);
  }
  return hits;
}
