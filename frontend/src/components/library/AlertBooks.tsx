import { useState } from "react";
import { MapPin, RefreshCw } from "lucide-react";
import { SourceRelink, sourceProblem } from "./SourceRelink";
import type { ArchivedRun, HealthRun, SourceLink } from "../../types/bookpack";

export interface AlertActions {
  onLocate: (id: string) => boolean;
  onTask: (action: "repair" | "recheck" | "relink", ids: string[], alert: string, links?: Record<string, SourceLink>) => Promise<void>;
  busy: boolean;
  run?: HealthRun;
}

const button = "rounded-sm border border-[var(--border-hairline)] px-2.5 py-1.5 disabled:opacity-40 cursor-pointer";
const states = { open: "待修复", failed: "处理失败", blocked: "暂不可修复", resolved: "已解决", removed: "已移出" };

export function AlertBooks({ detail, pending, busy, run, onTask, onLocate }:
  AlertActions & { detail: ArchivedRun; pending: boolean }) {
  const [picked, setPicked] = useState<string[]>([]);
  const [error, setError] = useState("");
  const state = (id: string) => detail.alert_status[id];
  // Keep the books visible after a repair even when a failure creates a new notice.
  const [included] = useState(() => detail.alert_ids.filter(id => !pending || state(id).latest ||
    ["resolved", "removed"].includes(state(id).status)));
  const items = detail.rows.filter(row => included.includes(row.book_id));
  const unresolved = included.filter(id => !["removed", "resolved"].includes(state(id).status));
  const eligible = unresolved.filter(id => {
    const item = state(id);
    return item.status !== "blocked" && ["corrupt", "stale", "missing", "legacy"].includes(item.issue);
  });
  const selected = eligible.filter(id => picked.includes(id));
  const progress = new Map(run?.rows.map(row => [row.book_id, row]));
  const submitting = async (action: "repair" | "recheck", ids: string[]) => {
    setError("");
    setPicked([]);
    await onTask(action, ids, detail.run_id);
  };

  return <section id="notice-books" tabIndex={-1} aria-label="提醒书目" className="space-y-3 outline-none">
    <div className="flex items-center flex-wrap gap-2">
      <b>待处理 {unresolved.length} 本 · 已解决 {items.filter(r => state(r.book_id).status === "resolved").length} 本</b>
      <button className={button} disabled={busy || !eligible.length}
        onClick={() => setPicked(selected.length === eligible.length ? [] : eligible)}>
        {eligible.length > 0 && selected.length === eligible.length ? "取消全选" : "全选可修复书目"}
      </button>
      <button className={button + " bg-[var(--accent-gold)] text-white"} disabled={busy || !selected.length}
        onClick={() => submitting("repair", selected)}>修复所选并复查（{selected.length}）</button>
      <button className={button + " inline-flex items-center gap-1"} disabled={busy || !unresolved.length}
        onClick={() => submitting("recheck", unresolved)}><RefreshCw size={12} />仅复查未解决项</button>
    </div>
    <p style={{ color: "var(--text-secondary)" }}>修复前再次检查原件。修复后自动复查，保留导读、问答和批注。原件恢复后可先复查。</p>
    {run && <SourceRelink key={run.run_id} run={run} busy={busy} submit={onTask} alertId={detail.run_id}
      ids={unresolved.filter(id => sourceProblem(state(id).issue))} />}
    {error && <p role="alert">{error}</p>}
    <div className="max-h-80 overflow-auto divide-y divide-[var(--border-hairline)]">
      {items.map(({ book_id: id, title }) => {
        const item = state(id);
        const row = progress.get(id);
        const active = busy && row?.batch_id === run?.run_id && row?.operation;
        const label = active && row.state === "working" ? "处理中" :
          active && row.state === "queued" ? "排队中" : states[item.status];
        return <div key={id} className="grid sm:grid-cols-[minmax(0,1fr)_6rem_minmax(0,1.3fr)_auto] items-center gap-2 py-3">
          <label className="flex gap-2 min-w-0 items-center">
            <input type="checkbox" aria-label={`选择《${title}》`} disabled={busy || !eligible.includes(id)}
              checked={selected.includes(id)} onChange={e => setPicked(e.target.checked ? [...picked, id] : picked.filter(k => k !== id))} />
            <b className="truncate" title={title}>{title}</b>
          </label>
          <span style={{ color: item.status === "resolved" ? "var(--accent-gold)" : "var(--accent-vermilion)" }}>{label}</span>
          <div>
            <span>{item.detail}</span>
            <div className="mt-1 text-[11px]" style={{ color: "var(--text-muted)" }}>
              {new Date(item.checked_at).toLocaleString("zh-CN")}
            </div>
          </div>
          <button className={button + " inline-flex items-center gap-1"} disabled={item.status === "removed"}
            aria-label={`定位《${title}》`} onClick={() => setError(onLocate(id) ? "" : "书目不在当前列表，请重新检查书库。")}>
            <MapPin size={12} />定位书目
          </button>
        </div>;
      })}
    </div>
  </section>;
}
