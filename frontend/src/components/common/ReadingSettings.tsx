import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { Minus, Plus, X } from "lucide-react";

const key = "scholium.typography.v1";
const fonts = {
  sans: ["黑体", 'var(--font-sans)'],
  serif: ["宋体", 'var(--font-serif)'],
  kai: ["楷体", '"Kaiti SC", STKaiti, KaiTi, "DFKai-SB", var(--font-serif)'],
};
const widths = {
  narrow: ["窄", "520px"],
  standard: ["标准", "840px"],
  wide: ["宽", "1040px"],
  full: ["铺满", "100%"],
} as const;
type WidthMode = keyof typeof widths;
const marginOptions = { show: "常显", hover: "悬停", hide: "隐藏" } as const;
type MarginMode = keyof typeof marginOptions;
const scholiaOptions = { expanded: "默认展开", collapsed: "安静折叠" } as const;
type ScholiaDisplayMode = keyof typeof scholiaOptions;
type TextStyle = {
  size: number;
  font: keyof typeof fonts;
  leading: number;
  gap: number;
  width?: WidthMode;
  marginMarkers?: MarginMode;
  termHints?: boolean;
  fullPageBreaks?: boolean;
  scholiaDisplay?: ScholiaDisplayMode;
};
const defaults: Record<"reflow" | "guide" | "qa", TextStyle> = {
  reflow: { size: 18, font: "serif", leading: 1.9, gap: 14, width: "standard", marginMarkers: "show", termHints: false, fullPageBreaks: false, scholiaDisplay: "expanded" },
  guide: { size: 16, font: "sans", leading: 1.85, gap: 12 },
  qa: { size: 14, font: "sans", leading: 1.72, gap: 7 },
};
type Section = keyof typeof defaults;
type Zoom = { scale: number; fit: boolean; change: (step: number) => void };

export function readPreference(name: string) {
  try { return localStorage.getItem(name); } catch { return null; }
}

export function savePreference(name: string, value: string) {
  try {
    localStorage.setItem(name, value);
    return true;
  } catch { return false; }
}

const limits = { size: [12, 30], leading: [1.2, 2.6], gap: [0, 32] };
function readStyles() {
  const result = {
    reflow: { ...defaults.reflow },
    guide: { ...defaults.guide },
    qa: { ...defaults.qa },
  };
  try {
    const saved = JSON.parse(readPreference(key) ?? "null");
    for (const section of ["reflow", "guide", "qa"] as const) {
      const value = saved?.[section];
      if (!value) continue;
      if (typeof value.font === "string" && Object.hasOwn(fonts, value.font)) result[section].font = value.font;
      if (section === "reflow") {
        if (typeof value.width === "string" && Object.hasOwn(widths, value.width)) {
          result.reflow.width = value.width as WidthMode;
        }
        if (typeof value.marginMarkers === "string" && Object.hasOwn(marginOptions, value.marginMarkers)) {
          result.reflow.marginMarkers = value.marginMarkers;
        }
        if (typeof value.termHints === "boolean") {
          result.reflow.termHints = value.termHints;
        }
        if (typeof value.fullPageBreaks === "boolean") {
          result.reflow.fullPageBreaks = value.fullPageBreaks;
        }
        if (typeof value.scholiaDisplay === "string" && Object.hasOwn(scholiaOptions, value.scholiaDisplay)) {
          result.reflow.scholiaDisplay = value.scholiaDisplay as ScholiaDisplayMode;
        }
      }
      for (const field of ["size", "leading", "gap"] as const) {
        const n = value[field];
        const [min, max] = limits[field];
        if (Number.isFinite(n) && n >= min && n <= max) result[section][field] = n;
      }
    }
  } catch { /* Malformed preferences should never prevent reading. */ }
  return result;
}

// Keep adjustments across view changes even when browser storage is disabled.
let styles = readStyles();
const termHintListeners = new Set<(enabled: boolean) => void>();
const fullPageBreakListeners = new Set<(enabled: boolean) => void>();
const scholiaDisplayListeners = new Set<(mode: ScholiaDisplayMode) => void>();

export function useReflowScholiaDisplay(): ScholiaDisplayMode {
  const [mode, setMode] = useState<ScholiaDisplayMode>(
    () => styles.reflow.scholiaDisplay ?? "expanded"
  );
  useEffect(() => {
    setMode(styles.reflow.scholiaDisplay ?? "expanded");
    scholiaDisplayListeners.add(setMode);
    return () => {
      scholiaDisplayListeners.delete(setMode);
    };
  }, []);
  return mode;
}

export function useReflowTermHints(): boolean {
  const [enabled, setEnabled] = useState<boolean>(() => Boolean(styles.reflow.termHints));
  useEffect(() => {
    setEnabled(Boolean(styles.reflow.termHints));
    termHintListeners.add(setEnabled);
    return () => {
      termHintListeners.delete(setEnabled);
    };
  }, []);
  return enabled;
}

export function useReflowFullPageBreaks(): boolean {
  const [enabled, setEnabled] = useState<boolean>(() => Boolean(styles.reflow.fullPageBreaks));
  useEffect(() => {
    setEnabled(Boolean(styles.reflow.fullPageBreaks));
    fullPageBreakListeners.add(setEnabled);
    return () => {
      fullPageBreakListeners.delete(setEnabled);
    };
  }, []);
  return enabled;
}

function Stepper({ label, value, field, step, format, update }: {
  label: string; value: number; field: keyof typeof limits; step: number;
  format: string; update: (next: number) => void;
}) {
  const [min, max] = limits[field];
  const change = (by: number) => update(Math.max(min, Math.min(max, Math.round((value + by) * 100) / 100)));
  return <div className="type-row">
    <label htmlFor={"type-" + field}>{label}</label>
    <button type="button" aria-label={"减小" + label} disabled={value <= min} onClick={() => change(-step)}><Minus size={13}/></button>
    <input id={"type-" + field} type="range" min={min} max={max} step={field === "leading" ? .01 : 1}
      aria-valuetext={format} value={value} onChange={e => update(e.target.valueAsNumber)} />
    <button type="button" aria-label={"增大" + label} disabled={value >= max} onClick={() => change(step)}><Plus size={13}/></button>
    <span className="tabular-nums text-right">{format}</span>
  </div>;
}

export function ReadingSettings({
  pdf,
  rightInset = 0,
  defaultSection,
}: {
  pdf?: Zoom;
  rightInset?: number;
  defaultSection?: Section;
}) {
  const [section, setSection] = useState<Section>(defaultSection ?? (pdf ? "qa" : "guide"));
  useEffect(() => {
    if (defaultSection) setSection(defaultSection);
  }, [defaultSection]);
  const [prefs, setPrefs] = useState(styles);
  const [temporary, setTemporary] = useState(false);
  const panel = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const active = prefs[section];

  useLayoutEffect(() => {
    const root = document.documentElement.style;
    for (const name of ["reflow", "guide", "qa"] as const) {
      const p = prefs[name];
      root.setProperty("--" + name + "-size", p.size + "px");
      root.setProperty("--" + name + "-font", fonts[p.font][1]);
      root.setProperty("--" + name + "-leading", String(p.leading));
      root.setProperty("--" + name + "-gap", p.gap + "px");
      if (name === "reflow") {
        root.setProperty("--reflow-width", widths[p.width ?? "standard"][1]);
        document.documentElement.dataset.reflowMargins = p.marginMarkers ?? "show";
        document.documentElement.dataset.reflowTerms = p.termHints ? "on" : "off";
      }
    }
  }, [prefs]);

  useLayoutEffect(() => {
    const header = trigger.current!.closest("header")!;
    const measure = () => panel.current?.style.setProperty("--panel-top", header.getBoundingClientRect().bottom + 6 + "px");
    const observer = new ResizeObserver(measure);
    observer.observe(header);
    measure();
    return () => observer.disconnect();
  }, []);

  function update(patch: Partial<TextStyle>) {
    styles = { ...prefs, [section]: { ...active, ...patch } };
    setPrefs(styles);
    if (section === "reflow") {
      const nextHint = Boolean(styles.reflow.termHints);
      for (const listener of termHintListeners) listener(nextHint);
      const nextFullBreaks = Boolean(styles.reflow.fullPageBreaks);
      for (const listener of fullPageBreakListeners) listener(nextFullBreaks);
      const nextScholia = styles.reflow.scholiaDisplay ?? "expanded";
      for (const listener of scholiaDisplayListeners) listener(nextScholia);
    }
    setTemporary(!savePreference(key, JSON.stringify(styles)));
  }

  return <>
    <button type="button" ref={trigger} className="type-trigger" aria-label="阅读设置" title="阅读设置"
      popoverTarget="reading-settings">Aa</button>
    <div popover="auto" id="reading-settings" role="dialog" aria-label="阅读设置" ref={panel}
      style={{ right: "clamp(8px, " + (rightInset + 12) + "px, 100vw - 328px)" }}>
      <div className="flex items-center justify-between">
        <strong className="font-editorial text-base">阅读设置</strong>
        <button type="button" aria-label="关闭阅读设置" popoverTarget="reading-settings" popoverTargetAction="hide"><X size={16}/></button>
      </div>
      {pdf && <div className="flex gap-1 items-center border-b border-[var(--border-hairline)] pb-3">
        <span className="mr-auto">PDF 缩放</span>
        <button type="button" aria-label="缩小 PDF" disabled={pdf.scale <= .6} onClick={() => pdf.change(-.15)}><Minus size={13}/></button>
        <span className="tabular-nums text-center min-w-11">{Math.round(pdf.scale * 100)}%</span>
        <button type="button" aria-label="放大 PDF" disabled={pdf.scale >= 2.4} onClick={() => pdf.change(.15)}><Plus size={13}/></button>
        <button type="button" aria-pressed={pdf.fit} onClick={() => pdf.change(0)}>适宽</button>
      </div>}
      <div className="type-options" role="group" aria-label="排版对象">
        {pdf !== undefined || defaultSection === "reflow" ? (
          <button type="button" aria-pressed={section === "reflow"} onClick={() => setSection("reflow")}>重排正文</button>
        ) : null}
        <button type="button" aria-pressed={section === "guide"} onClick={() => setSection("guide")}>导读正文</button>
        <button type="button" aria-pressed={section === "qa"} onClick={() => setSection("qa")}>伴读问答</button>
      </div>
      <div className="flex items-center gap-3">
        <span>字体</span>
        <div className="type-options flex-1" role="group" aria-label="字体">
          {(Object.keys(fonts) as TextStyle["font"][]).map(id =>
            <button key={id} type="button" style={{fontFamily:fonts[id][1]}} aria-pressed={active.font === id}
              onClick={() => update({font:id})}>{fonts[id][0]}</button>)}
        </div>
      </div>
      {section === "reflow" && (
        <div className="flex items-center gap-3">
          <span>版心</span>
          <div className="type-options flex-1" role="group" aria-label="版心宽度">
            {(Object.keys(widths) as WidthMode[]).map((wId) => (
              <button
                key={wId}
                type="button"
                aria-pressed={(active.width ?? "standard") === wId}
                onClick={() => update({ width: wId })}
              >
                {widths[wId][0]}
              </button>
            ))}
          </div>
        </div>
      )}
      {section === "reflow" && (
        <div className="flex items-center gap-3">
          <span>边码</span>
          <div className="type-options flex-1" role="group" aria-label="原书边码显示">
            {(Object.keys(marginOptions) as MarginMode[]).map(mode => (
              <button key={mode} type="button" aria-pressed={(active.marginMarkers ?? "show") === mode}
                onClick={() => update({ marginMarkers: mode })}>
                {marginOptions[mode]}
              </button>
            ))}
          </div>
        </div>
      )}
      {section === "reflow" && (
        <div className="flex items-center gap-3">
          <span>术语</span>
          <div className="type-options flex-1" role="group" aria-label="正文术语提示">
            <button type="button" aria-pressed={!active.termHints}
              onClick={() => update({ termHints: false })}>
              关闭
            </button>
            <button type="button" aria-pressed={Boolean(active.termHints)}
              onClick={() => update({ termHints: true })}>
              轻提示
            </button>
          </div>
        </div>
      )}
      {section === "reflow" && (
        <div className="flex items-center gap-3">
          <span>分页</span>
          <div className="type-options flex-1" role="group" aria-label="跨页分界样式">
            <button type="button" aria-pressed={!active.fullPageBreaks}
              onClick={() => update({ fullPageBreaks: false })}>
              连续阅读
            </button>
            <button type="button" aria-pressed={Boolean(active.fullPageBreaks)}
              onClick={() => update({ fullPageBreaks: true })}>
              完整页眉
            </button>
          </div>
        </div>
      )}
      {section === "reflow" && (
        <div className="flex items-center gap-3">
          <span>夹批</span>
          <div className="type-options flex-1" role="group" aria-label="段下夹批显示">
            {(Object.keys(scholiaOptions) as ScholiaDisplayMode[]).map((mode) => (
              <button
                key={mode}
                type="button"
                aria-pressed={(active.scholiaDisplay ?? "expanded") === mode}
                onClick={() => update({ scholiaDisplay: mode })}
              >
                {scholiaOptions[mode]}
              </button>
            ))}
          </div>
        </div>
      )}
      <Stepper label="字号" field="size" value={active.size} step={1} format={active.size + " px"} update={size => update({size})}/>
      <Stepper label="行距" field="leading" value={active.leading} step={.1} format={active.leading.toFixed(2) + " 倍"} update={leading => update({leading})}/>
      <Stepper label="段间距" field="gap" value={active.gap} step={1} format={active.gap + " px"} update={gap => update({gap})}/>
      <div className="type-sample" aria-label="排版预览" style={{fontFamily:fonts[active.font][1],fontSize:active.size,lineHeight:active.leading}}>
        <p>我们为何相信，明天的船依旧会准时靠岸？</p>
        <p style={{marginTop:active.gap}}>再读一遍，留意其中的理由。</p>
      </div>
      <div className="flex justify-between items-center gap-2 text-xs text-[var(--text-secondary)]">
        <span role="status">{temporary ? "无法保存，仅本次有效" : "文字偏好保存在本浏览器"}</span>
        <button type="button" onClick={() => update(defaults[section])}>
          恢复{section === "reflow" ? "重排" : section === "guide" ? "导读" : "问答"}默认
        </button>
      </div>
    </div>
  </>;
}
