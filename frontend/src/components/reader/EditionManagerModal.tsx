import { CheckCircle2, FolderOpen, GitCompareArrows, Loader2, Pause, Play, Plus, RefreshCw, ScanText, Trash2, Upload, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api, localFileImport } from "../../api/client";
import { useReaderStore } from "../../store/readerStore";
import { refreshMissing } from "./usePageOcr";
import type {
  AlignEditionResponse,
  EditionSummary,
  OcrAction,
  OcrEngine,
  OcrEngines,
  OcrJob,
} from "../../types/bookpack";

type OcrDraft = {
  engine: OcrEngine;
  language: string;
  startPage: string;
  endPage: string;
  autoAlign: boolean;
};

function defaultOcrDraft(engines: OcrEngines | null, edLang: string): OcrDraft {
  if (engines?.vision?.includes("auto")) {
    return { engine: "vision", language: "auto", startPage: "", endPage: "", autoAlign: true };
  }
  const tess = engines?.tesseract ?? [];
  const prefix = (edLang || "").toLowerCase().split("-")[0];
  const want =
    prefix === "de" ? "deu" : prefix === "fr" ? "fra" : prefix === "zh" ? "chi_sim" : "eng";
  const picked =
    tess.find((l) => l === want) ||
    tess.find((l) => l.startsWith(want)) ||
    tess[0] ||
    "eng";
  return { engine: "tesseract", language: picked, startPage: "", endPage: "", autoAlign: true };
}

const ALIGN_BADGE: Record<
  EditionSummary["alignment_status"],
  { text: string; colorVar: string; softVar: string }
> = {
  ready: {
    text: "已对齐",
    colorVar: "var(--accent-gold)",
    softVar: "var(--accent-gold-soft)",
  },
  stale: {
    text: "需重对齐",
    colorVar: "var(--accent-vermilion)",
    softVar: "var(--accent-vermilion-soft)",
  },
  none: {
    text: "未对齐",
    colorVar: "var(--text-muted)",
    softVar: "var(--bg-surface)",
  },
};

function guessEditionMeta(filenameOrPath: string): { label: string; shortLabel: string; language: string } {
  const stem = filenameOrPath
    .split(/[/\\]/)
    .pop()
    ?.replace(/\.(pdf|epub|md|markdown)$/i, "")
    .trim() ?? "";
  const lower = stem.toLowerCase();
  if (/deutsch|german|\bde\b|德文|德语/.test(lower)) {
    return { label: stem.slice(0, 60) || "德文原版", shortLabel: "DE", language: "de" };
  }
  if (/english|oup|cambridge|transcendental|\ben\b|英文/.test(lower)) {
    return { label: stem.slice(0, 60) || "英文原版", shortLabel: "EN", language: "en" };
  }
  if (/français|french|\bfr\b|法文|法语/.test(lower)) {
    return { label: stem.slice(0, 60) || "法文原版", shortLabel: "FR", language: "fr" };
  }
  if (/[\u4e00-\u9fff]/.test(stem)) {
    return { label: stem.slice(0, 60), shortLabel: "ZH", language: "zh" };
  }
  return { label: stem.slice(0, 60) || "对照版本", shortLabel: "EN", language: "en" };
}

export function EditionManagerModal({
  open,
  bookId,
  onClose,
}: {
  open: boolean;
  bookId: string;
  onClose: () => void;
}) {
  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const manifest = useReaderStore((s) => s.manifest);
  const editions = useReaderStore((s) => s.editions);
  const activeEditionId = useReaderStore((s) => s.activeEditionId);
  const compareEditionId = useReaderStore((s) => s.compareEditionId);
  const {
    refreshEditions,
    setActiveEdition,
    setCompareEdition,
    bumpParallelRevision,
    bumpContentRevision,
    replaceSourceFile,
  } = useReaderStore.getState();

  const [sourceMode, setSourceMode] = useState<"path" | "upload">("path");
  const [localPath, setLocalPath] = useState("");
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [label, setLabel] = useState("");
  const [shortLabel, setShortLabel] = useState("EN");
  const [language, setLanguage] = useState("en");
  const [translator, setTranslator] = useState("");
  const [year, setYear] = useState("");
  const [autoAlign, setAutoAlign] = useState(true);

  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [uploadProgress, setUploadProgress] = useState<number>(0);
  const [errorMsg, setErrorMsg] = useState("");
  const [noticeMsg, setNoticeMsg] = useState("");
  const [lastAlignResult, setLastAlignResult] = useState<AlignEditionResponse | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);

  const [ocrEngines, setOcrEngines] = useState<OcrEngines | null>(null);
  const [ocrJobs, setOcrJobs] = useState<Record<string, OcrJob | null>>({});
  const [ocrDrafts, setOcrDrafts] = useState<Record<string, OcrDraft>>({});
  const prevRunningRef = useRef<Set<string>>(new Set());
  const ocrReqSeqRef = useRef(0);
  const replaceInputRef = useRef<HTMLInputElement | null>(null);
  const replaceTargetRef = useRef<string | null>(null);
  const overlayInputRef = useRef<HTMLInputElement | null>(null);
  const overlayTargetRef = useRef<string | null>(null);
  const [overlayFormEdition, setOverlayFormEdition] = useState<string | null>(null);
  const [overlayPath, setOverlayPath] = useState("");
  const [overlayIgnorePageMarkers, setOverlayIgnorePageMarkers] = useState(false);

  const handleAttachOverlayPath = async (editionId: string) => {
    const clean = overlayPath.trim();
    if (!clean) return;
    setBusyAction(`overlay:${editionId}`);
    setErrorMsg("");
    setNoticeMsg("");
    try {
      const info = await api.attachReflowOverlay(bookId, clean, editionId, overlayIgnorePageMarkers);
      setOverlayFormEdition(null);
      setOverlayPath("");
      setOverlayIgnorePageMarkers(false);
      await refreshEditions(bookId);
      bumpContentRevision();
      bumpParallelRevision();
      setNoticeMsg(
        `已为版本「${editionId}」绑定精排 Markdown（${info.filename}，${info.page_mapped ? "已按页标映射原 PDF 页码" : `虚拟 ${info.page_count} 页`}）。`
      );
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "绑定精排 Markdown 失败");
    } finally {
      setBusyAction(null);
    }
  };

  const handleUploadOverlayFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    const targetId = overlayTargetRef.current;
    e.target.value = "";
    overlayTargetRef.current = null;
    if (!file || !targetId) return;
    setBusyAction(`overlay:${targetId}`);
    setErrorMsg("");
    setNoticeMsg("");
    try {
      const info = await api.uploadReflowOverlay(bookId, file, targetId, overlayIgnorePageMarkers);
      setOverlayFormEdition(null);
      setOverlayPath("");
      setOverlayIgnorePageMarkers(false);
      await refreshEditions(bookId);
      bumpContentRevision();
      bumpParallelRevision();
      setNoticeMsg(
        `已为版本「${targetId}」上传并绑定精排 Markdown（${info.filename}，${info.page_mapped ? "已按页标映射原 PDF 页码" : `虚拟 ${info.page_count} 页`}）。`
      );
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "上传精排 Markdown 失败");
    } finally {
      setBusyAction(null);
    }
  };

  const handleRefreshOverlay = async (editionId: string) => {
    setBusyAction(`overlay-refresh:${editionId}`);
    setErrorMsg("");
    setNoticeMsg("");
    try {
      const info = await api.refreshReflowOverlay(bookId, editionId);
      await refreshEditions(bookId);
      bumpContentRevision();
      bumpParallelRevision();
      setNoticeMsg(`已同步最新精排 Markdown（${info.filename}）。`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "同步精排 Markdown 失败");
    } finally {
      setBusyAction(null);
    }
  };

  const handleDetachOverlay = async (editionId: string) => {
    setBusyAction(`overlay-del:${editionId}`);
    setErrorMsg("");
    setNoticeMsg("");
    try {
      await api.detachReflowOverlay(bookId, editionId);
      await refreshEditions(bookId);
      bumpContentRevision();
      bumpParallelRevision();
      setNoticeMsg(`已解绑版本「${editionId}」的精排 Markdown，恢复原生 PDF 重排。`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "解绑精排 Markdown 失败");
    } finally {
      setBusyAction(null);
    }
  };

  const handleReplaceEditionFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    const targetId = replaceTargetRef.current;
    e.target.value = "";
    replaceTargetRef.current = null;
    if (!file || !targetId) return;
    setBusyAction(`replace:${targetId}`);
    setErrorMsg("");
    setNoticeMsg("");
    setUploadProgress(0);
    try {
      const res = await replaceSourceFile(bookId, file, targetId, setUploadProgress);
      await refreshEditions(bookId);
      const pagePart = res.old_pages !== res.pages ? `${res.old_pages} → ${res.pages} 页` : `${res.pages} 页`;
      setNoticeMsg(`已替换版本「${targetId}」为新版（${pagePart}），已保留导读、批注与问答。`);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "替换新版原件失败");
    } finally {
      setBusyAction(null);
      setUploadProgress(0);
    }
  };

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (open) {
      if (!dialog.open) dialog.showModal();
      void refreshEditions(bookId);
      void api.ocrEngines().then(setOcrEngines).catch(() => setOcrEngines({}));
    } else if (dialog.open) {
      dialog.close();
    }
  }, [open, bookId, refreshEditions]);

  useEffect(() => {
    if (!open) return;
    const scanEditions = editions.filter(
      (ed) => !ed.is_primary && (!ed.has_text_layer || (ed.textless_count ?? 0) > 0)
    );
    if (!scanEditions.length) return;
    let cancelled = false;
    const seq = ++ocrReqSeqRef.current;
    void Promise.all(
      scanEditions.map(async (ed) => {
        try {
          const job = await api.ocrJob(bookId, ed.edition_id);
          return [ed.edition_id, job] as const;
        } catch {
          return [ed.edition_id, undefined] as const;
        }
      })
    ).then((pairs) => {
      if (cancelled || ocrReqSeqRef.current !== seq) return;
      setOcrJobs((prev) => {
        const next = { ...prev };
        for (const [eid, job] of pairs) {
          if (job === undefined) continue;
          const existing = prev[eid];
          // Do not clobber a newer running job snapshot from POST with a stale GET null.
          if (existing && (existing.state === "running" || existing.align_status === "running") && !job) {
            continue;
          }
          next[eid] = job;
        }
        return next;
      });
    });
    return () => {
      cancelled = true;
    };
  }, [open, bookId, editions]);

  const runningIdsKey = Object.entries(ocrJobs)
    .filter(([, j]) => j && (j.state === "running" || j.align_status === "running"))
    .map(([eid]) => eid)
    .sort()
    .join(",");

  useEffect(() => {
    if (!open) return;
    const runningIds = runningIdsKey ? runningIdsKey.split(",") : [];
    for (const eid of runningIds) prevRunningRef.current.add(eid);
    if (!runningIds.length) return;

    let cancelled = false;
    let timer: number | undefined;

    const step = async () => {
      const seq = ++ocrReqSeqRef.current;
      const pairs = await Promise.all(
        runningIds.map(async (eid) => {
          try {
            const job = await api.ocrJob(bookId, eid);
            return { eid, ok: true as const, job };
          } catch {
            return { eid, ok: false as const, job: null };
          }
        })
      );
      if (cancelled || ocrReqSeqRef.current !== seq) return;
      if (useReaderStore.getState().activeBookId !== bookId) return;

      const finishedJobs: Array<{ eid: string; job: OcrJob }> = [];
      let hadTransientErr = false;

      for (const { eid, ok, job } of pairs) {
        if (!ok) {
          hadTransientErr = true;
          continue;
        }
        if (job && (job.state === "running" || job.align_status === "running")) {
          prevRunningRef.current.add(eid);
        } else if (job && job.state === "finished" && prevRunningRef.current.has(eid)) {
          prevRunningRef.current.delete(eid);
          finishedJobs.push({ eid, job });
        }
      }

      setOcrJobs((prev) => {
        const next = { ...prev };
        for (const { eid, ok, job } of pairs) {
          if (ok) next[eid] = job;
        }
        return next;
      });

      if (hadTransientErr) {
        setNoticeMsg((prev) => prev || "OCR 进度轮询暂遇波动，正在自动重试…");
      }

      if (finishedJobs.length > 0) {
        for (const { eid, job } of finishedJobs) {
          refreshMissing(bookId, eid);
          if (job.align_status === "done") {
            if (useReaderStore.getState().activeEditionId === "primary") {
              setCompareEdition(eid);
            }
            const links = (job.align_summary?.link_count as number | undefined) ?? 0;
            setNoticeMsg(
              `已完成版本 ${eid} 本地 OCR 识别与自动对齐（共 ${links} 条段落映射）。`
            );
          } else if (job.align_status === "error") {
            setErrorMsg(
              `OCR 识别已完成，但自动对齐未完成：${job.align_error || "请检查已识别页后手动对齐。"}`
            );
          }
        }
        bumpContentRevision();
        bumpParallelRevision();
        void refreshEditions(bookId);
      }

      if (!cancelled && finishedJobs.length < runningIds.length) {
        timer = window.setTimeout(() => void step(), hadTransientErr ? 2500 : 1000);
      }
    };

    timer = window.setTimeout(() => void step(), 900);
    return () => {
      cancelled = true;
      if (timer !== undefined) window.clearTimeout(timer);
    };
  }, [open, bookId, runningIdsKey, refreshEditions, bumpParallelRevision, bumpContentRevision, setCompareEdition]);

  if (!open) return null;

  const resetForm = () => {
    setLocalPath("");
    setSelectedFile(null);
    setLabel("");
    setShortLabel("EN");
    setLanguage("en");
    setTranslator("");
    setYear("");
    if (fileInputRef.current) fileInputRef.current.value = "";
  };

  const applyGuessIfBlank = (raw: string) => {
    const guess = guessEditionMeta(raw);
    if (!label.trim()) setLabel(guess.label);
    if (!shortLabel.trim() || shortLabel === "EN") setShortLabel(guess.shortLabel);
    setLanguage(guess.language);
  };

  const runAlign = async (editionId: string) => {
    setBusyAction(`align:${editionId}`);
    setErrorMsg("");
    setNoticeMsg("");
    try {
      const res = await api.alignEdition(bookId, editionId);
      setLastAlignResult(res);
      await refreshEditions(bookId);
      bumpParallelRevision();
      if (res.strategy === "scan_only_pending_ocr") {
        setNoticeMsg(
          `版本 ${editionId} 暂为纯扫描 PDF（无可用文字层），可在下方该版本卡片点击「开始 OCR 并对齐」。`
        );
      } else {
        setCompareEdition(editionId);
        setNoticeMsg(
          `已完成对齐（高置信 ${res.stats.high_confidence_count} · 中置信 ${res.stats.medium_confidence_count} · 低置信 ${res.stats.low_confidence_count} · 章节 ${res.stats.chapter_count}）`
        );
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "自动对齐失败");
    } finally {
      setBusyAction(null);
    }
  };

  const handleAttach = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busyAction) return;
    const cleanLabel = label.trim();
    const cleanShort = shortLabel.trim();
    if (!cleanLabel || !cleanShort) {
      setErrorMsg("请填写版本名称与短标签（例如 EN 或 DE）。");
      return;
    }
    const parsedYear = year.trim() ? Number(year.trim()) : undefined;
    if (parsedYear !== undefined && (!Number.isInteger(parsedYear) || parsedYear < 1000 || parsedYear > 2100)) {
      setErrorMsg("出版年份格式不正确。");
      return;
    }

    setBusyAction("attach");
    setErrorMsg("");
    setNoticeMsg("");
    setUploadProgress(0);

    try {
      let attached: { edition: EditionSummary };
      if (sourceMode === "upload") {
        if (!selectedFile) {
          setErrorMsg("请先选择需要挂载的 PDF 或 EPUB 文件。");
          setBusyAction(null);
          return;
        }
        attached = await api.uploadEdition(
          bookId,
          selectedFile,
          {
            label: cleanLabel,
            short_label: cleanShort,
            language: language.trim() || undefined,
            translator: translator.trim() || undefined,
            year: parsedYear,
          },
          setUploadProgress
        );
      } else {
        if (!localPath.trim()) {
          setErrorMsg("请输入版本文件的本机绝对路径。");
          setBusyAction(null);
          return;
        }
        attached = await api.attachEdition(bookId, {
          path: localPath.trim(),
          label: cleanLabel,
          short_label: cleanShort,
          language: language.trim() || undefined,
          translator: translator.trim() || undefined,
          year: parsedYear,
        });
      }

      await refreshEditions(bookId);
      resetForm();
      if (autoAlign) {
        await runAlign(attached.edition.edition_id);
      } else {
        setNoticeMsg(`已挂载版本「${attached.edition.label}」（${attached.edition.short_label}）。`);
        setBusyAction(null);
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "挂载对照版本失败");
      setBusyAction(null);
    }
  };

  const handleOcrAction = async (ed: EditionSummary, action: OcrAction) => {
    const draft = ocrDrafts[ed.edition_id] ?? defaultOcrDraft(ocrEngines, ed.language);
    let startPage: number | undefined;
    let endPage: number | undefined;
    if (action === "start") {
      if (draft.startPage.trim()) {
        const n = Number(draft.startPage.trim());
        if (!Number.isInteger(n) || n < 1 || n > ed.page_count) {
          setErrorMsg(`「${ed.short_label}」OCR 起始页码无效（应在 1–${ed.page_count} 之间）。`);
          return;
        }
        startPage = n;
      }
      if (draft.endPage.trim()) {
        const n = Number(draft.endPage.trim());
        if (!Number.isInteger(n) || n < 1 || n > ed.page_count) {
          setErrorMsg(`「${ed.short_label}」OCR 结束页码无效（应在 1–${ed.page_count} 之间）。`);
          return;
        }
        endPage = n;
      }
      if (startPage !== undefined && endPage !== undefined && startPage > endPage) {
        setErrorMsg("OCR 起始页不能大于结束页。");
        return;
      }
    }

    setBusyAction(`ocr:${ed.edition_id}:${action}`);
    setErrorMsg("");
    setNoticeMsg("");
    try {
      const prevJob = ocrJobs[ed.edition_id];
      const next = await api.changeOcrJob(
        bookId,
        action,
        prevJob?.id,
        action === "start" || action === "retry" ? draft.engine : undefined,
        action === "start" || action === "retry" ? draft.language : undefined,
        {
          edition_id: ed.edition_id,
          start_page: startPage,
          end_page: endPage,
          auto_align: draft.autoAlign,
        }
      );
      ocrReqSeqRef.current += 1;
      if (next.state === "running") {
        prevRunningRef.current.add(ed.edition_id);
      }
      setOcrJobs((prev) => ({ ...prev, [ed.edition_id]: next }));
      if (next.state === "finished") {
        refreshMissing(bookId, ed.edition_id);
        bumpContentRevision();
        if (next.align_status === "done") {
          await refreshEditions(bookId);
          bumpParallelRevision();
          if (useReaderStore.getState().activeEditionId === "primary") {
            setCompareEdition(ed.edition_id);
          }
          setNoticeMsg(`已完成「${ed.short_label}」本地 OCR 与自动对齐。`);
        }
      }
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "启动本地 OCR 任务失败");
    } finally {
      setBusyAction(null);
    }
  };

  const handleDelete = async (editionId: string) => {
    setBusyAction(`delete:${editionId}`);
    setErrorMsg("");
    setNoticeMsg("");
    try {
      const storeSnapshot = useReaderStore.getState();
      if (storeSnapshot.activeEditionId === editionId) {
        const switched = await setActiveEdition("primary", storeSnapshot.lastPrimaryPage);
        if (!switched) {
          setErrorMsg("切换回主版本时被中断，已取消删除。");
          return;
        }
      }
      await api.deleteEdition(bookId, editionId);
      setConfirmDeleteId(null);
      await refreshEditions(bookId);
      bumpParallelRevision();
      setNoticeMsg("已移除该挂载版本（原始本地文件未被修改）。");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "删除版本失败");
    } finally {
      setBusyAction(null);
    }
  };

  const handleSwitchActive = async (editionId: string) => {
    setBusyAction(`switch:${editionId}`);
    setErrorMsg("");
    try {
      await setActiveEdition(editionId);
      onClose();
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "切换主读版本失败");
    } finally {
      setBusyAction(null);
    }
  };

  return (
    <dialog
      ref={dialogRef}
      aria-label="多语言版本管理"
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      onClick={(e) => {
        if (e.target === dialogRef.current) onClose();
      }}
      className="m-auto w-[min(740px,calc(100vw-24px))] max-h-[88dvh] overflow-y-auto border p-5 rounded-[4px] shadow-xl backdrop:bg-black/45"
      style={{
        backgroundColor: "var(--bg-elevated)",
        color: "var(--text-primary)",
        borderColor: "var(--border-heavy)",
      }}
    >
      <div className="flex items-start justify-between gap-3 border-b pb-3 mb-4" style={{ borderColor: "var(--border-hairline)" }}>
        <div>
          <h2 className="font-editorial text-base font-semibold">多语言真实版本对照管理</h2>
          <p className="text-xs mt-0.5" style={{ color: "var(--text-secondary)" }}>
            将《{manifest?.title}》的英文原著、德文批判版或其他译本挂载到同一书包，在重排视图中按需展开逐段对照。
          </p>
        </div>
        <button
          type="button"
          aria-label="关闭版本管理"
          onClick={onClose}
          className="p-1.5 border rounded-[2px] cursor-pointer"
          style={{ borderColor: "var(--border-hairline)" }}
        >
          <X size={14} />
        </button>
      </div>

      {errorMsg ? (
        <div
          role="alert"
          className="mb-3 border px-3 py-2 text-xs rounded-[2px]"
          style={{
            borderColor: "var(--accent-vermilion)",
            backgroundColor: "var(--accent-vermilion-soft)",
            color: "var(--accent-vermilion)",
          }}
        >
          {errorMsg}
        </div>
      ) : null}

      {noticeMsg ? (
        <div
          role="status"
          className="mb-3 border px-3 py-2 text-xs rounded-[2px] flex items-center gap-2"
          style={{
            borderColor: "var(--accent-gold)",
            backgroundColor: "var(--accent-gold-soft)",
            color: "var(--text-primary)",
          }}
        >
          <CheckCircle2 size={14} style={{ color: "var(--accent-gold)" }} />
          <span>{noticeMsg}</span>
        </div>
      ) : null}

      {/* 已挂载版本清单 */}
      <section className="space-y-2 mb-5">
        <div className="text-xs font-medium" style={{ color: "var(--text-secondary)" }}>
          已挂载版本（{editions.length}）
        </div>
        <div className="space-y-2">
          {editions.map((ed) => {
            const isActive = ed.edition_id === activeEditionId;
            const isCompare = ed.edition_id === compareEditionId;
            const badge = ALIGN_BADGE[ed.alignment_status];
            const canCompare =
              ed.edition_id !== activeEditionId &&
              (activeEditionId === "primary" || ed.edition_id === "primary");
            const needsOcr = !ed.is_primary && (!ed.has_text_layer || (ed.textless_count ?? 0) > 0);
            const ocrCount = ed.ocr_page_count ?? 0;
            const job = ocrJobs[ed.edition_id] ?? null;
            const draft = ocrDrafts[ed.edition_id] ?? defaultOcrDraft(ocrEngines, ed.language);
            const engineList = (Object.keys(ocrEngines ?? {}) as OcrEngine[]).filter(
              (k) => (ocrEngines?.[k]?.length ?? 0) > 0
            );
            const langsForEngine = ocrEngines?.[draft.engine] ?? [];
            const failedCount = job ? Object.keys(job.failed ?? {}).length : 0;
            const pct = job && job.total > 0 ? Math.min(100, Math.round((job.cursor / job.total) * 100)) : 0;

            return (
              <div
                key={ed.edition_id}
                data-edition-row={ed.edition_id}
                className="border p-3 rounded-[3px] space-y-2.5 text-xs"
                style={{
                  borderColor: isActive ? "var(--accent-gold)" : "var(--border-hairline)",
                  backgroundColor: isActive ? "var(--bg-canvas)" : "var(--bg-surface)",
                }}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="min-w-0 flex-1 space-y-1">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span
                      className="font-index px-1.5 py-0.5 text-[10.5px] font-semibold border rounded-[2px]"
                      style={{
                        borderColor: "var(--border-heavy)",
                        backgroundColor: "var(--bg-elevated)",
                      }}
                    >
                      {ed.short_label}
                    </span>
                    <span className="font-medium truncate">{ed.label}</span>
                    {ed.is_primary ? (
                      <span
                        className="px-1.5 py-0.5 text-[10px] rounded-[2px] border"
                        style={{
                          borderColor: "var(--border-hairline)",
                          color: "var(--text-secondary)",
                        }}
                      >
                        主本 · 对齐中心
                      </span>
                    ) : (
                      <span
                        className="px-1.5 py-0.5 text-[10px] rounded-[2px]"
                        style={{
                          color: badge.colorVar,
                          backgroundColor: badge.softVar,
                        }}
                      >
                        {badge.text}
                      </span>
                    )}
                    {isActive ? (
                      <span
                        className="px-1.5 py-0.5 text-[10px] rounded-[2px] font-medium"
                        style={{
                          backgroundColor: "var(--accent-gold-soft)",
                          color: "var(--accent-gold)",
                        }}
                      >
                        当前主读
                      </span>
                    ) : null}
                    {isCompare ? (
                      <span
                        className="px-1.5 py-0.5 text-[10px] rounded-[2px]"
                        style={{
                          backgroundColor: "var(--accent-slate-soft)",
                          color: "var(--accent-slate)",
                        }}
                      >
                        当前对照
                      </span>
                    ) : null}
                  </div>
                  <div className="text-[11px] font-index flex flex-wrap gap-3" style={{ color: "var(--text-muted)" }}>
                    <span>语言：{ed.language}</span>
                    <span>格式：{ed.source_type.toUpperCase()}</span>
                    <span>{ed.page_count} 页</span>
                    <span>{ed.segment_count} 逻辑段</span>
                    {needsOcr ? (
                      <span>
                        OCR：{ocrCount}/{ed.page_count} 页
                      </span>
                    ) : null}
                    {ed.translator ? <span>译者：{ed.translator}</span> : null}
                    {ed.year ? <span>年份：{ed.year}</span> : null}
                    {ed.has_reflow_overlay ? (
                      <span
                        className="px-1.5 py-0.5 text-[10px] rounded-[2px]"
                        style={{
                          backgroundColor: "var(--accent-gold-soft)",
                          color: "var(--accent-gold)",
                        }}
                      >
                        精排 .md：{ed.reflow_overlay_name || "已绑定"}
                      </span>
                    ) : null}
                    {!ed.source_exists ? (
                      <span style={{ color: "var(--accent-vermilion)" }}>原件路径不可达</span>
                    ) : null}
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-1.5 shrink-0">
                  {!ed.is_primary ? (
                    <button
                      type="button"
                      disabled={!!busyAction || job?.state === "running"}
                      onClick={() => void runAlign(ed.edition_id)}
                      className="inline-flex items-center gap-1 border px-2 py-1 rounded-[2px] cursor-pointer disabled:opacity-50"
                      style={{
                        borderColor: "var(--border-hairline)",
                        backgroundColor: "var(--bg-elevated)",
                      }}
                    >
                      {busyAction === `align:${ed.edition_id}` ? (
                        <Loader2 size={12} className="animate-spin" />
                      ) : (
                        <RefreshCw size={12} />
                      )}
                      {ed.alignment_status === "none" ? "开始对齐" : "重新对齐"}
                    </button>
                  ) : null}

                  {canCompare && !isCompare ? (
                    <button
                      type="button"
                      disabled={!!busyAction}
                      onClick={() => {
                        setCompareEdition(ed.edition_id);
                        setNoticeMsg(`已将对照版本切换为「${ed.short_label}」。`);
                      }}
                      className="inline-flex items-center gap-1 border px-2 py-1 rounded-[2px] cursor-pointer"
                      style={{
                        borderColor: "var(--border-hairline)",
                        backgroundColor: "var(--bg-elevated)",
                      }}
                    >
                      <GitCompareArrows size={12} />
                      设为对照
                    </button>
                  ) : null}

                  {!isActive ? (
                    <button
                      type="button"
                      disabled={!!busyAction}
                      onClick={() => void handleSwitchActive(ed.edition_id)}
                      className="border px-2 py-1 rounded-[2px] cursor-pointer"
                      style={{
                        borderColor: "var(--border-heavy)",
                        backgroundColor: "var(--bg-elevated)",
                      }}
                    >
                      切为主读
                    </button>
                  ) : null}

                  {localFileImport ? (
                    <button
                      type="button"
                      disabled={!!busyAction || job?.state === "running"}
                      onClick={() => {
                        replaceTargetRef.current = ed.edition_id;
                        replaceInputRef.current?.click();
                      }}
                      className="inline-flex items-center gap-1 border px-2 py-1 rounded-[2px] cursor-pointer disabled:opacity-40"
                      style={{
                        borderColor: "var(--border-hairline)",
                        backgroundColor: "var(--bg-elevated)",
                      }}
                    >
                      {busyAction === `replace:${ed.edition_id}` ? (
                        <Loader2 size={11} className="animate-spin" />
                      ) : (
                        <Upload size={11} />
                      )}
                      {busyAction === `replace:${ed.edition_id}`
                        ? uploadProgress < 100 ? `上传 ${uploadProgress}%` : "更新中…"
                        : "替换新版"}
                    </button>
                  ) : null}

                  {ed.source_type === "pdf" ? (
                    ed.has_reflow_overlay ? (
                      <>
                        <button
                          type="button"
                          disabled={!!busyAction}
                          onClick={() => void handleRefreshOverlay(ed.edition_id)}
                          className="inline-flex items-center gap-1 border px-2 py-1 rounded-[2px] cursor-pointer disabled:opacity-40"
                          style={{
                            borderColor: "var(--accent-gold)",
                            backgroundColor: "var(--bg-elevated)",
                            color: "var(--accent-gold)",
                          }}
                        >
                          同步 .md
                        </button>
                        <button
                          type="button"
                          disabled={!!busyAction}
                          onClick={() => void handleDetachOverlay(ed.edition_id)}
                          className="border px-2 py-1 rounded-[2px] cursor-pointer disabled:opacity-40"
                          style={{
                            borderColor: "var(--border-hairline)",
                            backgroundColor: "var(--bg-elevated)",
                            color: "var(--text-secondary)",
                          }}
                        >
                          解绑
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        disabled={!!busyAction}
                        onClick={() => {
                          setOverlayIgnorePageMarkers(false);
                          setOverlayFormEdition((cur) => (cur === ed.edition_id ? null : ed.edition_id));
                        }}
                        className="border px-2 py-1 rounded-[2px] cursor-pointer disabled:opacity-40"
                        style={{
                          borderColor: "var(--border-hairline)",
                          backgroundColor: "var(--bg-elevated)",
                          color: "var(--accent-gold)",
                        }}
                      >
                        绑定精排 .md
                      </button>
                    )
                  ) : null}

                  {!ed.is_primary ? (
                    confirmDeleteId === ed.edition_id ? (
                      <div className="inline-flex items-center gap-1">
                        <button
                          type="button"
                          disabled={!!busyAction}
                          onClick={() => void handleDelete(ed.edition_id)}
                          className="border px-2 py-1 rounded-[2px] cursor-pointer"
                          style={{
                            borderColor: "var(--accent-vermilion)",
                            backgroundColor: "var(--accent-vermilion)",
                            color: "var(--bg-canvas)",
                          }}
                        >
                          确认移除
                        </button>
                        <button
                          type="button"
                          onClick={() => setConfirmDeleteId(null)}
                          className="border px-1.5 py-1 rounded-[2px] cursor-pointer"
                          style={{ borderColor: "var(--border-hairline)" }}
                        >
                          取消
                        </button>
                      </div>
                    ) : (
                      <button
                        type="button"
                        aria-label={`移除版本 ${ed.short_label}`}
                        disabled={!!busyAction || job?.state === "running"}
                        onClick={() => setConfirmDeleteId(ed.edition_id)}
                        className="p-1.5 border rounded-[2px] cursor-pointer disabled:opacity-40"
                        style={{
                          borderColor: "var(--border-hairline)",
                          color: "var(--text-secondary)",
                        }}
                      >
                        <Trash2 size={12} />
                      </button>
                    )
                  ) : null}
                </div>
                </div>

                {needsOcr ? (
                  <div
                    data-edition-ocr-panel={ed.edition_id}
                    className="border-t pt-2.5 space-y-2 text-[11px]"
                    style={{ borderColor: "var(--border-hairline)" }}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="inline-flex items-center gap-1.5" style={{ color: "var(--text-secondary)" }}>
                        <ScanText size={12} style={{ color: "var(--accent-gold)" }} />
                        <span>
                          {ocrCount >= ed.page_count && ed.page_count > 0
                            ? `扫描 PDF 本地 OCR 已就绪（${ocrCount}/${ed.page_count} 页）`
                            : ocrCount > 0
                              ? `扫描 PDF · 已识别 ${ocrCount}/${ed.page_count} 页（可先按已识别页预对齐）`
                              : "纯扫描 PDF（无可用文字层），需本地 OCR 后自动对齐"}
                        </span>
                      </div>
                    </div>

                    {ocrEngines && !engineList.length ? (
                      <div style={{ color: "var(--accent-vermilion)" }}>
                        未检测到可用本地 OCR 引擎（macOS Vision 或 Tesseract），请先安装并重启星注。
                      </div>
                    ) : job && (job.state === "running" || job.state === "paused") ? (
                      <div className="space-y-1.5">
                        <div className="flex flex-wrap items-center justify-between gap-2 font-index">
                          <span style={{ color: "var(--text-primary)" }}>
                            {job.align_status === "running"
                              ? `识别完成（${job.cursor}/${job.total} 页），正在自动重建段落并对齐…`
                              : `${job.state === "running" ? "正在后台 OCR" : "OCR 已暂停"}：${job.cursor} / ${job.total} 页（${pct}%）`}
                            {job.skipped > 0 ? ` · 复用缓存 ${job.skipped}` : ""}
                            {failedCount > 0 ? ` · 失败 ${failedCount}` : ""}
                            {job.low.length > 0 ? ` · 低置信 ${job.low.length}` : ""}
                          </span>
                          <div className="flex items-center gap-1.5">
                            {job.state === "running" ? (
                              <button
                                type="button"
                                disabled={!!busyAction || job.align_status === "running"}
                                onClick={() => void handleOcrAction(ed, "pause")}
                                className="inline-flex items-center gap-1 border px-2 py-0.5 rounded-[2px] cursor-pointer disabled:opacity-40"
                                style={{
                                  borderColor: "var(--border-hairline)",
                                  backgroundColor: "var(--bg-elevated)",
                                }}
                              >
                                <Pause size={11} />
                                暂停
                              </button>
                            ) : (
                              <>
                                <button
                                  type="button"
                                  disabled={!!busyAction}
                                  onClick={() => void handleOcrAction(ed, "resume")}
                                  className="inline-flex items-center gap-1 border px-2 py-0.5 rounded-[2px] cursor-pointer"
                                  style={{
                                    borderColor: "var(--border-heavy)",
                                    backgroundColor: "var(--accent-gold)",
                                    color: "var(--bg-canvas)",
                                  }}
                                >
                                  <Play size={11} />
                                  继续 OCR
                                </button>
                                {ocrCount > 0 ? (
                                  <button
                                    type="button"
                                    disabled={!!busyAction}
                                    onClick={() => void runAlign(ed.edition_id)}
                                    className="inline-flex items-center gap-1 border px-2 py-0.5 rounded-[2px] cursor-pointer"
                                    style={{
                                      borderColor: "var(--border-hairline)",
                                      backgroundColor: "var(--bg-elevated)",
                                    }}
                                  >
                                    <RefreshCw size={11} />
                                    按已识别页预对齐
                                  </button>
                                ) : null}
                              </>
                            )}
                          </div>
                        </div>
                        <div
                          className="h-1.5 w-full overflow-hidden rounded-[2px]"
                          style={{ backgroundColor: "var(--border-hairline)" }}
                        >
                          <div
                            className="h-full transition-all duration-300"
                            style={{
                              width: `${pct}%`,
                              backgroundColor:
                                job.state === "paused" ? "var(--accent-vermilion)" : "var(--accent-gold)",
                            }}
                          />
                        </div>
                        {job.error ? (
                          <div style={{ color: "var(--accent-vermilion)" }}>{job.error}</div>
                        ) : null}
                      </div>
                    ) : (
                      <div className="flex flex-wrap items-center gap-2">
                        {engineList.length > 0 ? (
                          <select
                            aria-label={`OCR 引擎 ${ed.short_label}`}
                            value={draft.engine}
                            onChange={(e) => {
                              const eng = e.target.value as OcrEngine;
                              const nextLang = (ocrEngines?.[eng] ?? [])[0] ?? "auto";
                              setOcrDrafts((prev) => ({
                                ...prev,
                                [ed.edition_id]: { ...draft, engine: eng, language: nextLang },
                              }));
                            }}
                            className="border px-1.5 py-1 rounded-[2px]"
                            style={{
                              borderColor: "var(--border-hairline)",
                              backgroundColor: "var(--bg-elevated)",
                            }}
                          >
                            {engineList.map((eng) => (
                              <option key={eng} value={eng}>
                                {eng === "vision" ? "Apple Vision（免语言包）" : "Tesseract"}
                              </option>
                            ))}
                          </select>
                        ) : null}

                        {langsForEngine.length > 1 ? (
                          <select
                            aria-label={`OCR 语言 ${ed.short_label}`}
                            value={draft.language}
                            onChange={(e) =>
                              setOcrDrafts((prev) => ({
                                ...prev,
                                [ed.edition_id]: { ...draft, language: e.target.value },
                              }))
                            }
                            className="border px-1.5 py-1 rounded-[2px]"
                            style={{
                              borderColor: "var(--border-hairline)",
                              backgroundColor: "var(--bg-elevated)",
                            }}
                          >
                            {langsForEngine.map((langOpt) => (
                              <option key={langOpt} value={langOpt}>
                                {langOpt}
                              </option>
                            ))}
                          </select>
                        ) : null}

                        <div className="inline-flex items-center gap-1 font-index">
                          <span style={{ color: "var(--text-muted)" }}>页段</span>
                          <input
                            type="text"
                            inputMode="numeric"
                            aria-label={`OCR 起始页 ${ed.short_label}`}
                            value={draft.startPage}
                            onChange={(e) =>
                              setOcrDrafts((prev) => ({
                                ...prev,
                                [ed.edition_id]: { ...draft, startPage: e.target.value },
                              }))
                            }
                            placeholder="1"
                            className="w-12 border px-1.5 py-0.5 rounded-[2px] text-center"
                            style={{
                              borderColor: "var(--border-hairline)",
                              backgroundColor: "var(--bg-elevated)",
                            }}
                          />
                          <span>–</span>
                          <input
                            type="text"
                            inputMode="numeric"
                            aria-label={`OCR 结束页 ${ed.short_label}`}
                            value={draft.endPage}
                            onChange={(e) =>
                              setOcrDrafts((prev) => ({
                                ...prev,
                                [ed.edition_id]: { ...draft, endPage: e.target.value },
                              }))
                            }
                            placeholder={String(ed.page_count || 1)}
                            className="w-12 border px-1.5 py-0.5 rounded-[2px] text-center"
                            style={{
                              borderColor: "var(--border-hairline)",
                              backgroundColor: "var(--bg-elevated)",
                            }}
                          />
                        </div>

                        <label className="inline-flex items-center gap-1 cursor-pointer select-none">
                          <input
                            type="checkbox"
                            checked={draft.autoAlign}
                            onChange={(e) =>
                              setOcrDrafts((prev) => ({
                                ...prev,
                                [ed.edition_id]: { ...draft, autoAlign: e.target.checked },
                              }))
                            }
                          />
                          <span>完成后自动对齐</span>
                        </label>

                        <button
                          type="button"
                          disabled={!!busyAction || !ed.source_exists || !engineList.length}
                          onClick={() => void handleOcrAction(ed, "start")}
                          className="inline-flex items-center gap-1 border px-2 py-1 rounded-[2px] font-medium cursor-pointer disabled:opacity-40"
                          style={{
                            borderColor: "var(--border-heavy)",
                            backgroundColor: "var(--accent-gold)",
                            color: "var(--bg-canvas)",
                          }}
                        >
                          {busyAction === `ocr:${ed.edition_id}:start` ? (
                            <Loader2 size={11} className="animate-spin" />
                          ) : (
                            <ScanText size={11} />
                          )}
                          {ocrCount > 0 && ocrCount < ed.page_count
                            ? "补全剩余页并对齐"
                            : "开始 OCR 并对齐"}
                        </button>

                        {failedCount > 0 ? (
                          <button
                            type="button"
                            disabled={!!busyAction}
                            onClick={() => void handleOcrAction(ed, "retry")}
                            className="inline-flex items-center gap-1 border px-2 py-1 rounded-[2px] cursor-pointer"
                            style={{
                              borderColor: "var(--accent-vermilion)",
                              color: "var(--accent-vermilion)",
                              backgroundColor: "var(--accent-vermilion-soft)",
                            }}
                          >
                            重试失败页（{failedCount}）
                          </button>
                        ) : null}

                        {ocrCount > 0 ? (
                          <button
                            type="button"
                            disabled={!!busyAction}
                            onClick={() => void runAlign(ed.edition_id)}
                            className="inline-flex items-center gap-1 border px-2 py-1 rounded-[2px] cursor-pointer"
                            style={{
                              borderColor: "var(--border-hairline)",
                              backgroundColor: "var(--bg-elevated)",
                            }}
                          >
                            <RefreshCw size={11} />
                            按已识别页立即对齐
                          </button>
                        ) : null}
                      </div>
                    )}
                  </div>
                ) : null}
              </div>
            );
          })}
        </div>

        {lastAlignResult && lastAlignResult.stats.link_count > 0 ? (
          <div
            className="border px-3 py-2 text-[11px] font-index rounded-[2px]"
            style={{
              borderColor: "var(--border-hairline)",
              backgroundColor: "var(--bg-canvas)",
              color: "var(--text-secondary)",
            }}
          >
            最近对齐（{lastAlignResult.edition_id}）：共 {lastAlignResult.stats.link_count} 条段落映射
            {" · "}高置信 {lastAlignResult.stats.high_confidence_count}
            {" · "}中置信 {lastAlignResult.stats.medium_confidence_count}
            {" · "}低置信 {lastAlignResult.stats.low_confidence_count}
            {" · "}人工锁定 {lastAlignResult.stats.locked_count}
            {Object.keys(lastAlignResult.page_label_map).length > 0
              ? ` · 印刷页码映射 ${Object.keys(lastAlignResult.page_label_map).length} 页`
              : ""}
          </div>
        ) : null}
      </section>

      {/* 挂载新版本 */}
      <input
        ref={overlayInputRef}
        type="file"
        hidden
        accept=".md,.markdown,text/markdown,text/plain"
        aria-label="选择精排 Markdown 文件"
        onChange={(e) => void handleUploadOverlayFile(e)}
      />
      {overlayFormEdition ? (
        <div
          className="border rounded-[2px] p-3 text-xs space-y-2"
          style={{ borderColor: "var(--accent-gold)", backgroundColor: "var(--bg-surface)" }}
        >
          <div className="flex items-center justify-between gap-2">
            <strong className="font-medium">为「{overlayFormEdition}」绑定外部精排 Markdown</strong>
            <button
              type="button"
              onClick={() => {
                setOverlayFormEdition(null);
                setOverlayIgnorePageMarkers(false);
              }}
              className="text-[11px] cursor-pointer hover:underline"
              style={{ color: "var(--text-secondary)" }}
            >
              取消
            </button>
          </div>
          <p className="text-[11px]" style={{ color: "var(--text-secondary)" }}>
            支持译稿或 MinerU 清洗底稿；若包含 <code>&lt;!-- pdf-page N --&gt;</code> 页标将自动映射回原 PDF 页码，同时保留「核对原页」。
          </p>
          <label className="flex items-start gap-2 text-[11px] cursor-pointer select-none" style={{ color: "var(--text-secondary)" }}>
            <input
              type="checkbox"
              checked={overlayIgnorePageMarkers}
              onChange={(e) => setOverlayIgnorePageMarkers(e.target.checked)}
              className="mt-0.5 cursor-pointer"
            />
            <span>忽略 .md 页标，按虚拟页重排（当 .md 页标来自外文原刊、与当前 PDF 页数不一致时勾选）</span>
          </label>
          <div className="flex flex-wrap items-center gap-2">
            <input
              type="text"
              value={overlayPath}
              onChange={(e) => setOverlayPath(e.target.value)}
              placeholder="/Users/.../译文.md"
              className="flex-1 min-w-[180px] border px-2 py-1 rounded-[2px] font-index"
              style={{ borderColor: "var(--border-hairline)", backgroundColor: "var(--bg-canvas)" }}
            />
            <button
              type="button"
              disabled={!!busyAction || !overlayPath.trim()}
              onClick={() => void handleAttachOverlayPath(overlayFormEdition)}
              className="px-2.5 py-1 rounded-[2px] cursor-pointer disabled:opacity-40"
              style={{ backgroundColor: "var(--accent-gold)", color: "var(--bg-canvas)" }}
            >
              路径绑定
            </button>
            {localFileImport ? (
              <button
                type="button"
                disabled={!!busyAction}
                onClick={() => {
                  overlayTargetRef.current = overlayFormEdition;
                  overlayInputRef.current?.click();
                }}
                className="border px-2.5 py-1 rounded-[2px] cursor-pointer disabled:opacity-40"
                style={{ borderColor: "var(--border-hairline)", backgroundColor: "var(--bg-elevated)" }}
              >
                选择 .md 上传
              </button>
            ) : null}
          </div>
        </div>
      ) : null}
      <input
        ref={replaceInputRef}
        type="file"
        hidden
        accept=".pdf,.epub,.md,.markdown,application/pdf,application/epub+zip,text/markdown,text/plain"
        aria-label="选择新版版本文件"
        onChange={(e) => void handleReplaceEditionFile(e)}
      />
      <section className="border-t pt-4" style={{ borderColor: "var(--border-hairline)" }}>
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <h3 className="text-xs font-semibold flex items-center gap-1.5">
            <Plus size={13} />
            挂载新的平行版本（PDF / EPUB / Markdown）
          </h3>
          <div
            className="inline-flex border rounded-[2px] overflow-hidden text-[11px]"
            style={{ borderColor: "var(--border-hairline)" }}
          >
            <button
              type="button"
              onClick={() => setSourceMode("path")}
              className="inline-flex items-center gap-1 px-2.5 py-1 cursor-pointer"
              style={{
                backgroundColor: sourceMode === "path" ? "var(--border-heavy)" : "var(--bg-canvas)",
                color: sourceMode === "path" ? "var(--bg-canvas)" : "var(--text-secondary)",
              }}
            >
              <FolderOpen size={11} />
              本地路径
            </button>
            <button
              type="button"
              disabled={!localFileImport}
              onClick={() => setSourceMode("upload")}
              className="inline-flex items-center gap-1 px-2.5 py-1 cursor-pointer disabled:opacity-40"
              style={{
                backgroundColor: sourceMode === "upload" ? "var(--border-heavy)" : "var(--bg-canvas)",
                color: sourceMode === "upload" ? "var(--bg-canvas)" : "var(--text-secondary)",
              }}
            >
              <Upload size={11} />
              选择文件
            </button>
          </div>
        </div>
        <p className="mb-3 text-[11px]" style={{ color: "var(--text-secondary)" }}>
          常校订的译本建议用本地路径挂载，覆盖同名文件后可在阅读器一键同步。
        </p>

        <form onSubmit={handleAttach} className="space-y-3 text-xs">
          {sourceMode === "path" ? (
            <div>
              <label className="block mb-1 text-[11px]" style={{ color: "var(--text-secondary)" }}>
                本地版本路径（只读引用，不修改原文件）
              </label>
              <input
                type="text"
                aria-label="本地版本路径"
                value={localPath}
                onChange={(e) => {
                  setLocalPath(e.target.value);
                  if (e.target.value.trim().length > 4) applyGuessIfBlank(e.target.value);
                }}
                placeholder="/Users/.../Kant_EN_OUP.pdf"
                className="w-full border px-2.5 py-1.5 rounded-[2px] font-index"
                style={{
                  borderColor: "var(--border-hairline)",
                  backgroundColor: "var(--bg-canvas)",
                }}
              />
            </div>
          ) : (
            <div>
              <label className="block mb-1 text-[11px]" style={{ color: "var(--text-secondary)" }}>
                选择版本文件（.pdf / .epub / .md）
              </label>
              <input
                ref={fileInputRef}
                type="file"
                aria-label="选择版本文件"
                accept=".pdf,.epub,.md,.markdown,application/pdf,application/epub+zip,text/markdown,text/plain"
                onChange={(e) => {
                  const file = e.target.files?.[0] ?? null;
                  setSelectedFile(file);
                  if (file) applyGuessIfBlank(file.name);
                }}
                className="block w-full text-xs"
              />
              {busyAction === "attach" && uploadProgress > 0 ? (
                <div className="mt-1 text-[11px] font-index" style={{ color: "var(--text-secondary)" }}>
                  上传解析中：{uploadProgress}%
                </div>
              ) : null}
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-4 gap-2.5">
            <div className="sm:col-span-2">
              <label className="block mb-1 text-[11px]" style={{ color: "var(--text-secondary)" }}>
                版本名称
              </label>
              <input
                type="text"
                aria-label="版本名称"
                value={label}
                onChange={(e) => setLabel(e.target.value)}
                placeholder="例如：OUP 2015 英文原版"
                className="w-full border px-2.5 py-1.5 rounded-[2px]"
                style={{
                  borderColor: "var(--border-hairline)",
                  backgroundColor: "var(--bg-canvas)",
                }}
              />
            </div>
            <div>
              <label className="block mb-1 text-[11px]" style={{ color: "var(--text-secondary)" }}>
                短标签（4 字内）
              </label>
              <input
                type="text"
                aria-label="版本短标签"
                maxLength={12}
                value={shortLabel}
                onChange={(e) => setShortLabel(e.target.value)}
                placeholder="EN / DE"
                className="w-full border px-2.5 py-1.5 rounded-[2px] font-index"
                style={{
                  borderColor: "var(--border-hairline)",
                  backgroundColor: "var(--bg-canvas)",
                }}
              />
            </div>
            <div>
              <label className="block mb-1 text-[11px]" style={{ color: "var(--text-secondary)" }}>
                语言代码
              </label>
              <select
                aria-label="版本语言"
                value={language}
                onChange={(e) => setLanguage(e.target.value)}
                className="w-full border px-2 py-1.5 rounded-[2px]"
                style={{
                  borderColor: "var(--border-hairline)",
                  backgroundColor: "var(--bg-canvas)",
                }}
              >
                <option value="en">en（英文）</option>
                <option value="de">de（德文）</option>
                <option value="zh">zh（中文）</option>
                <option value="fr">fr（法文）</option>
                <option value="la">la（拉丁文）</option>
                <option value="grc">grc（古希腊文）</option>
              </select>
            </div>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5 items-end">
            <div>
              <label className="block mb-1 text-[11px]" style={{ color: "var(--text-secondary)" }}>
                译者 / 编者（可选）
              </label>
              <input
                type="text"
                aria-label="译者或编者"
                value={translator}
                onChange={(e) => setTranslator(e.target.value)}
                placeholder="可选"
                className="w-full border px-2.5 py-1.5 rounded-[2px]"
                style={{
                  borderColor: "var(--border-hairline)",
                  backgroundColor: "var(--bg-canvas)",
                }}
              />
            </div>
            <div>
              <label className="block mb-1 text-[11px]" style={{ color: "var(--text-secondary)" }}>
                出版年份（可选）
              </label>
              <input
                type="text"
                aria-label="出版年份"
                value={year}
                onChange={(e) => setYear(e.target.value)}
                placeholder="2015"
                className="w-full border px-2.5 py-1.5 rounded-[2px] font-index"
                style={{
                  borderColor: "var(--border-hairline)",
                  backgroundColor: "var(--bg-canvas)",
                }}
              />
            </div>
            <label className="inline-flex items-center gap-2 cursor-pointer pb-1.5">
              <input
                type="checkbox"
                checked={autoAlign}
                onChange={(e) => setAutoAlign(e.target.checked)}
              />
              <span>挂载后立即自动对齐</span>
            </label>
          </div>

          <div className="flex items-center justify-end gap-2 pt-1">
            <button
              type="submit"
              disabled={!!busyAction}
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-[2px] cursor-pointer disabled:opacity-50 font-medium"
              style={{
                backgroundColor: "var(--border-heavy)",
                color: "var(--bg-canvas)",
              }}
            >
              {busyAction === "attach" ? <Loader2 size={13} className="animate-spin" /> : null}
              {busyAction === "attach" ? "挂载与解析中…" : "挂载对照版本"}
            </button>
          </div>
        </form>
      </section>
    </dialog>
  );
}
