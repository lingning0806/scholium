import { useEffect, useState } from "react";
import { api } from "../../api/client";
import { useReaderStore } from "../../store/readerStore";
import type {
  OcrRefineLineResult,
  OcrRefineRegionResult,
  OcrRefinerInfo,
  PageOcr,
} from "../../types/bookpack";
import { onRevision } from "./OcrVersions";

const btn =
  "px-2 py-1 border rounded-sm cursor-pointer disabled:opacity-50 border-[var(--border-hairline)]";
const inputCls =
  "border rounded-sm px-1.5 py-1 min-w-0 bg-[var(--bg-canvas)] border-[var(--border-hairline)]";

function isRegionResult(
  data: OcrRefineLineResult | OcrRefineRegionResult
): data is OcrRefineRegionResult {
  return "region_bbox" in data && "lines" in data && !("diffs" in data);
}

export function OcrRefinePanel({
  book,
  page,
  record,
  onAdopted,
}: {
  book: string;
  page: number;
  record: PageOcr;
  onAdopted: () => void;
}) {
  const jumpToPage = useReaderStore((s) => s.jumpToPage);
  const [refiners, setRefiners] = useState<OcrRefinerInfo[]>();
  const [refinerId, setRefinerId] = useState("");
  const [mode, setMode] = useState<"auto" | "line" | "block">("auto");
  const [selected, setSelected] = useState<number[]>(() => {
    const low = record.lines
      .map((l, i) => (l.confidence < 0.9 || /[\ufffdſ]/.test(l.text) ? i : -1))
      .filter((i) => i >= 0)
      .slice(0, 8);
    return low.length ? low : record.lines.length ? [0] : [];
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [lineResult, setLineResult] = useState<OcrRefineLineResult | null>(null);
  const [adoptChecks, setAdoptChecks] = useState<Record<number, boolean>>({});
  const [draftEdits, setDraftEdits] = useState<Record<number, string>>({});
  const [regionCoords, setRegionCoords] = useState<[string, string, string, string]>([
    "0.08",
    "0.25",
    "0.92",
    "0.65",
  ]);
  const [regionResult, setRegionResult] = useState<OcrRefineRegionResult | null>(null);

  function loadRefiners() {
    setRefiners(undefined);
    api
      .ocrRefiners()
      .then((res) => {
        const list = res.refiners ?? [];
        setRefiners(list);
        const ready = list.find((r) => r.available);
        setRefinerId(ready ? ready.id : list[0]?.id ?? "");
      })
      .catch(() => setRefiners([]));
  }

  useEffect(() => {
    loadRefiners();
  }, []);

  const availableRefiners = (refiners ?? []).filter((r) => r.available);

  function toggleIndex(idx: number) {
    setSelected((prev) =>
      prev.includes(idx) ? prev.filter((x) => x !== idx) : [...prev, idx].sort((a, b) => a - b)
    );
  }

  async function runLineRefine() {
    if (busy || !selected.length || !refinerId) return;
    setBusy(true);
    setError("");
    setRegionResult(null);
    try {
      const data = await api.refineOcr(book, page, {
        expected: record.revision,
        line_indices: selected.slice(0, 25),
        mode,
        refiner: refinerId,
      });
      if (!isRegionResult(data)) {
        setLineResult(data);
        const checks: Record<number, boolean> = {};
        const drafts: Record<number, string> = {};
        for (const d of data.diffs) {
          checks[d.line_index] = d.changed;
          drafts[d.line_index] = d.new_text;
        }
        setAdoptChecks(checks);
        setDraftEdits(drafts);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "裁片精读失败");
    } finally {
      setBusy(false);
    }
  }

  async function runRegionRefine() {
    if (busy || !refinerId) return;
    const nums = regionCoords.map((v) => Number(v.trim()));
    if (nums.some((n) => !Number.isFinite(n)) || nums[0] >= nums[2] || nums[1] >= nums[3]) {
      setError("区域坐标须为 0 到 1 之间且左上小于右下。");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const data = await api.refineOcr(book, page, {
        expected: record.revision,
        region_bbox: [nums[0], nums[1], nums[2], nums[3]],
        refiner: refinerId,
      });
      if (isRegionResult(data)) {
        setRegionResult(data);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "区域精读失败");
    } finally {
      setBusy(false);
    }
  }

  async function mergeChecked() {
    if (!lineResult || busy) return;
    const merged = record.lines.map((orig, i) => {
      if (adoptChecks[i] && draftEdits[i]?.trim()) {
        return draftEdits[i].trim();
      }
      return orig.text;
    });
    setBusy(true);
    setError("");
    try {
      const updated = await api.reviseOcr(book, page, record.revision, { lines: merged });
      onRevision(book, record, updated);
      setLineResult(null);
      onAdopted();
    } catch (e) {
      setError(e instanceof Error ? e.message : "合并校订保存失败");
    } finally {
      setBusy(false);
    }
  }

  async function adoptCandidateVersion() {
    if (!lineResult?.candidate_key || busy) return;
    setBusy(true);
    setError("");
    try {
      const updated = await api.reviseOcr(book, page, record.revision, {
        version: lineResult.candidate_key,
      });
      onRevision(book, record, updated);
      setLineResult(null);
      onAdopted();
    } catch (e) {
      setError(e instanceof Error ? e.message : "采纳候选版本失败");
    } finally {
      setBusy(false);
    }
  }

  if (refiners === undefined) {
    return <p className="text-xs text-[var(--text-secondary)]">正在检测可选裁片精读插件…</p>;
  }

  if (!availableRefiners.length) {
    return (
      <div className="border border-[var(--border-hairline)] rounded-sm p-2.5 space-y-1.5 text-xs">
        <p className="font-medium">未配置可选本地裁片精读插件</p>
        <p className="text-[var(--text-secondary)]">
          如需对哥特体长 ſ、古希腊文或疑难段落做第二阶段精读，可在后端环境变量配置本地侧车插件；未配置不影响常规 OCR、逐行校订与版本回退。
        </p>
        <button type="button" className={btn} onClick={loadRefiners}>
          重新检测
        </button>
      </div>
    );
  }

  return (
    <div
      className="border border-[var(--border-hairline)] rounded-sm p-2.5 space-y-2.5 text-xs min-w-0"
      aria-label="裁片精读对比面板"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="font-medium">第二阶段裁片精读（不自动覆盖当前正文）</span>
        <div className="flex flex-wrap gap-1.5">
          <select
            aria-label="精读插件"
            className={inputCls}
            value={refinerId}
            disabled={busy}
            onChange={(e) => setRefinerId(e.target.value)}
          >
            {availableRefiners.map((r) => (
              <option key={r.id} value={r.id}>
                {r.label}
              </option>
            ))}
          </select>
          <select
            aria-label="裁片模式"
            className={inputCls}
            value={mode}
            disabled={busy}
            onChange={(e) => setMode(e.target.value as "auto" | "line" | "block")}
          >
            <option value="auto">自动路由</option>
            <option value="line">逐行裁片</option>
            <option value="block">单栏整块</option>
          </select>
        </div>
      </div>

      <div className="flex flex-wrap gap-2 items-center">
        <button
          type="button"
          className={btn}
          disabled={busy}
          onClick={() =>
            setSelected(
              record.lines
                .map((l, i) => (l.confidence < 0.9 ? i : -1))
                .filter((i) => i >= 0)
                .slice(0, 25)
            )
          }
        >
          选中低置信行
        </button>
        <button
          type="button"
          className={btn}
          disabled={busy}
          onClick={() => setSelected(record.lines.map((_, i) => i).slice(0, 8))}
        >
          选中前 8 行
        </button>
        <button type="button" className={btn} disabled={busy} onClick={() => setSelected([])}>
          清空
        </button>
        <span className="text-[var(--text-secondary)]">已选 {selected.length} / 25 行</span>
      </div>

      <div className="max-h-36 overflow-auto border border-[var(--border-hairline)] rounded-sm p-1.5 space-y-1">
        {record.lines.map((line, i) => (
          <div key={i} className="flex items-start gap-1.5 min-w-0">
            <input
              type="checkbox"
              aria-label={`选择第 ${i + 1} 行精读`}
              checked={selected.includes(i)}
              disabled={busy}
              onChange={() => toggleIndex(i)}
            />
            <button
              type="button"
              className="shrink-0 underline cursor-pointer text-[var(--accent-gold)]"
              onClick={() => jumpToPage(page, line.bbox)}
            >
              {i + 1}
            </button>
            <span className="min-w-0 break-words text-[var(--text-secondary)]">{line.text}</span>
          </div>
        ))}
      </div>

      <button
        type="button"
        className={btn + " w-full bg-[var(--border-heavy)] text-[var(--bg-canvas)]"}
        disabled={busy || !selected.length}
        onClick={runLineRefine}
      >
        {busy ? "正在裁片精读…" : "生成精读候选"}
      </button>

      <details className="border-t border-[var(--border-hairline)] pt-2 space-y-1.5">
        <summary className="cursor-pointer text-[var(--text-secondary)]">
          手动区域框精读（第一阶段漏行或截字时兜底）
        </summary>
        <div className="grid grid-cols-4 gap-1 pt-1">
          {(["x0", "y0", "x1", "y1"] as const).map((label, k) => (
            <input
              key={label}
              aria-label={`区域框 ${label}`}
              className={inputCls}
              value={regionCoords[k]}
              disabled={busy}
              onChange={(e) => {
                const next = [...regionCoords] as [string, string, string, string];
                next[k] = e.target.value;
                setRegionCoords(next);
              }}
            />
          ))}
        </div>
        <button type="button" className={btn} disabled={busy} onClick={runRegionRefine}>
          框选区域精读
        </button>
      </details>

      {error && (
        <p role="alert" className="text-[var(--accent-vermilion)]">
          {error}
        </p>
      )}

      {regionResult && (
        <div className="border-t border-[var(--border-hairline)] pt-2 space-y-2">
          <div className="font-medium">手动区域框精读参考（未写入页缓存）</div>
          <img
            src={`data:image/png;base64,${regionResult.crop_png_b64}`}
            alt="手动区域裁片原图"
            className="max-h-40 w-auto max-w-full object-contain border border-[var(--border-hairline)] bg-white"
          />
          <pre className="whitespace-pre-wrap break-words bg-[var(--bg-canvas)] p-2 border border-[var(--border-hairline)] rounded-sm select-text">
            {regionResult.raw_text || "（未识别出文字）"}
          </pre>
        </div>
      )}

      {lineResult && (
        <div className="border-t border-[var(--border-hairline)] pt-2 space-y-2.5" data-refine-result="ready">
          <div className="flex flex-wrap items-center justify-between gap-1 text-[var(--text-secondary)]">
            <span>
              模式：{lineResult.actual_mode === "block" ? "单栏整块" : "逐行裁片"}
              {lineResult.fallback_used && "（整块行数不匹配，已回退逐行）"}
            </span>
            {lineResult.candidate_key && <span>候选已入历史版本库</span>}
          </div>

          {lineResult.warning && (
            <p role="status" className="text-[var(--accent-vermilion)]">
              {lineResult.warning}
            </p>
          )}

          {lineResult.alignment_mismatch && (
            <div className="space-y-2">
              {lineResult.block_crop_png_b64 && (
                <img
                  src={`data:image/png;base64,${lineResult.block_crop_png_b64}`}
                  alt="整块裁片原图"
                  className="max-h-44 w-auto max-w-full object-contain border border-[var(--border-hairline)] bg-white"
                />
              )}
              <pre className="whitespace-pre-wrap break-words bg-[var(--bg-canvas)] p-2 border border-[var(--border-hairline)] rounded-sm select-text">
                {lineResult.raw_block_lines.join("\n")}
              </pre>
            </div>
          )}

          {!lineResult.alignment_mismatch && lineResult.diffs.length > 0 && (
            <div className="space-y-2.5">
              {lineResult.diffs.map((d) => (
                <div
                  key={d.line_index}
                  className="border border-[var(--border-hairline)] rounded-sm p-2 space-y-1.5 bg-[var(--bg-canvas)]"
                  data-refine-diff-line={d.line_index}
                >
                  <div className="flex items-center justify-between gap-2">
                    <label className="flex items-center gap-1.5 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={!!adoptChecks[d.line_index]}
                        disabled={busy}
                        onChange={(e) =>
                          setAdoptChecks((prev) => ({
                            ...prev,
                            [d.line_index]: e.target.checked,
                          }))
                        }
                      />
                      <span>采用第 {d.line_index + 1} 行修正</span>
                    </label>
                    <button
                      type="button"
                      className="underline cursor-pointer text-[var(--accent-gold)]"
                      onClick={() => jumpToPage(page, d.bbox)}
                    >
                      对照原图
                    </button>
                  </div>
                  <img
                    src={`data:image/png;base64,${d.crop_png_b64}`}
                    alt={`第 ${d.line_index + 1} 行裁片原图`}
                    className="max-h-20 w-auto max-w-full object-contain border border-[var(--border-hairline)] bg-white"
                  />
                  <div className="text-[var(--text-secondary)] break-words">
                    原转写：{d.old_text}
                  </div>
                  <textarea
                    aria-label={`第 ${d.line_index + 1} 行精读候选文本`}
                    rows={2}
                    disabled={busy}
                    className={inputCls + " w-full text-sm"}
                    value={draftEdits[d.line_index] ?? d.new_text}
                    onChange={(e) =>
                      setDraftEdits((prev) => ({
                        ...prev,
                        [d.line_index]: e.target.value,
                      }))
                    }
                  />
                </div>
              ))}
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  className={btn + " bg-[var(--border-heavy)] text-[var(--bg-canvas)]"}
                  disabled={busy}
                  onClick={mergeChecked}
                >
                  合并勾选行并标为人工校订
                </button>
                {lineResult.candidate_key && (
                  <button
                    type="button"
                    className={btn}
                    disabled={busy}
                    onClick={adoptCandidateVersion}
                  >
                    采纳整份候选（保持待核对）
                  </button>
                )}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
