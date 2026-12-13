import { useEffect, useState } from "react";
import { api } from "../../api/client";
import { useReaderStore } from "../../store/readerStore";

type Health = Awaited<ReturnType<typeof api.textHealth>>;

export function TextRepair({ bookId }: { bookId: string }) {
  const blocked = useReaderStore(s=>s.progressBlocked);
  const failure = useReaderStore(s=>s.progressError);
  const [health, setHealth] = useState<Health>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [report, setReport] = useState("");
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let current = true;
    setError("");
    api.textHealth(bookId).then(
      result => { if (current) setHealth(result); },
      () => { if (current) setError("无法检查逐页文本，请重试。"); }
    );
    return () => { current = false; };
  }, [bookId, attempt]);

  async function repair() {
    setBusy(true);
    setError("");
    try {
      const result = await api.repairText(bookId);
      const [prelude, threads, status] = await Promise.all([
        api.getPrelude(bookId), api.listThreads(bookId), api.textHealth(bookId),
      ]);
      if (useReaderStore.getState().activeBookId !== bookId) return;
      useReaderStore.setState({ prelude, threads, pendingJump: null });
      setHealth(status);
      if (status.status === "ok" && !status.source_error) {
        setReport(`已修复 ${result.pages} 页 · 核验导读 ${result.prelude} 条、问答 ${result.qa} 条 · 未核实 ${result.unverified} 条`);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "修复失败，请重新检查。");
    } finally {
      setBusy(false);
    }
  }

  const warning = blocked || failure ? <p role="alert" className="px-4 py-2 text-xs text-[var(--accent-vermilion)]">
    {blocked ? "原进度文件无法读取，已暂停保存页码。仍可阅读和记笔记，请检查同步或备份后重开本书。" : failure}
  </p> : null;
  if (!report && !error && (!health || (health.status === "ok" && !health.source_error))) return warning;
  return (
    <>{warning}<section aria-label="逐页文本检查" className="flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-xs border-b"
      style={{ background: "var(--accent-gold-soft)", borderColor: "var(--border-hairline)" }}>
      <div role="status" className="space-y-1">
        <strong>{report || (busy ? "正在提取文本、坐标并核验引文…" : health?.detail)}</strong>
        {!report && <p>{error || health?.source_error ||
          "仅从原始 PDF 重建逐页文本与坐标，保留导读、对话和批注。"}</p>}
      </div>
      {report ? (
        <button onClick={() => setReport("")} aria-label="关闭修复结果">×</button>
      ) : (
        <div className="flex gap-2">
          <button disabled={busy} onClick={() => setAttempt(n => n + 1)}
            className="cursor-pointer px-2">重新检查</button>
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
