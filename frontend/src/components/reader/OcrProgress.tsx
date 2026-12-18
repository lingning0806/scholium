import { useEffect, useState } from "react";
import { create } from "zustand";
import { api } from "../../api/client";
import type { OcrAction, OcrEngine, OcrJob } from "../../types/bookpack";
import { useReaderStore } from "../../store/readerStore";
import { refreshMissing } from "./usePageOcr";

const useJob = create<{ job?: OcrJob | null; error?: string; tick: number }>(() => ({ tick: 0 }));

export function useOcrProgress(book: string | null, editionId = "primary") {
  const tick = useJob(s => s.tick);
  useEffect(() => {
    if (!book) return;
    let cancelled = false;
    let timer: number;
    let last = "";
    let prevRunning = false;
    async function poll(id: string) {
      try {
        const job = await api.ocrJob(id, editionId);
        if (cancelled) return;
        useJob.setState({ job, error: "" });
        if (!job) return;
        const key = job.id + "/" + job.cursor + "/" + job.state;
        if (key !== last) {
          refreshMissing(id, editionId);
          if (last || prevRunning) {
            useReaderStore.getState().bumpContentRevision();
          }
        }
        last = key;
        prevRunning = job.state === "running" || job.align_status === "running";
        // A paused task may resume in a different window.
        if (job.state !== "finished" || job.in_flight)
          timer = window.setTimeout(() => void poll(id), job.state === "paused" && !job.in_flight ? 4000 : 850);
      } catch {
        if (cancelled) return;
        useJob.setState({error: "暂时无法读取任务，稍后将自动重试。"});
        timer = window.setTimeout(() => void poll(id), 5000);
      }
    }
    void poll(book);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [book, editionId, tick]);
}

export function OcrProgress({book, editionId = "primary", engine, language}: {book: string; editionId?: string; engine?: OcrEngine; language: string}) {
  const { job: active, error } = useJob();
  const job = active?.book === book && (active.edition_id || "primary") === editionId ? active : null;
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState("");
  const jump = useReaderStore(s => s.jumpToPage);
  const done = !job || job.state === "finished";
  async function change(action: OcrAction) {
    setPending(true);
    setMessage("");
    try {
      const next = await api.changeOcrJob(book, action, job?.id, engine, language, {
        edition_id: editionId,
        auto_align: editionId !== "primary",
      });
      if (useReaderStore.getState().activeBookId === book) useJob.setState({ job: next });
    } catch (e) {
      setMessage(e instanceof Error ? e.message : "无法修改任务");
    } finally {
      useJob.setState(s => ({ tick: s.tick+1 }));
      setPending(false);
    }
  }
  const failed = Object.entries(job?.failed ?? {});
  const btn = "px-2 py-1.5 rounded-sm border cursor-pointer disabled:opacity-50";
  return <section aria-label="整本识别" className="border-y border-[var(--border-hairline)] py-3 space-y-2">
    <p className="flex items-center justify-between">
      <strong>整本 OCR</strong>
      {job && <span role="status">{done ? "已结束" : job.state === "paused"
        ? job.in_flight ? "本页结束后暂停" : "已暂停" : "后台处理中"} · {job.cursor} / {job.total}</span>}
    </p>
    {job && <>
      <progress className="w-full h-1.5 accent-[var(--accent-gold)]" value={job.cursor} max={job.total}/>
      <div>{job.engine} · {job.language} · 跳过原生 {job.native} 页 · 复用 {job.skipped} 页
        {job.next_page && " · 待完成 p." + job.next_page}</div>
      {failed.length > 0 && <details>
        <summary className="cursor-pointer text-[var(--accent-vermilion)]">失败 {failed.length} 页 · 查看原因</summary>
        <div className="max-h-32 overflow-auto">{failed.map(([n,reason]) =>
          <button key={n} className="block text-left underline cursor-pointer" onClick={() => jump(Number(n))}>
            p.{n} · {reason}
          </button>)}</div>
      </details>}
      {job.low.length > 0 && <details>
        <summary className="cursor-pointer">本次发现低置信度 {job.low.length} 页</summary>
        {job.low.map(n => <button className="underline cursor-pointer mr-2" key={n} onClick={() => jump(n)}>p.{n}</button>)}
      </details>}
    </>}
    <div className="flex gap-2 flex-wrap">
      {done ? <>
        <button className={btn} disabled={!engine || pending || job?.in_flight} onClick={() => change("start")}>
          {job ? "增量识别" : "后台识别全书"}
        </button>
        {!!failed.length && <button className={btn} disabled={!engine || pending || job?.in_flight}
          onClick={() => change("retry")}>仅重试失败页</button>}
      </> : <button className={btn} disabled={pending}
        onClick={() => change(job.state === "paused" ? "resume" : "pause")}>
        {job.state === "paused" ? "继续识别" : "暂停识别"}
      </button>}
    </div>
    <p className="text-[var(--text-secondary)]">按上方引擎逐页补缺，跳过原生文字与已有结果。退出后下次启动续跑。</p>
    {(message || error || job?.error) && <p role="alert" className="text-[var(--accent-vermilion)]">{message || error || job?.error}</p>}
  </section>;
}
