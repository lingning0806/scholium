import { useEffect, useState } from "react";
import { Bell, CalendarClock, ChartNoAxesColumn, History } from "lucide-react";
import { api } from "../../api/client";
import { AlertBooks, type AlertActions } from "./AlertBooks";
import type { ArchivedRun, HealthDashboard, HealthPlan, HealthSummary } from "../../types/bookpack";

const button = "rounded-sm border border-[var(--border-hairline)] px-2.5 py-1.5 disabled:opacity-40 cursor-pointer";
const weeks = ["一", "二", "三", "四", "五", "六", "日"];
const tabs = ["任务档案", "健康趋势", "定期检查", "异常提醒"] as const;
type Tab = typeof tabs[number];
const time = (stamp: string) => new Date(stamp).toLocaleString("zh-CN", {
  timeZone: "Asia/Shanghai", hour12: false,
});
const action = (run: HealthSummary | ArchivedRun) => run.scheduled ? "定期检查" :
  ({ scan: "全库检查", repair: "批量修复", retry: "重试", recheck: "提醒复查", relink: "原件关联" })[run.action];

function Trend({ scans }: { scans: HealthSummary[] }) {
  if (!scans.length) return <p>完成一次全库检查后即可查看趋势。</p>;
  const current = scans[0];
  const change = current.comparison;
  return <div className="space-y-3">
    <h3 className="font-semibold">最近 {scans.length} 次全库检查 · 正常书目占比</h3>
    <div className="space-y-2">
      {scans.map(run => {
        const rate = run.books ? Math.round(run.healthy / run.books * 100) : null;
        return <div key={run.run_id} className="flex items-center gap-3 font-index">
          <span>{time(run.updated_at)}</span>
          <div className="flex-1 h-2 bg-[var(--bg-surface)]">
            <div className="h-full bg-[var(--accent-gold)]" style={{ width: (rate ?? 0) + "%" }} />
          </div>
          <span className="text-right min-w-28">{run.healthy} / {run.books} · {rate === null ? "—" : rate + "%"}</span>
        </div>;
      })}
    </div>
    {change ? <div className="flex flex-wrap gap-x-5 gap-y-2 border-t border-[var(--border-hairline)] pt-3">
      <b>与上次全库检查相比</b>
      <span>恢复正常 {change.resolved} 本</span>
      <span>新增异常 {change.new_issues} 本</span>
      <span>异常类型变化 {change.changed} 本</span>
      <span>新入库 {change.added} 本</span>
      <span>已移出 {change.removed} 本</span>
    </div> : <p>再完成一次全库检查，即可对比书目变化。</p>}
  </div>;
}

function PlanEditor({ plan, saved }: { plan: HealthPlan; saved: () => void }) {
  const [frequency, setFrequency] = useState(plan.frequency);
  const [weekday, setWeekday] = useState(plan.weekday);
  const [at, setAt] = useState(plan.at);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return <form className="space-y-3" onSubmit={async e => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await api.setHealthPlan({ frequency, weekday, at });
      saved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "无法保存计划");
    } finally { setBusy(false); }
  }}>
    <div className="flex flex-wrap items-center gap-3">
      <select aria-label="检查频率" className={button} value={frequency}
        onChange={e => setFrequency(e.target.value as HealthPlan["frequency"])}>
        <option value="off">关闭</option><option value="daily">每天</option><option value="weekly">每周</option>
      </select>
      {frequency === "weekly" && <select aria-label="检查日" value={weekday} className={button}
        onChange={e => setWeekday(Number(e.target.value))}>
        {weeks.map((w, i) => <option key={w} value={i}>周{w}</option>)}
      </select>}
      {frequency !== "off" && <label>北京时间 <input type="time" required aria-label="检查时间"
        className={button} value={at} onChange={e => setAt(e.target.value)} /></label>}
      <button disabled={busy} className={button}>保存计划</button>
      <span aria-live="polite">{error || (plan.next_at ? "下次检查 · " + time(plan.next_at) : "定期检查已关闭")}</span>
    </div>
    <p>只检查，不自动修复。后端关闭或有其他任务时，恢复空闲后补查一次。异常提醒保留在本地书库。</p>
  </form>;
}

export function HealthHistory({ completedId, onSchedule, expanded, onExpand, ...controls }: AlertActions & {
  expanded: boolean; onExpand: () => void;
  completedId?: string; onSchedule: (enabled: boolean) => void;
}) {
  const [tab, setTab] = useState<Tab>();
  const [pending, setPending] = useState(false);
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<HealthDashboard>();
  const [detail, setDetail] = useState<ArchivedRun>();
  const [refresh, setRefresh] = useState(0);
  const [error, setError] = useState("");
  const reload = () => setRefresh(n => n + 1);
  useEffect(() => {
    let active = true;
    api.healthHistory(offset).then(d => {
      if (!active) return;
      setData(d);
      setError("");
      onSchedule(d.plan.frequency !== "off");
    }).catch(() => { if (active) setError("无法加载历史记录"); });
    return () => { active = false; };
  }, [completedId, offset, refresh, onSchedule, tab]);

  const detailId = detail?.run_id;
  useEffect(() => {
    if (!detailId || !completedId) return;
    let current = true;
    api.archivedRun(detailId).then(result => {
      if (current) setDetail(result);
    }).catch(() => { if (current) setError("复查状态未更新，请刷新"); });
    return () => { current = false; };
  }, [detailId, completedId, refresh]);

  async function view(run: HealthSummary) {
    try { setDetail(await api.archivedRun(run.run_id)); }
    catch { setError("无法读取任务详情"); }
  }

  const icons = [History, ChartNoAxesColumn, CalendarClock, Bell];
  const isNotice = tab === "异常提醒";
  const runs = isNotice ? (pending ? data?.pending : data?.notices) : data?.history;
  const count = (isNotice ? (pending ? data?.pending_total : data?.unread) : data?.total) ?? 0;
  return <>
    {!expanded && !!(data?.unread || data?.pending_books || error || data?.schedule_error) &&
    <button type="button" className="cursor-pointer px-3 py-2 text-[var(--accent-vermilion)] underline"
      onClick={() => {
        setTab("异常提醒");
        setDetail(undefined);
        setPending(!!data?.pending_books);
        setOffset(0);
        onExpand();
      }}>
      {error || data?.schedule_error || "异常提醒"}
      {!!data?.unread && " · " + data.unread + " 条未读"}
      {!!data?.pending_books && " · " + data.pending_books + " 本待处理"}
    </button>}
  <div hidden={!expanded} className="px-5 pb-3">
    <div className="flex flex-wrap items-center gap-x-5 gap-y-2">
      {tabs.map((name, i) => {
        const Icon = icons[i];
        return <button key={name} className="flex items-center gap-1.5 cursor-pointer py-1"
          style={{ color: tab === name ? "var(--accent-vermilion)" : "var(--text-secondary)" }}
          aria-expanded={tab === name} aria-label={name} onClick={() => {
            setDetail(undefined); setPending(false); setTab(tab === name ? undefined : name); setOffset(0);
          }}>
          <Icon size={14} />{name}
          {i === 0 && data && <span>{data.total}</span>}
          {i === 2 && data?.plan.next_at && <span>· 已开启</span>}
          {i === 3 && !!data?.pending_books && <span>{data.pending_books} 本待处理</span>}
          {i === 3 && !!data?.unread && <b aria-live="polite"
            className="rounded-full text-white bg-[var(--accent-vermilion)] px-2">{data.unread} 条未读</b>}
        </button>;
      })}
    </div>
    {(error || data?.schedule_error) && <p role="alert">{error || data?.schedule_error} <button onClick={reload}>刷新</button></p>}
    {tab && data && <section aria-label={tab} className="mt-2 bg-[var(--bg-canvas)] border border-[var(--border-hairline)] p-4 space-y-3">
      {tab === "健康趋势" ? <Trend scans={data.scans} /> :
       tab === "定期检查" ? <PlanEditor plan={data.plan} saved={reload} /> :
       detail ? <>
         <div className="flex items-center flex-wrap gap-3">
           <button className={button} onClick={() => setDetail(undefined)}>返回列表</button>
           <strong>{action(detail)} · {time(detail.updated_at)}</strong>
           {(["csv", "json"] as const).map(fmt => <a key={fmt} download className={button}
             href={api.archiveReport(detail.run_id, fmt)}>下载历史 {fmt.toUpperCase()}</a>)}
           {detail.unread && <button className={button} onClick={async () => {
             try {
               await api.acknowledgeHealth(detail.run_id);
               setDetail(undefined); setOffset(0); reload();
             } catch { setError("无法更新提醒"); }
           }}>标为已读</button>}
         </div>
         {isNotice ? <AlertBooks key={detail.run_id} detail={detail} pending={pending} {...controls} /> :
         <div className="max-h-64 overflow-auto divide-y divide-[var(--border-hairline)]">
           {detail.rows.filter(r => r.batch_id === detail.run_id).map(r =>
             <div key={r.book_id} className="flex justify-between gap-4 py-2">
               <b>{r.title}</b><span>{r.detail}</span>
             </div>)}
         </div>}
       </> : <>
         {isNotice && <div className="flex items-center flex-wrap gap-3">
           <button className={button} disabled={!pending} onClick={() => {setPending(false); setOffset(0);}}>未读提醒（{data.unread}）</button>
           <button className={button} disabled={pending} onClick={() => {setPending(true); setOffset(0);}}>待处理（{data.pending_books} 本）</button>
           <span>标为已读后，尚未解决的书目仍可在待处理中查看。</span>
         </div>}
         {!runs?.length && <p>{isNotice ? (pending ? "暂无待处理书目" : "暂无未读提醒") : "暂无已完成任务"}</p>}
         {runs?.map(run => <button key={run.run_id} onClick={() => view(run)}
           className="flex w-full flex-wrap gap-3 justify-between py-2 cursor-pointer text-left border-b border-[var(--border-hairline)]">
           <span>{time(run.updated_at)} · {action(run)}{run.unread && " · 未读"}</span>
           <span>{isNotice ? (pending ? `${run.outstanding} 本待处理` : `${run.alerts} 本异常`) :
             run.action === "relink" ? `原件可用 ${run.linked ?? 0} 本 · 未关联 ${run.total - (run.linked ?? 0)} 本` :
             run.action === "scan" ? `正常 ${run.healthy} 本 · 异常 ${run.books - run.healthy} 本` :
             `处理 ${run.total} 本 · 修复 ${run.repaired} 本 · 失败 ${run.failed} 本`}　查看详情 ›</span>
         </button>)}
         {count > 10 && <div className="flex items-center gap-3">
           <button disabled={!offset} onClick={() => setOffset(offset - 10)}>上一页</button>
           <span>{offset / 10 + 1} / {Math.ceil(count / 10)}</span>
           <button disabled={offset + 10 >= count} onClick={() => setOffset(offset + 10)}>下一页</button>
         </div>}
       </>}
    </section>}
  </div>
  </>;
}
