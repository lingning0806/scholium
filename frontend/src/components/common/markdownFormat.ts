const INLINE_ANNOTATION_STRIP_RE =
  /\[\[ed:[^\]:]+:\d+\]\]|\[\[p[:：]?\s*\d+\]\]|\[p[.:：]?\s*\d+\]|\[页\s*\d+\]|\[(?:原书页码实证|原书实证(?:\s*p\.\d+)?|本地库原典实查|术语库命中|外部背景\/模型解释)\]/gi;

const TRAILING_ANNOTATION_RE =
  /^(?:\s*(?:（\s*pp?\.\s*[\d,\s\-–—]+\s*）|\(\s*pp?\.\s*[\d,\s\-–—]+\s*\)|\[\[ed:[^\]:]+:\d+\]\]|\[\[p[:：]?\s*\d+\]\]|\[p[.:：]?\s*\d+\]|\[页\s*\d+\]|\[(?:原书页码实证|原书实证(?:\s*p\.\d+)?|本地库原典实查|术语库命中|外部背景\/模型解释)\]))+/i;

const FENCE_RE = /^\s*(?:```|~~~)/;
const STRUCTURED_LINE_RE =
  /^\s*(?:#{1,6}\s|>|[-*+]\s|\d+[.)]\s|\||(?:[-*_]\s*){3,}$)/;

const OPEN_PAIRS: Record<string, string> = {
  "「": "」",
  "『": "』",
  "“": "”",
  "（": "）",
  "(": ")",
  "【": "】",
  "[": "]",
};

const CLOSE_CHARS = new Set(Object.values(OPEN_PAIRS));

function visibleLength(text: string): number {
  return text.replace(INLINE_ANNOTATION_STRIP_RE, "").replace(/\s+/g, "").length;
}

function isPlainProseLine(line: string): boolean {
  const trimmed = line.trim();
  return Boolean(trimmed) && !STRUCTURED_LINE_RE.test(line);
}

function preserveSingleNewlines(text: string): string {
  const lines = text.split("\n");
  const out: string[] = [];
  let inFence = false;

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (FENCE_RE.test(line)) {
      inFence = !inFence;
      out.push(line);
      continue;
    }
    if (inFence) {
      out.push(line);
      continue;
    }
    out.push(line);
    if (i + 1 < lines.length) {
      const next = lines[i + 1];
      if (isPlainProseLine(line) && isPlainProseLine(next)) {
        // Keep trailing provenance tags or open quote blocks attached when split on a single line break.
        const nextStartsTag = /^\s*(?:\[\[ed:[^\]:]+:\d+\]\]|\[\[p[:：]?\s*\d+\]\]|\[(?:p[.:：]?\s*\d+|页\s*\d+|原书页码实证|原书实证|本地库原典实查|术语库命中|外部背景\/模型解释)\])/i.test(next);
        if (!nextStartsTag) {
          out.push("");
        }
      }
    }
  }
  return out.join("\n");
}

function splitDenseParagraph(paragraph: string): string {
  const trimmed = paragraph.trim();
  if (!trimmed || visibleLength(trimmed) <= 260) {
    return trimmed;
  }

  const stack: string[] = [];
  const pieces: string[] = [];
  let segStart = 0;
  let i = 0;

  while (i < trimmed.length) {
    const ch = trimmed[i];
    if (ch in OPEN_PAIRS) {
      stack.push(OPEN_PAIRS[ch]);
      i += 1;
      continue;
    }
    if (CLOSE_CHARS.has(ch)) {
      if (stack.length > 0 && stack[stack.length - 1] === ch) {
        stack.pop();
      }
      i += 1;
      continue;
    }

    if ((ch === "。" || ch === "！" || ch === "？") && stack.length <= 1) {
      let endIdx = i + 1;
      // Only absorb closing quote/paren if it closes an active depth-1 quote around the terminal punctuation.
      let depthAfter = stack.length;
      if (depthAfter === 1) {
        while (endIdx < trimmed.length && depthAfter > 0 && CLOSE_CHARS.has(trimmed[endIdx])) {
          if (stack[depthAfter - 1] === trimmed[endIdx]) {
            depthAfter -= 1;
            endIdx += 1;
          } else {
            break;
          }
        }
      }
      if (depthAfter === 0) {
        const tailMatch = trimmed.slice(endIdx).match(TRAILING_ANNOTATION_RE);
        if (tailMatch) {
          endIdx += tailMatch[0].length;
        }
        // Skip spaces to check the next character safely.
        let nextNonSpace = endIdx;
        while (nextNonSpace < trimmed.length && /\s/.test(trimmed[nextNonSpace])) {
          nextNonSpace += 1;
        }
        const nextChar = trimmed[nextNonSpace] ?? "";
        const forbiddenNext =
          !nextChar ||
          "；，、：」』”）)]".includes(nextChar);

        if (!forbiddenNext) {
          const currentSeg = trimmed.slice(segStart, endIdx).trim();
          const remainingSeg = trimmed.slice(nextNonSpace).trim();
          if (visibleLength(currentSeg) >= 140 && visibleLength(remainingSeg) >= 80) {
            pieces.push(currentSeg);
            stack.length = 0;
            segStart = nextNonSpace;
            i = nextNonSpace;
            continue;
          }
        }
      }
    }
    i += 1;
  }

  const tail = trimmed.slice(segStart).trim();
  if (tail) {
    pieces.push(tail);
  }
  return pieces.join("\n\n");
}

/**
 * Pure render-time Markdown formatter:
 * 1) Preserves single newlines emitted by LLMs as readable paragraph breaks.
 * 2) Splits legacy dense Chinese wall-of-text paragraphs (>260 visible chars) at safe sentence boundaries
 *    without detaching 「quote」[[p:N]] or trailing [证据标签] tokens.
 */
export function formatDisplayMarkdown(raw: string): string {
  if (!raw) return "";
  const normalized = raw.replace(/\r\n?/g, "\n");
  const withNewlines = preserveSingleNewlines(normalized);

  const blocks = withNewlines.split(/\n{2,}/);
  let inFence = false;
  const formatted = blocks.map((block) => {
    const trimmed = block.trim();
    if (!trimmed) return "";

    const fenceToggles = (trimmed.match(/^\s*(?:```|~~~)/gm) || []).length;
    if (inFence) {
      if (fenceToggles % 2 === 1) inFence = false;
      return block;
    }
    if (FENCE_RE.test(trimmed)) {
      if (fenceToggles % 2 === 1) inFence = true;
      return block;
    }

    if (trimmed.includes("\n") || !isPlainProseLine(trimmed)) {
      return block;
    }
    return splitDenseParagraph(trimmed);
  });

  return formatted.filter(Boolean).join("\n\n");
}
