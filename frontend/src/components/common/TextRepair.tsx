import { useEffect, useRef, useState } from "react";
import { api } from "../../api/client";
import { useReaderStore } from "../../store/readerStore";

type Health = Awaited<ReturnType<typeof api.textHealth>>;

export function TextRepair({ bookId, editionId = "primary" }: { bookId: string; editionId?: string }) {
  const blocked = useReaderStore(s => s.progressBlocked);
  const failure = useReaderStore(s => s.progressError);
  const contentRevision = useReaderStore(s => s.contentRevision);
  const refreshSource = useReaderStore(s => s.refreshSource);
  const bumpContentRevision = useReaderStore(s => s.bumpContentRevision);
  const [health, setHealth] = useState<Health>();
  const [busy, setBusy] = useState(false);
  const [busyMode, setBusyMode] = useState<"repair" | "sync" | null>(null);
  const [error, setError] = useState("");
  const [report, setReport] = useState("");
  const [attempt, setAttempt] = useState(0);
  const lastAutoCheckRef = useRef(0);

  useEffect(() => {
    let current = true;
    setError("");
    api.textHealth(bookId, editionId).then(
      result => { if (current) setHealth(result); },
      () => { if (current) setError("无法检查逐页文本，请重试。"); }
    );
    return () => { current = false; };
  }, [bookId, editionId, contentRevision, attempt]);

  useEffect(() => {
    const triggerCheck = () => {
      if (busy || document.visibilityState !== "visible") return;
      const now = Date.now();
      if (now - lastAutoCheckRef.current < 1000) return;
      lastAutoCheckRef.current = now;
      setAttempt(n => n + 1);
    };
    window.addEventListener("focus", triggerCheck);
    document.addEventListener("visibilitychange", triggerCheck);
    return () => {
      window.removeEventListener("focus", triggerCheck);
      document.removeEventListener("visibilitychange", triggerCheck);
    };
  }, [busy]);

  async function syncSource() {
    setBusy(true);
    setBusyMode("sync");
    setError("");
    try {
      const result = await refreshSource(bookId, editionId);
      const status = await api.textHealth(bookId, editionId);
      if (useReaderStore.getState().activeBookId !== bookId) return;
      setHealth(status);
      if (status.status === "ok" && !status.source_error) {
        const pagePart = result.old_pages !== result.pages
          ? `${result.old_pages} → ${result.pages} 页`
          : `${result.pages} 页`;
        const citePart = editionId === "primary"
          ? ` · 核验导读 ${result.prelude} 条、问答 ${result.qa} 条 · 未核实 ${result.unverified} 条`
          : "";
        setReport(`已同步最新 PDF（${pagePart}）${citePart}`);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "同步失败，请重新检查。");
    } finally {
      setBusy(false);
      setBusyMode(null);
    }
  }

  async function repair() {
    setBusy(true);
    setBusyMode("repair");
    setError("");
    try {
      const result = await api.repairText(bookId);
      const [prelude, threads, status, nextManifest, nextToc, nextEditions] = await Promise.all([
        api.getPrelude(bookId),
        api.listThreads(bookId),
        api.textHealth(bookId, editionId),
        api.getBook(bookId),
        api.getToc(bookId, editionId !== "primary" ? editionId : undefined),
        api.listEditions(bookId).catch(() => useReaderStore.getState().editions),
      ]);
      if (useReaderStore.getState().activeBookId !== bookId) return;
      useReaderStore.setState({
        prelude,
        threads,
        manifest: nextManifest,
        editions: nextEditions,
        ...(useReaderStore.getState().activeEditionId === editionId ? { toc: nextToc } : {}),
        pendingJump: null,
      });
      bumpContentRevision();
      setHealth(status);
      if (status.status === "ok" && !status.source_error) {
        setReport(`已修复 ${result.pages} 页 · 核验导读 ${result.prelude} 条、问答 ${result.qa} 条 · 未核实 ${result.unverified} 条`);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "修复失败，请重新检查。");
    } finally {
      setBusy(false);
      setBusyMode(null);
    }
  }

  const warning = blocked || failure ? <p role="alert" className="px-4 py-2 text-xs text-[var(--accent-vermilion)]">
    {blocked ? "原进度文件无法读取，已暂停保存页码。仍可阅读和记笔记，请检查同步或备份后重开本书。" : failure}
  </p> : null;
  if (!report && !error && (!health || (health.status === "ok" && !health.source_error))) return warning;
  const heading = report || (
    busy
      ? (busyMode === "sync" ? "正在同步最新 PDF、重建索引并核验引文…" : "正在提取文本、坐标并核验引文…")
      : (health?.can_refresh_source ? "检测到原 PDF 已更新" : health?.detail)
  );
  return (
    <>{warning}<section aria-label="逐页文本检查" className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-xs border-b"
      style={{ background: "var(--accent-gold-soft)", borderColor: "var(--border-hairline)" }}>
      <div role="status" className="space-y-1">
        <strong>{heading}</strong>
        {!report && <p>{error || health?.source_error ||
          "仅从原始 PDF 重建逐页文本与坐标，保留导读、对话和批注。"}</p>}
      </div>
      {report ? (
        <button onClick={() => setReport("")} aria-label="关闭修复结果">×</button>
      ) : (
        <div className="flex gap-2">
          <button disabled={busy} onClick={() => setAttempt(n => n + 1)}
            className="cursor-pointer px-2">重新检查</button>
          {health?.can_refresh_source && (
            <button disabled={busy} onClick={syncSource}
              className="cursor-pointer rounded-sm px-3 py-2 text-white disabled:opacity-50"
              style={{ background: "var(--accent-gold)" }}>
              同步最新 PDF
            </button>
          )}
          {health?.can_repair && (
            <button disabled={busy} onClick={repair}
              className="cursor-pointer rounded-sm px-3 py-2 text-white disabled:opacity-50"
              style={{ background: "var(--accent-gold)" }}>
              从原始 PDF 修复并核验
            </button>
          )}
        </div>
      )}
    </section></>
  );
}
