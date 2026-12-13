import { useEffect, useState } from "react";
import { Activity, ChevronDown, Download, Pause, Play, RotateCcw } from "lucide-react";
import { SourceRelink, sourceProblem } from "./SourceRelink";
import { HealthHistory } from "./HealthHistory";
import { api } from "../../api/client";
import type { HealthRow, HealthRun, SourceLink } from "../../types/bookpack";

const labels = {
  all: "全部", eligible: "可修复", failed: "执行失败", blocked: "暂不可修复",
  missing: "文本缺失", corrupt: "文本损坏", stale: "文本过期", legacy: "旧版未标记",
  pdf_missing: "原件缺失", pdf_changed: "原件不符", unavailable: "不可读取",
  removed: "已移出", ok: "正常", pending: "待检查",
};
type Filter = keyof typeof labels;
const actions = { scan: "全库检查", repair: "批量修复", retry: "重试", recheck: "提醒复查", relink: "原件关联" };
const states = { queued: "排队中", working: "处理中", checked: "已检查", blocked: "暂不可修复",
  failed: "执行失败", repaired: "已修复", skipped: "已跳过" };

function matches(row: HealthRow, filter: Filter) {
  if (filter === "all") return true;
  if (filter === "eligible") return row.eligible;
  if (filter === "blocked" || filter === "failed") return row.state === filter;
  return row.issue === filter;
}

const outline = "inline-flex items-center justify-center gap-1.5 border border-[var(--border-hairline)] rounded-sm px-3 py-1.5 cursor-pointer disabled:opacity-50 disabled:cursor-default";

export function LibraryHealth({ expanded, onExpand, onLocate, onRelink }: {
  expanded: boolean; onExpand: () => void; onLocate: (id: string) => boolean; onRelink: () => void }) {
  const [run, setRun] = useState<HealthRun>();
  const [open, setOpen] = useState(false);
  const [filter, setFilter] = useState<Filter>("all");
  const [ids, setIds] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [scheduled, setScheduled] = useState(false);
  const [pollError, setPollError] = useState(false);
  const [posting, setPosting] = useState(false);
  const [refresh, setRefresh] = useState(0);

  useEffect(() => {
    let mounted = true;
    let timer: number;
    async function poll() {
      try {
        const data = await api.libraryHealth();
        if (!mounted) return;
        setRun(data);
        setPollError(false);
        if (data.running || scheduled) timer = window.setTimeout(poll, data.running ? 400 : 4000);
      } catch {
        if (mounted) {
          setPollError(true);
          timer = window.setTimeout(poll, 1800);
        }
      }
    }
    if (!posting) void poll();
    return () => { mounted = false; window.clearTimeout(timer); };
  }, [posting, refresh, scheduled]);

  useEffect(() => {
    if (run?.action === "relink" && !run.running && !run.paused) onRelink();
  }, [run?.run_id, run?.action, run?.running, run?.paused, onRelink]);

  const rows = run?.rows ?? [];
  const busy = posting || !!run?.running || !!run?.paused || pollError;
  const phase = run?.pause_requested ? "暂停中" : run?.paused ? "已暂停" : run?.running ? "中" : "完成";
  const visible = rows.filter(row => matches(row, filter));
  const eligible = visible.filter(row => row.eligible);
  const selected = eligible.filter(row => ids.includes(row.book_id)).map(row => row.book_id);
  const failed = rows.filter(row => row.state === "failed");
  const working = rows.find(row => row.state === "working");

  async function start(action: HealthRun["action"] | "pause" | "resume", books: string[] = [], alertId = "", links?: Record<string, SourceLink>) {
    setPosting(true);
    setError("");
    try {
      const data = await api.startMaintenance(action, run?.run_id ?? "", books, alertId, links);
      setRun(data);
      setOpen(true);
      setFilter("all");
      setIds([]);
    } catch (e) {
      setError(e instanceof Error ? e.message : "操作失败");
    } finally {
      setPosting(false);
    }
  }

  return (
    <section aria-label="书库健康检查" className={expanded ? "border text-xs" : "text-xs [&:has(>button)]:mb-4"}
      style={{ borderColor: "var(--border-hairline)", background: "var(--bg-elevated)" }}>
      {!expanded && (busy || error || run?.error || failed.length > 0) && (
        <button type="button" onClick={onExpand} className="px-3 py-2 cursor-pointer underline text-[var(--accent-vermilion)]">
          {pollError || error || run?.error ? "书库维护异常" : posting ? "正在提交任务…" :
            busy && run ? actions[run.action] + phase + " · " + run.done + " / " + run.total :
            "上次维护失败 " + failed.length + " 本"} · 查看任务
        </button>
      )}
      <div hidden={!expanded}>
      <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-4">
        <div className="space-y-1">
          <h2 id="library-inspection" tabIndex={-1} className="flex items-center gap-2 text-base font-editorial font-semibold">
            <Activity size={17} style={{ color: "var(--accent-gold)" }} />书库健康巡检
          </h2>
          <p style={{ color: "var(--text-secondary)" }}>
            {run?.run_id ? `共 ${rows.length} 本 · 可修复 ${rows.filter(r => r.eligible).length} · 暂不可修复 ${rows.filter(r => r.state === "blocked").length} · 失败 ${failed.length}`
              : "逐本检查文本、坐标和原始 PDF 指纹。检查不会修改书包。"}
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          {run?.run_id && <button className={outline} aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? "收起结果" : "查看结果"}<ChevronDown size={14} className={open ? "rotate-180" : ""} />
          </button>}
          {run?.running && <button className={outline} disabled={posting || run.pause_requested || pollError}
            onClick={() => start("pause")}>
            <Pause size={13} />{run.pause_requested ? "等待当前书目完成" : "暂停任务"}
          </button>}
          {run?.paused && <button className={outline} disabled={posting || pollError}
            onClick={() => start("resume")}><Play size={13} />继续任务</button>}
          <button disabled={busy || !run} className={outline} onClick={() => start("scan")}>
            {run?.run_id ? "重新检查全库" : "检查全库"}
          </button>
        </div>
      </div>
      </div>
      <HealthHistory expanded={expanded} onExpand={onExpand} completedId={run?.running || run?.paused ? "" : run?.run_id}
        onSchedule={setScheduled} onLocate={onLocate} busy={busy || !run} run={run}
        onTask={start} />
      <div hidden={!expanded}>
      {(error || run?.error || pollError) && <div role="alert" className="px-5 pb-3" style={{ color: "var(--accent-vermilion)" }}>
        {error || run?.error || "后端暂时不可用，正在自动重连…"}
        <button className={outline} onClick={() => { setError(""); setRefresh(v => v + 1); }}>刷新状态</button>
      </div>}
      {posting && <p role="status" className="px-5 pb-3">正在提交任务…</p>}
      {!posting && run?.run_id && (busy || open) && <div className="px-5 pb-3 space-y-2">
        <div role="status" data-run-id={run.run_id} className="flex gap-3 items-center">
          <span className="shrink-0">{run.scheduled ? "定期检查" : actions[run.action]}{phase} · {run.done} / {run.total}</span>
          <span className="truncate" style={{ color: "var(--text-secondary)" }}>{working?.title}</span>
          {run.recoveries > 0 && <span className="shrink-0" style={{ color: "var(--accent-gold)" }}>已从中断恢复</span>}
        </div>
        <progress aria-label="维护进度" className="block w-full h-1.5" style={{ accentColor: "var(--accent-gold)" }}
          max={run.total || 1} value={run.done} />
      </div>}
      {open && run && <div className="px-5 pb-4 space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <select aria-label="故障类型" value={filter} className={outline}
            style={{ background: "var(--bg-canvas)" }}
            onChange={e => { setFilter(e.target.value as Filter); setIds([]); }}>
            {(Object.keys(labels) as Filter[]).map(key => (
              <option key={key} value={key}>{labels[key]}（{rows.filter(row => matches(row, key)).length}）</option>
            ))}
          </select>
          <button className={outline} disabled={busy || !eligible.length}
            onClick={() => setIds(selected.length === eligible.length ? [] : eligible.map(r => r.book_id))}>
            {eligible.length && selected.length === eligible.length ? "取消全选" : "全选当前可修复项"}
          </button>
          <button className={outline + " text-white"} style={{ background: "var(--accent-gold)" }}
            disabled={busy || !selected.length} onClick={() => start("repair", selected)}>
            修复已选（{selected.length}）
          </button>
          {failed.length > 0 && <button className={outline} disabled={busy} onClick={() => start("retry")}>
            <RotateCcw size={13} />重试全部失败项（{failed.length}）
          </button>}
        </div>
        <div className="flex flex-wrap items-center gap-2 justify-between">
          <p style={{ color: "var(--text-secondary)" }}>
            {run.pause_requested ? "正在完成当前书目，随后暂停。"
              : run.paused ? "进度已保存，重启后仍保持暂停。"
              : run.running ? "逐本保存进度。暂停将在当前书目完成后生效。"
              : "修复保留导读、历史问答和批注。切换筛选会清空勾选。"}
          </p>
          <div className="flex items-center gap-2">
            <span style={{ color: "var(--text-muted)" }}>全库报告 · {new Date(run.updated_at).toLocaleString()}</span>
            {(["csv", "json"] as const).map(fmt => (
              <a key={fmt} download href={api.healthReport(run.run_id, fmt)}
                className={outline} aria-label={`导出 ${fmt.toUpperCase()} 报告`}>
                <Download size={13} />{fmt.toUpperCase()}
              </a>
            ))}
          </div>
        </div>
        <SourceRelink key={run.run_id + filter} run={run} busy={busy} submit={start}
          ids={visible.filter(row => sourceProblem(row.issue)).map(row => row.book_id)} />
        <ul className="max-h-80 overflow-y-auto divide-y divide-[var(--border-hairline)]">
          {visible.map(row => (
            <li key={row.book_id} className="grid grid-cols-[minmax(0,1fr)_auto] sm:grid-cols-[minmax(0,1fr)_6rem_minmax(0,1.4fr)_6rem] items-center gap-x-3 gap-y-1 py-2.5">
              <label className="flex min-w-0 items-center gap-2">
                <input type="checkbox" disabled={busy || !row.eligible} checked={ids.includes(row.book_id)}
                  onChange={e => setIds(e.target.checked ? [...ids, row.book_id] : ids.filter(id => id !== row.book_id))} />
                <span title={row.title} className="truncate font-medium text-sm">{row.title}</span>
              </label>
              <span>{labels[row.issue]}</span>
              <span style={{ color: "var(--text-secondary)" }}>{row.detail}</span>
              {row.state === "failed" ? <button className={outline} disabled={busy}
                aria-label={`重试《${row.title}》`} onClick={() => start("retry", [row.book_id])}>重试</button>
                : <span className="text-right" style={{ color: row.state === "blocked" ? "var(--accent-vermilion)" : "var(--accent-gold)" }}>{states[row.state]}</span>}
            </li>
          ))}
        </ul>
        {!visible.length && <p className="py-3 text-center">{rows.length ? "当前筛选没有匹配项" : "书库暂无书包"}</p>}
      </div>}
      </div>
    </section>
  );
}
