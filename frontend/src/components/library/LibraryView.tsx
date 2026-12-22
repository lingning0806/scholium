import { BookOpen, Download, FilePlus2, Moon, Sun, Trash2, ChevronDown, MoreHorizontal, Settings2, ArrowUpCircle, RefreshCw, Upload } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { api, localFileImport, offlineTrial } from "../../api/client";
import { useReaderStore } from "../../store/readerStore";
import type { AssetMountStatus, LibraryBookItem, UpdateCheckResult } from "../../types/bookpack";
import { discardNoteDrafts } from "../reader/PageNotes";
import { FolderImport, fileSize } from "./FolderImport";
import { LibraryHealth } from "./LibraryHealth";
import { EditorialCheckbox, EditorialSelect } from "../common/EditorialControls";

const UPDATE_AUTO_CHECK_KEY = "scholium:update:lastAutoCheck";
const UPDATE_DISMISSED_KEY = "scholium:update:dismissedVersion";
const UPDATE_AUTO_CHECK_INTERVAL_MS = 24 * 60 * 60 * 1000;

const STATUS_LABELS: Record<LibraryBookItem["prelude_status"], string> = {
  idle: "待生成导读",
  paused: "已暂停",
  running: "导读生成中",
  ready: "导读就绪",
  error: "生成异常",
};

function PackBackup({ bookId, ids }: { bookId?: string; ids?: string[] }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function download() {
    setBusy(true);
    setError("");
    try {
      const response = ids ? await api.exportPacks(ids) : await fetch(api.exportPackUrl(bookId!), { cache: "no-store" });
      if (!response.ok || !response.headers.get("Content-Type")?.startsWith("application/zip")) {
        const problem = await response.json().catch(() => null);
        setError(problem?.detail || "未能生成书包备份，请检查本地服务。");
        return;
      }
      const a = document.createElement("a");
      a.href = URL.createObjectURL(await response.blob());
      a.download = ids ? "scholium-bookpacks-backup.zip" : bookId + ".bookpack.zip";
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 30000);
    } catch {
      setError("下载中断，请检查本地服务后重新导出。");
    } finally {
      setBusy(false);
    }
  }
  return <>
    <button type="button" disabled={busy || (!!ids && (!ids.length || ids.length > 50))} onClick={download}
      className="inline-flex gap-1 items-center underline cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed">
      <Download size={14}/>{busy ? "正在备份…" : ids ? "批量导出备份" : "导出书包备份"}
    </button>
    <div className="basis-full order-last leading-relaxed">
      <p>书包 ZIP 含本机原件路径、已提取的正文、问答和批注，请妥善保管。</p>
      <p><strong>换电脑时请另存</strong>　同版 PDF 和个人词库 JSON（如有，可在「术语速查 → 个人词库」导出）。</p>
    </div>
    {error && <span role="alert" className="basis-full text-[var(--accent-vermilion)]">{error}</span>}
  </>;
}

function ReplaceSourceButton({ bookId, onReplaced }: { bookId: string; onReplaced: () => void }) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState(0);
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");

  async function handleFile(e: React.ChangeEvent<HTMLInputElement>) {
    const picked = e.target.files?.[0];
    e.target.value = "";
    if (!picked) return;
    setBusy(true);
    setProgress(0);
    setMsg("");
    setError("");
    try {
      const result = await api.replaceSourceFile(bookId, picked, "primary", setProgress);
      const pagePart = result.old_pages !== result.pages
        ? `${result.old_pages} → ${result.pages} 页`
        : `${result.pages} 页`;
      setMsg(`已替换为新版（${pagePart}）· 保留导读、批注与问答`);
      onReplaced();
    } catch (err) {
      setError(err instanceof Error ? err.message : "替换新版原件失败，请重试。");
    } finally {
      setBusy(false);
    }
  }

  return <>
    <input ref={inputRef} type="file" hidden accept=".pdf,.epub,.md,.markdown,application/pdf,application/epub+zip,text/markdown,text/plain"
      aria-label="选择新版原件" onChange={e => void handleFile(e)} />
    <button type="button" disabled={busy} onClick={() => inputRef.current?.click()}
      className="inline-flex gap-1 items-center underline cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed">
      <Upload size={14}/>{busy ? (progress < 100 ? `上传中 ${progress}%` : "正在更新…") : "替换新版原件"}
    </button>
    {msg && <span role="status" className="basis-full text-[var(--accent-gold)]">{msg}</span>}
    {error && <span role="alert" className="basis-full text-[var(--accent-vermilion)]">{error}</span>}
  </>;
}

export function LibraryView() {
  const { theme, toggleTheme, openBook, defaultPreludeModel, progressError } = useReaderStore();

  const geminiConfigured = useReaderStore(state => state.geminiConfigured);
  const canGenerate = defaultPreludeModel.provider !== "disabled" &&
    (defaultPreludeModel.provider !== "gemini" || geminiConfigured);
  const [manage, setManage] = useState(false);
  const [showImport, setShowImport] = useState(false);
  const [pathMode, setPathMode] = useState(!localFileImport);
  const [advanced, setAdvanced] = useState(false);
  const [details, setDetails] = useState("");
  const [located, setLocated] = useState("");
  function locateBook(bookId: string) {
    const row = document.getElementById("library-book-" + bookId);
    if (!row) return false;
    setLocated(bookId);
    setDetails(bookId);
    row.focus({ preventScroll: true });
    row.scrollIntoView({ block: "center" });
    return true;
  }

  const [books, setBooks] = useState<LibraryBookItem[]>([]);
  const [assets, setAssets] = useState<AssetMountStatus[]>([]);
  const [unavailable, setUnavailable] = useState(false);
  const [loading, setLoading] = useState(true);
  const [updateInfo, setUpdateInfo] = useState<UpdateCheckResult | null>(null);
  const [checkingUpdate, setCheckingUpdate] = useState(false);
  const [manualUpdateHint, setManualUpdateHint] = useState<string>("");
  const [dismissedVersion, setDismissedVersion] = useState<string>(() => {
    try {
      return window.localStorage.getItem(UPDATE_DISMISSED_KEY) || "";
    } catch {
      return "";
    }
  });
  const picker = useRef<HTMLInputElement>(null);
  const submit = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLElement>(null);
  const [file, setFile] = useState<File>();
  const [transfer, setTransfer] = useState(0);
  const [dragging, setDragging] = useState(false);
  const [absPath, setAbsPath] = useState("");
  const [titleOverride, setTitleOverride] = useState("");
  const [profile, setProfile] = useState<"auto" | "article" | "monograph">("auto");
  const [autoGenerate, setAutoGenerate] = useState(false);
  const [importing, setImporting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const empty = !loading && !unavailable && books.length === 0;
  const refreshBooks = useCallback(() => {
    api.listBooks().then(setBooks).catch(() => setErrorMsg("书目刷新失败，请重新打开书库"));
  }, []);

  const loadData = async () => {
    setLoading(true);
    setUnavailable(false);
    try {
      setBooks(await api.listBooks());
      setErrorMsg(null);
    } catch (err) {
      setUnavailable(true);
      setErrorMsg("暂时无法打开书架，请检查本地服务。");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void loadData();
  }, []);

  useEffect(() => {
    if (offlineTrial) return;
    let shouldCheck = true;
    try {
      const last = Number(window.localStorage.getItem(UPDATE_AUTO_CHECK_KEY) || "0");
      if (last > 0 && Date.now() - last < UPDATE_AUTO_CHECK_INTERVAL_MS) {
        shouldCheck = false;
      }
    } catch {
      // ignore storage failures
    }
    if (!shouldCheck) return;
    let live = true;
    api.checkUpdate(false).then(result => {
      if (!live) return;
      try {
        window.localStorage.setItem(UPDATE_AUTO_CHECK_KEY, String(Date.now()));
      } catch {
        // ignore storage failures
      }
      if (result.status === "ok") setUpdateInfo(result);
    }).catch(() => {
      // silent failure when offline or unreachable
    });
    return () => { live = false; };
  }, []);

  const handleManualUpdateCheck = async () => {
    if (checkingUpdate || offlineTrial) return;
    setCheckingUpdate(true);
    setManualUpdateHint("");
    try {
      const result = await api.checkUpdate(true);
      setUpdateInfo(result);
      try {
        window.localStorage.setItem(UPDATE_AUTO_CHECK_KEY, String(Date.now()));
      } catch {
        // ignore storage failures
      }
      if (result.status === "ok" && result.has_update && result.latest_version) {
        try {
          window.localStorage.removeItem(UPDATE_DISMISSED_KEY);
        } catch {
          // ignore storage failures
        }
        setDismissedVersion("");
        setManualUpdateHint(`发现新版本 v${result.latest_version}，可点击上方提示条下载更新。`);
      } else if (result.status === "ok") {
        setManualUpdateHint(result.message || "已是最新版本。");
      } else {
        setManualUpdateHint(result.message || "暂时无法连接 GitHub 检查更新，请稍后再试。");
      }
    } catch {
      setManualUpdateHint("暂时无法连接 GitHub 检查更新，请稍后再试。");
    } finally {
      setCheckingUpdate(false);
    }
  };

  const dismissUpdateBanner = () => {
    const version = updateInfo?.latest_version;
    if (!version) return;
    setDismissedVersion(version);
    try {
      window.localStorage.setItem(UPDATE_DISMISSED_KEY, version);
    } catch {
      // ignore storage failures
    }
  };

  const showUpdateBanner = Boolean(
    !offlineTrial &&
    updateInfo?.status === "ok" &&
    updateInfo.has_update &&
    updateInfo.latest_version &&
    updateInfo.latest_version !== dismissedVersion
  );

  const [assetError, setAssetError] = useState(false);
  useEffect(() => {
    if (!manage) return;
    let live = true;
    setAssetError(false);
    api.assetsStatus().then(rows => { if (live) setAssets(rows); })
      .catch(() => { if (live) setAssetError(true); });
    return () => { live = false; };
  }, [manage]);

  const canPick = !importing && !loading && !unavailable && localFileImport;
  useEffect(() => {
    function shortcut(e: KeyboardEvent) {
      if (!canPick || e.repeat || e.altKey || e.shiftKey || !(e.ctrlKey || e.metaKey)
          || e.key.toLowerCase() !== "o" || document.querySelector("dialog[open]")) return;
      e.preventDefault();
      picker.current?.click();
    }
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  }, [canPick]);

  function choose(files: FileList, directory = false) {
    if (importing || (!files.length && !directory)) return;
    setShowImport(true);
    setFile(undefined);
    setAbsPath("");
    setPathMode(false);
    setErrorMsg(null);
    const selected = files[0];
    if (!localFileImport) setErrorMsg("文件选择和拖放仅限本机使用。");
    else if (directory || files.length !== 1) setErrorMsg("请一次选择一本书。批量导入请点击「选择文件夹」。");
    else if (!/\.(pdf|epub|md|markdown)$/i.test(selected.name)) setErrorMsg("请选择扩展名为 .pdf、.epub 或 .md 的文件。");
    else if (!selected.size) setErrorMsg("文件为空。若使用 OneDrive，请先将原文件下载到本机。");
    else setFile(selected);
    requestAnimationFrame(() => {
      panel.current?.scrollIntoView({ block: "nearest" });
      submit.current?.focus({ preventScroll: true });
    });
  }

  async function openFromShelf(bookId: string, view: "prelude" | "reader") {
    setErrorMsg(null);
    try {
      await openBook(bookId, view);
    } catch {
      setErrorMsg("无法打开这本书。请检查本地服务与书包文件，保留原书包和备份。");
    }
  }

  async function trySample() {
    setImporting(true);
    setErrorMsg(null);
    try {
      const { book_id } = await api.readingSample();
      await openBook(book_id, "prelude");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "无法打开试读样书");
    } finally {
      setImporting(false);
    }
  }

  const handleImport = async (e: React.FormEvent) => {
    e.preventDefault();
    if (importing || (!file && !absPath.trim())) return;
    setTransfer(0);
    setImporting(true);
    setErrorMsg(null);
    try {
      const options = { profile, title_override: titleOverride.trim() || undefined };
      const res = file
        ? await api.importFile(file, options, setTransfer)
        : await api.importBook({ abs_path: absPath.trim(), ...options });
      if (autoGenerate && canGenerate && res.manifest.primary_doc.has_text_layer && res.manifest.prelude_state.status !== "ready") {
        await api.generatePrelude(res.book_id, {
          profile,
          provider: defaultPreludeModel.provider,
          model: defaultPreludeModel.model,
        });
      }
      setFile(undefined);
      setAbsPath("");
      setTitleOverride("");
      await openBook(res.book_id, res.manifest.primary_doc.has_text_layer ? "prelude" : "reader");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "导入 PDF 失败");
    } finally {
      setImporting(false);
    }
  };

  const [selected, setSelected] = useState<string[]>([]);
  const [managing, setManaging] = useState(false);
  const [notice, setNotice] = useState("");
  const [missing, setMissing] = useState<string[]>([]);
  const backupInput = useRef<HTMLInputElement>(null);
  const ids = books.map(b => b.book_id).filter(id => selected.includes(id));
  const all = books.length > 0 && ids.length === books.length;

  async function restore(file: File) {
    setManaging(true);
    setNotice("正在校验书包…");
    try {
      const restored = await api.importPack(file);
      const absent = restored.filter(b => !b.source_exists).map(b => b.book_id);
      const updated = await api.listBooks().catch(() => null);
      if (!updated) {
        setNotice("备份已恢复，书目刷新失败，请重新打开书架。");
        return;
      }
      flushSync(() => {
        setBooks(updated);
        setMissing(absent);
        setSelected([]);
      });
      setNotice(`已恢复 ${restored.length} 本。` + (absent.length ?
        `${absent.length} 本未找到原件，请前往「书库巡检」关联同版 PDF。` : ""));
      if (absent.length) locateBook(absent[0]);
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "恢复失败，请检查 ZIP。");
    } finally {
      setManaging(false);
    }
  }

  async function removeSelected() {
    if (!window.confirm(`确认移除选中的 ${ids.length} 本书包及其中的导读、问答、OCR 和批注？绝不修改或删除原始 PDF，仅移除本地书包。`)) return;
    setManaging(true);
    let removed = 0;
    try {
      for (const id of ids) {
        await api.deleteBook(id);
        discardNoteDrafts(id);
        removed++;
      }
      setNotice(`已移除 ${removed} 本书包。`);
    } catch (error) {
      setNotice(`已移除 ${removed} 本，操作中止。` + (error instanceof Error ? error.message : "请刷新书架。"));
    } finally {
      setSelected(ids.slice(removed));
      await loadData();
      setManaging(false);
    }
  }

  const handleDelete = async (book: LibraryBookItem) => {
    const ok = window.confirm(
      `确认移除《${book.title}》的书包？导读、问答、OCR、批注和未保存笔记将一并移除。\n原始 PDF 文件不会被修改或删除。${book.local_copy ? "书库中的 PDF 副本也会保留。" : ""}`
    );
    if (!ok) return;
    try {
      await api.deleteBook(book.book_id);
      discardNoteDrafts(book.book_id);
      setSelected(current => current.filter(id => id !== book.book_id));
      setDetails("");
      await loadData();
    } catch (err) {
      setErrorMsg(err instanceof Error && /书包/.test(err.message) ? err.message : "未能移除书包，请检查本地服务。");
    }
  };

  return (
    <div
      onDragOver={e => {
        if (!e.dataTransfer.types.includes("Files")) return;
        e.preventDefault();
        e.dataTransfer.dropEffect = canPick ? "copy" : "none";
        setDragging(canPick && !document.querySelector("dialog[open]"));
      }}
      onDragLeave={e => {
        if (!(e.relatedTarget instanceof Node) || !e.currentTarget.contains(e.relatedTarget)) setDragging(false);
      }}
      onDrop={e => {
        if (!e.dataTransfer.types.includes("Files")) return;
        e.preventDefault();
        setDragging(false);
        if (canPick && !document.querySelector("dialog[open]")) choose(e.dataTransfer.files, Array.from(e.dataTransfer.items)
          .some(item => item.webkitGetAsEntry?.()?.isDirectory));
      }}
      className="min-h-screen flex flex-col"
      style={{ backgroundColor: "var(--bg-canvas)", color: "var(--text-primary)" }}
    >
      {dragging && <div className="fixed inset-3 z-50 grid place-items-center border-2 border-dashed border-[var(--accent-gold)] bg-[var(--bg-elevated)]/95 pointer-events-none">
        <p className="font-editorial text-xl">松开鼠标，选中一本 PDF、EPUB 或 Markdown</p>
      </div>}
      <input ref={picker} type="file" accept=".pdf,.epub,.md,.markdown,application/pdf,application/epub+zip,text/markdown,text/plain" hidden disabled={!canPick}
        onChange={e => {
          if (e.target.files?.length) choose(e.target.files);
          e.target.value = "";
        }}/>
      {/* 顶栏 */}
      <header
        className="border-b px-6 py-3.5 flex items-center justify-between"
        style={{
          borderColor: "var(--border-subtle)",
          backgroundColor: "var(--bg-elevated)",
          boxShadow: "var(--shadow-card)",
        }}
      >
        <div className="flex items-center gap-2.5 min-w-0">
          <img
            src="/brand/scholium_logo_badge.svg"
            alt="Konstellation · Scholium"
            className="w-8 h-8 shrink-0 rounded-[7px]"
          />
          <div className="flex items-baseline gap-2.5 min-w-0">
            <span className="font-editorial text-2xl tracking-wide font-semibold leading-none">
              Scholium
            </span>
            <span className="hidden sm:inline text-sm whitespace-nowrap" style={{ color: "var(--text-secondary)" }}>
              星丛 · 星注
            </span>
          </div>
        </div>
        <div className="flex items-center gap-3">
          <button type="button" aria-expanded={manage} aria-controls="library-management"
            onClick={() => setManage(!manage)}
            className="flex items-center gap-1.5 text-xs cursor-pointer py-1 hover:underline text-[var(--text-secondary)]">
            <Settings2 size={14}/>书库管理<ChevronDown size={12} className={manage ? "rotate-180" : ""}/>
          </button>
          <button
            type="button"
            onClick={toggleTheme}
            className="inline-flex items-center gap-1.5 border px-3 py-1.5 text-xs rounded-md cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
            style={{
              borderColor: "var(--border-subtle)",
              backgroundColor: "var(--bg-surface)",
              color: "var(--text-primary)",
            }}
          >
            {theme === "paper" ? <Moon size={14} /> : <Sun size={14} />}
            {theme === "paper" ? "夜间书房" : "暖纸阅读"}
          </button>
        </div>
      </header>

      <main className="mx-auto w-full max-w-[1100px] flex-1 px-5 sm:px-8 py-6">
        {offlineTrial && <p className="mb-4 text-xs text-[var(--text-secondary)]">
          <strong className="text-[var(--accent-gold)]">离线试读</strong>　临时书架仅供样本使用。AI 为模拟演示，请勿导入私人资料。
        </p>}
        {showUpdateBanner && updateInfo && (
          <div
            role="status"
            aria-label="发现新版本"
            className="mb-4 rounded-xl border px-4 py-3 flex flex-wrap items-center justify-between gap-3 text-xs"
            style={{
              borderColor: "color-mix(in srgb, var(--accent-gold) 45%, var(--border-subtle))",
              backgroundColor: "var(--bg-elevated)",
              boxShadow: "var(--shadow-card)",
            }}
          >
            <div className="min-w-0 flex-1 space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <ArrowUpCircle size={15} className="shrink-0" style={{ color: "var(--accent-gold)" }} />
                <span className="font-semibold text-[var(--text-primary)]">
                  发现新版本 v{updateInfo.latest_version}
                </span>
                {updateInfo.is_prerelease && (
                  <span
                    className="rounded px-1.5 py-0.5 text-[11px] font-medium"
                    style={{
                      backgroundColor: "var(--bg-surface)",
                      color: "var(--text-secondary)",
                    }}
                  >
                    预览版
                  </span>
                )}
                <span className="text-[var(--text-secondary)]">
                  覆盖安装不会丢失本地书库与笔记
                </span>
              </div>
              {updateInfo.summary && (
                <p
                  className="truncate text-[var(--text-secondary)]"
                  title={updateInfo.summary}
                >
                  {updateInfo.summary}
                </p>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-3 shrink-0">
              <a
                href={updateInfo.download_url || updateInfo.release_url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition-opacity hover:opacity-90"
                style={{
                  backgroundColor: "var(--accent-gold)",
                  color: "var(--bg-elevated)",
                }}
              >
                <Download size={13} />
                {updateInfo.download_label || "下载更新"}
              </a>
              <a
                href={updateInfo.release_url}
                target="_blank"
                rel="noopener noreferrer"
                className="underline text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
              >
                更新说明
              </a>
              <button
                type="button"
                onClick={dismissUpdateBanner}
                className="cursor-pointer text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
              >
                暂不提示
              </button>
            </div>
          </div>
        )}
        {progressError && <p role="alert" className="mb-4 text-sm text-[var(--accent-vermilion)]">{progressError}</p>}
        <div id="library-management">
          {manage && <>
            <fieldset disabled={managing} className="min-w-0 space-y-3 my-4 p-4 border border-[var(--border-hairline)] text-xs">
              <legend className="px-2 font-semibold">批量管理与备份恢复</legend>
              <div className="flex flex-wrap gap-4 items-center">
                {!!books.length && <>
                  <button type="button" className="underline cursor-pointer" onClick={() => setSelected(all ? [] : books.map(b => b.book_id))}>
                    {all ? "取消全选" : "全选"} · 已选 {ids.length} 本
                  </button>
                  <PackBackup ids={ids}/>
                  <button type="button" className="underline cursor-pointer text-[var(--accent-vermilion)] disabled:opacity-50 disabled:cursor-not-allowed"
                    disabled={!ids.length} onClick={removeSelected}>批量移除书包</button>
                  {ids.length > 50 && <span>单次最多导出 50 本</span>}
                </>}
                <input hidden type="file" ref={backupInput} accept=".zip,.bookpack.zip,application/zip"
                  onChange={e => {
                    const file = e.target.files?.[0];
                    e.target.value = "";
                    if (file) void restore(file);
                  }}/>
                <button type="button" className="underline cursor-pointer" onClick={() => backupInput.current?.click()}>恢复书包备份</button>
              </div>
              <p className="leading-relaxed text-[var(--text-secondary)]">
                ① 导入书包 ZIP 恢复目录、导读、问答与批注。<br/>
                ② 若原 PDF 不可见，按提示关联同版 PDF。个人词库 JSON 可在阅读页「术语速查 → 个人词库」单独导入。
              </p>
              {notice && <p role="status" className="break-all">{notice}</p>}
            </fieldset>
          </>}
          <LibraryHealth expanded={manage} onExpand={() => setManage(true)} onLocate={locateBook} onRelink={refreshBooks} />
          {manage && <details className="text-xs text-[var(--text-secondary)] my-4">
            <summary className="cursor-pointer mb-2">外部只读资料</summary>
            {assetError && <p role="alert">暂时无法读取外部资料状态。</p>}
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            {assets.map((a) => (
              <div
                key={a.key}
                className="border p-3 text-xs space-y-1"
                style={{
                  borderColor: "var(--border-hairline)",
                  backgroundColor: "var(--bg-elevated)",
                }}
              >
                <div className="flex items-center justify-between">
                  <span className="font-semibold">{a.label}</span>
                  <span
                    className="font-index"
                    style={{
                      color: a.exists ? "var(--accent-gold)" : "var(--text-muted)",
                    }}
                  >
                    {a.exists ? "已挂载" : "未发现"}
                  </span>
                </div>
                <p style={{ color: "var(--text-secondary)" }}>{a.note}</p>
              </div>
            ))}
          </div>
          </details>}
          {manage && <div className="my-4 p-4 border border-[var(--border-hairline)] text-xs flex flex-wrap items-center justify-between gap-3"
            style={{ backgroundColor: "var(--bg-elevated)" }}>
            <div className="space-y-1 min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold text-[var(--text-primary)]">版本与更新</span>
                <span className="font-index text-[var(--text-secondary)]">
                  当前 v{updateInfo?.current_version ?? "0.1.0-alpha.6"}
                </span>
              </div>
              {offlineTrial ? (
                <p className="text-[var(--text-secondary)]">离线试读模式已禁用联网检查。</p>
              ) : manualUpdateHint ? (
                <p role="status" className="text-[var(--text-secondary)]">
                  {manualUpdateHint}
                  {updateInfo?.release_url && (
                    <>
                      {" "}
                      <a
                        href={updateInfo.release_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="underline hover:text-[var(--text-primary)]"
                      >
                        发布页
                      </a>
                    </>
                  )}
                </p>
              ) : (
                <p className="text-[var(--text-secondary)]">
                  覆盖安装新版不会影响本地书库、批注与 AI 配置。
                </p>
              )}
            </div>
            {!offlineTrial && (
              <button
                type="button"
                disabled={checkingUpdate}
                onClick={() => void handleManualUpdateCheck()}
                className="inline-flex items-center gap-1.5 border rounded-md px-3 py-1.5 text-xs cursor-pointer transition-colors hover:bg-[var(--bg-hover)] disabled:opacity-50 disabled:cursor-not-allowed shrink-0"
                style={{
                  borderColor: "var(--border-subtle)",
                  backgroundColor: "var(--bg-surface)",
                  color: "var(--text-primary)",
                }}
              >
                <RefreshCw size={13} className={checkingUpdate ? "animate-spin" : ""} />
                {checkingUpdate ? "检查中…" : "检查更新"}
              </button>
            )}
          </div>}
        </div>
        {loading ? <p className="py-8 text-sm text-center">正在读取书库…</p> :
          !unavailable && !empty && <div className="flex items-center justify-between mb-5">
            <h1 className="font-editorial font-semibold text-2xl">我的书架
              <span className="ml-3 text-sm font-normal text-[var(--text-secondary)]">{books.length} 本</span>
            </h1>
            <button type="button" aria-expanded={showImport} aria-controls="import-panel" disabled={importing}
              onClick={() => setShowImport(!showImport)}
              className="inline-flex gap-2 items-center rounded-md px-3.5 py-2 text-sm font-medium cursor-pointer bg-[var(--border-heavy)] text-[var(--bg-canvas)] transition-opacity hover:opacity-90"
              style={{ boxShadow: "var(--shadow-card)" }}>
              <FilePlus2 size={15}/>{showImport ? "收起导入" : "导入 PDF"}
            </button>
          </div>}
        {(empty || showImport) && <section ref={panel} id="import-panel" aria-label="导入本地书籍"
          className={empty ? "mx-auto max-w-[720px] pt-[5vh] [@media(max-height:580px)]:pt-0" : "mb-6 px-5 py-5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-elevated)]"}
          style={empty ? undefined : { boxShadow: "var(--shadow-card)" }}>
          {empty && <div className="mb-6">
            <p className="text-sm text-[var(--accent-gold)] mb-2">书架尚空</p>
            <h1 className="font-editorial text-3xl font-semibold">打开第一本书</h1>
            <p className="text-sm text-[var(--text-secondary)] mt-3">打开 PDF 或 EPUB 就能阅读和记笔记，无需配置 AI。原件只读，笔记保存在独立书包。</p>
          </div>}
          <form onSubmit={handleImport}>
            {localFileImport && <div className="mb-3 flex flex-wrap items-center gap-3 rounded-xl border border-dashed border-[var(--border-hairline)] bg-[var(--bg-canvas)]/70 px-5 py-5">
              <button type="button" disabled={!canPick} onClick={() => picker.current?.click()}
                aria-keyshortcuts="Control+O Meta+O" title="支持 PDF 或 EPUB · Ctrl+O / ⌘O"
                className="inline-flex items-center gap-2 cursor-pointer text-sm font-medium px-3.5 py-2 rounded-md bg-[var(--border-heavy)] text-[var(--bg-canvas)] transition-opacity hover:opacity-90">
                <FilePlus2 size={15}/>{file ? "重新选择" : "选择 PDF"}
              </button>
              <FolderImport disabled={!canPick} onImported={() => { setShowImport(true); refreshBooks(); }}/>
              {file ? <>
                <span className="flex-1 min-w-0 text-sm break-all">{file.name}</span>
                <span className="text-xs text-[var(--text-secondary)]">{fileSize(file.size)}</span>
                <button type="button" disabled={importing} className="text-xs cursor-pointer underline"
                  onClick={() => { setFile(undefined); setErrorMsg(null); }}>取消选择</button>
              </> : <span className="text-sm text-[var(--text-secondary)]">或拖入 PDF / EPUB · {/Mac/.test(navigator.platform) ? "⌘O" : "Ctrl+O"}</span>}
              <div className="basis-full text-xs text-[var(--text-secondary)] flex flex-wrap gap-3 items-center">
                <span>选择或拖放会在本机保存副本；常校订的译本建议「用路径打开（不复制）」，原文件覆盖后可在阅读器一键同步。</span>
                {!file && <button type="button" disabled={importing} aria-expanded={pathMode}
                  onClick={() => { setPathMode(!pathMode); setAbsPath(""); setErrorMsg(null); }}
                  className="underline underline-offset-4 cursor-pointer">{pathMode ? "收起路径" : "用路径打开（不复制）"}</button>}
                <button type="button" aria-expanded={advanced} onClick={() => setAdvanced(!advanced)}
                  className="ml-auto flex items-center gap-1 cursor-pointer hover:underline">
                  导入选项<ChevronDown size={13} className={advanced ? "rotate-180" : ""}/>
                </button>
              </div>
            </div>}
            {(file || pathMode) && <div className="flex gap-2 items-center">
              {file ? <div className="flex-1 min-w-0 text-xs" role="status">
                {importing ? transfer === 100 ? "正在核对指纹和解析原文…" : "正在保存至本机 · " + transfer + "%"
                  : "按 Enter 导入并开书。"}
                {importing && transfer < 100 && <progress aria-label="本机导入进度" className="block mt-1 w-full" value={transfer} max={100}/>}
              </div> : <input type="text" aria-label="本地 PDF 路径" value={absPath} required disabled={importing}
                onChange={e => { setAbsPath(e.target.value); setErrorMsg(null); }} placeholder="粘贴本地 PDF / EPUB 路径（不复制）"
                className="flex-1 min-w-0 border border-[var(--border-hairline)] bg-[var(--bg-elevated)] rounded-sm px-3 py-2 text-sm"/>}
              <button ref={submit} type="submit" disabled={importing || (!file && !absPath.trim())}
                className="bg-[var(--accent-gold)] text-[var(--bg-elevated)] px-4 py-2 text-sm font-medium rounded-sm cursor-pointer disabled:opacity-50">
                {importing ? "导入中…" : "导入并开书"}
              </button>
            </div>}
            {pathMode && <div className="flex items-center justify-between gap-3 mt-3 text-xs text-[var(--text-secondary)]">
              <p>Windows 右键 PDF 选择「复制文件地址」，macOS 选中文件按 ⌥⌘C。</p>
              {!localFileImport && <button type="button" aria-expanded={advanced} onClick={() => setAdvanced(!advanced)}
                className="shrink-0 cursor-pointer hover:underline">导入选项</button>}
            </div>}
            {advanced && <div className="mt-4 flex flex-wrap gap-3 items-center text-xs">
              <input type="text" aria-label="自定义书名" value={titleOverride} onChange={e => setTitleOverride(e.target.value)}
                placeholder="自定义书名（可选）" className="border border-[var(--border-hairline)] px-3 py-2 rounded-sm"/>
              <EditorialSelect value={profile} options={[
                { value: "auto", label: "自动选择类型" },
                { value: "article", label: "论文轻量版" },
                { value: "monograph", label: "专著完整版" },
              ]} onChange={val => setProfile(val as typeof profile)} />
              <EditorialCheckbox disabled={!canGenerate} checked={canGenerate && autoGenerate} onChange={setAutoGenerate}
                label={canGenerate ? "导入后自动生成导读（仅使用原生文字）" : defaultPreludeModel.provider === "gemini"
                  ? "自动导读需要在后端配置 Gemini API Key" : "自动导读已停用，请在导读页选择模型"}/>
            </div>}
            {!advanced && (titleOverride || profile !== "auto") && <p className="mt-2 text-xs break-all">
              {[titleOverride && "书名 · " + titleOverride, profile === "article" ? "论文轻量版" : profile === "monograph" ? "专著完整版" : ""].filter(Boolean).join(" · ")}
            </p>}
            {autoGenerate && canGenerate && <p role="status" className="mt-3 text-xs text-[var(--accent-vermilion)] break-words">
              自动导读已开启 · {defaultPreludeModel.provider} / {defaultPreludeModel.model}。
              {offlineTrial ? "仅在本机模拟生成。" : "将向所选模型发送原文节选，云端服务可能计费。"}
              <button type="button" onClick={() => setAutoGenerate(false)} className="ml-2 cursor-pointer underline">关闭自动导读</button>
            </p>}
          </form>
          {localFileImport && !file && !pathMode && <div className="mt-6 border-t border-[var(--border-hairline)] pt-4 space-y-3">
            <div className="flex items-center flex-wrap gap-x-4 gap-y-2">
              <h2 className="font-editorial text-lg font-semibold">第一次用星注？</h2>
              <button type="button" disabled={!canPick} onClick={() => void trySample()}
                className="inline-flex gap-1.5 items-center cursor-pointer text-sm font-medium rounded-md px-3.5 py-2 bg-[var(--accent-gold)] text-[var(--bg-elevated)] transition-opacity hover:opacity-90">
                <BookOpen size={15}/>试读《两只钟》
              </button>
              <span className="text-xs text-[var(--text-secondary)]">加入书架 · 无需联网</span>
            </div>
            <p className="text-sm leading-relaxed text-[var(--text-secondary)]">
              点导读里的 <strong className="font-index text-[var(--accent-vermilion)]">p.2</strong> 回到原句，选中「知道」查词，再划一句话写笔记。
            </p>
          </div>}
        </section>}
        {errorMsg && <p role="alert" className={"my-3 text-sm break-all text-[var(--accent-vermilion)] " + (empty ? "mx-auto max-w-[720px]" : "")}>
          {errorMsg.startsWith("文件不存在") ? "找不到 PDF。请确认文件已下载到本机，再重新复制路径。" : errorMsg}
        </p>}
        {unavailable && <button className="text-sm cursor-pointer underline" onClick={loadData}>重新加载书架</button>}
        {!loading && !unavailable && !empty && <section aria-label="书目" className="space-y-3">
              <div className="flex flex-col gap-3">
                {books.map((book) => {
                  const spine = book.prelude_status === "ready" ? "gold" : !book.has_text_layer ? "slate" : "default";
                  return (
                  <div
                    key={book.book_id}
                    id={"library-book-" + book.book_id}
                    tabIndex={-1}
                    data-located={located === book.book_id || undefined}
                    data-spine={spine}
                    className="library-book-card py-4 pl-5 pr-4 flex flex-wrap items-center justify-between gap-4"
                    style={{
                      outline: located === book.book_id ? "2px solid var(--accent-gold)" : undefined,
                      outlineOffset: "-2px",
                    }}
                  >
                    {manage && <input type="checkbox" aria-label={`选择《${book.title}》`} disabled={managing}
                      checked={ids.includes(book.book_id)} onChange={e => setSelected(e.target.checked ?
                        [...ids, book.book_id] : ids.filter(id => id !== book.book_id))}/>}
                    <div className="space-y-1.5 min-w-0 flex-1 basis-72">
                      {manage && missing.includes(book.book_id) && !book.source_exists &&
                        <button className="text-xs underline text-[var(--accent-gold)]"
                          onClick={() => document.getElementById("library-inspection")?.focus()}>
                          原件缺失 · 前往书库巡检，关联同版 PDF
                        </button>}
                      {located === book.book_id && !(missing.includes(book.book_id) && !book.source_exists) && (
                        <button className="text-xs underline cursor-pointer" style={{ color: "var(--accent-gold)" }}
                          onClick={() => {
                            setLocated("");
                            if (!manage) flushSync(() => setManage(true));
                            document.getElementById("notice-books")?.focus();
                          }}>返回异常提醒</button>
                      )}
                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          onClick={() => void openFromShelf(book.book_id, book.has_text_layer ? "prelude" : "reader")}
                          className="font-editorial text-lg font-semibold text-left break-all hover:underline cursor-pointer"
                        >
                          {book.title}
                        </button>
                        <span
                          className="font-index text-[11px] px-2 py-0.5 rounded-full"
                          style={{
                            backgroundColor: "var(--bg-track)",
                            color: "var(--text-secondary)",
                          }}
                        >
                          {book.source_type === "epub" ? "EPUB" : book.source_type === "markdown" ? "MD" : book.has_text_layer ? (book.language === "und" ? "PDF" : book.language.toUpperCase()) : "扫描件"} · {book.page_count} 页
                        </span>
                        <span
                          className="font-index text-[11px] px-2 py-0.5 rounded-full"
                          style={{
                            backgroundColor:
                              book.prelude_status === "ready"
                                ? "var(--accent-gold-soft)"
                                : "var(--bg-surface)",
                            color:
                              book.prelude_status === "ready"
                                ? "var(--accent-gold)"
                                : "var(--text-secondary)",
                          }}
                        >
                          {book.has_text_layer || book.prelude_status !== "idle" ? STATUS_LABELS[book.prelude_status] : "可整本 OCR"}
                        </span>
                        {book.has_text_layer && book.textless_count > 0 && (
                          <span className="text-[11px] text-[var(--text-secondary)]">
                            {book.textless_count} 页无正文
                          </span>
                        )}
                        {!book.source_exists ? (
                          <span
                            className="font-index text-[11px]"
                            style={{ color: "var(--accent-vermilion)" }}
                          >
                            原 PDF 路径暂不可见
                          </span>
                        ) : null}
                      </div>
                      <div className="text-xs truncate" style={{ color: "var(--text-secondary)" }}>
                        {book.authors.length ? `${book.authors.join(", ")} · ` : ""}
                        {book.progress_blocked ? <span className="text-[var(--accent-vermilion)]">原进度无法读取 · 暂停保存页码</span>
                          : "上次阅读 p." + book.last_page}
                      </div>
                    </div>

                    <div className="flex items-center gap-2 shrink-0">
                      {(book.has_text_layer || book.prelude_status === "ready") && <button
                        type="button"
                        onClick={() => void openFromShelf(book.book_id, "prelude")}
                        className="border px-3 py-1.5 text-xs font-medium rounded-md cursor-pointer transition-colors hover:bg-[var(--bg-hover)]"
                        style={{
                          borderColor: "var(--border-subtle)",
                          backgroundColor: "var(--bg-surface)",
                          color: "var(--text-primary)",
                        }}
                      >
                        导读台
                      </button>}
                      <button
                        type="button"
                        onClick={() => void openFromShelf(book.book_id, "reader")}
                        className="inline-flex items-center gap-1.5 px-3.5 py-1.5 text-xs font-medium rounded-md cursor-pointer transition-opacity hover:opacity-90"
                        style={{
                          backgroundColor: "var(--accent-gold)",
                          color: "var(--bg-elevated)",
                        }}
                      >
                        <BookOpen size={13} />
                        {book.last_page > 1 ? "继续阅读" : "开始阅读"}
                      </button>
                      <button type="button" aria-label={"管理《" + book.title + "》"} title="原件路径、备份与移除"
                        aria-expanded={details === book.book_id} onClick={() => setDetails(details === book.book_id ? "" : book.book_id)}
                        className="cursor-pointer p-2 text-[var(--text-secondary)]"><MoreHorizontal size={16}/></button>
                    </div>
                    {details === book.book_id && <div className="basis-full min-w-0 flex flex-wrap items-center gap-4 text-xs text-[var(--text-secondary)] pt-3 mt-1 border-t border-[var(--border-subtle)]">
                      <span className="flex-1 min-w-0 break-all">{book.local_copy ? "书库副本（移除书包时保留）" : "原件路径"} · {book.source_abs_path}</span>
                      {localFileImport && <ReplaceSourceButton bookId={book.book_id} onReplaced={refreshBooks} />}
                      <PackBackup bookId={book.book_id}/>
                      <button type="button" onClick={() => handleDelete(book)} className="inline-flex gap-1 items-center cursor-pointer text-[var(--accent-vermilion)]">
                        <Trash2 size={14}/>移除书包
                      </button>
                    </div>}
                  </div>
                  );
                })}
              </div>
        </section>}
      </main>
    </div>
  );
}
