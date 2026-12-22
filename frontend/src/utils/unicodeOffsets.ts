/**
 * Convert Python Unicode code-point offsets into JavaScript UTF-16 code-unit indices.
 * Returns null when the string contains only BMP characters (zero-allocation fast path).
 */
export function buildCodePointToUtf16Table(text: string): number[] | null {
  let hasNonBmp = false;
  for (let i = 0; i < text.length; i++) {
    const code = text.charCodeAt(i);
    if (code >= 0xd800 && code <= 0xdbff && i + 1 < text.length) {
      const next = text.charCodeAt(i + 1);
      if (next >= 0xdc00 && next <= 0xdfff) {
        hasNonBmp = true;
        break;
      }
    }
  }
  if (!hasNonBmp) return null;

  const table: number[] = [];
  let utf16 = 0;
  while (utf16 < text.length) {
    table.push(utf16);
    const cp = text.codePointAt(utf16)!;
    utf16 += cp > 0xffff ? 2 : 1;
  }
  table.push(text.length);
  return table;
}

export function mapCodePointIndex(
  textLength: number,
  cpIndex: number,
  table: number[] | null
): number {
  if (!table) {
    return Math.max(0, Math.min(textLength, cpIndex));
  }
  const maxCp = table.length - 1;
  const clamped = Math.max(0, Math.min(maxCp, cpIndex));
  return table[clamped];
}

export function mapCodePointRange(
  textLength: number,
  cpStart: number,
  cpEnd: number,
  table: number[] | null
): [number, number] {
  const s = mapCodePointIndex(textLength, cpStart, table);
  const e = mapCodePointIndex(textLength, cpEnd, table);
  return [s, Math.max(s, e)];
}
