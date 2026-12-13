// Only the preview changes. Always paint from PDF.js's unmodified raster so
// repeated theme switches neither accumulate rounding errors nor disturb text.
export type PageTone = "paper" | "dark" | "original";

function rgb(style: CSSStyleDeclaration, token: string) {
  const hex = style.getPropertyValue(token).trim();
  return [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16));
}

export function paintPage(source: HTMLCanvasElement, canvas: HTMLCanvasElement, tone: PageTone) {
  const { width, height } = source;
  const ctx = canvas.getContext("2d");
  if (!ctx || !width || !height) return;
  canvas.width = width;
  canvas.height = height;
  canvas.dataset.tone = "original";
  if (tone === "original") {
    ctx.drawImage(source, 0, 0);
    return;
  }

  const raw = source.getContext("2d")!;
  const style = getComputedStyle(canvas);
  const paper = rgb(style, "--bg-paper-page");
  const ink = tone === "dark" ? rgb(style, "--text-primary") : [0, 0, 0];
  const ramp = paper.map((channel, k) => Uint8ClampedArray.from(
    { length: 256 }, (_, i) => ink[k] + (channel - ink[k]) * i / 255
  ));

  // Work in strips to bound transient allocations on high-DPI screens.
  // Preserve chromatic pixels, with a soft transition for slight scan casts.
  try {
    for (let y = 0; y < height; y += 256) {
      const band = raw.getImageData(0, y, width, Math.min(256, height - y));
      const p = band.data;
      for (let i = 0; i < p.length; i += 4) {
        const r = p[i], g = p[i + 1], b = p[i + 2];
        if (r === g && g === b) {
          p[i] = ramp[0][r];
          p[i+1] = ramp[1][r];
          p[i+2] = ramp[2][r];
          continue;
        }
        const chroma = Math.max(r, g, b) - Math.min(r, g, b);
        if (chroma >= 32) continue;
        const t = Math.min(1, (32 - chroma) / 20);
        const gray = (r + 2 * g + b) >> 2;
        p[i] = r + (ramp[0][gray] - r) * t;
        p[i + 1] = g + (ramp[1][gray] - g) * t;
        p[i + 2] = b + (ramp[2][gray] - b) * t;
      }
      ctx.putImageData(band, 0, y);
    }
    canvas.dataset.tone = tone;
  } catch {
    ctx.drawImage(source, 0, 0);
  }
}
