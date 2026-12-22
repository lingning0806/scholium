import { useEffect, useRef, useState } from "react";
import { create } from "zustand";
import { api, localFileImport, type TermPacksOverview } from "../../api/client";
import { useReaderStore } from "../../store/readerStore";
import type { SearchHit } from "../../types/bookpack";
import { EvidenceBadge, PageAnchor } from "../common/EvidenceBadge";
import { BookTermAuditPanel } from "./BookTermAuditPanel";
import { TermContextCard } from "./TermContextCard";
import { basics, lookup, type Term } from "./terms";

const storage = "scholium.personal-terms.v1";
const muted = "text-xs text-[var(--text-secondary)]";
const link = "text-xs cursor-pointer text-[var(--accent-gold)] hover:underline disabled:opacity-50";
const field = "w-full min-w-0 px-2 py-1.5 border border-[var(--border-hairline)] rounded-sm bg-[var(--bg-canvas)]";
function parse(data: string): Term[] {
  const terms = JSON.parse(data);
  if (!Array.isArray(terms) || terms.length > 3000) throw new Error();
  const clean = (s: unknown, max: number) => {
    if (typeof s !== "string" || !s.trim() || s.length > max) throw new Error();
    return s.trim();
  };
  return terms.map(row => {
    if (!Array.isArray(row.forms) || row.forms.length > 24) throw new Error();
    return { zh: clean(row.zh, 100), forms: row.forms.map((s: unknown) => clean(s, 100)), gloss: clean(row.gloss, 1500) };
  });
}
function initial() {
  try { return { terms: parse(localStorage.getItem(storage) ?? "[]"), blocked: false }; }
  catch { return { terms: [], blocked: true }; }
}
const personal = create(() => initial());
export const usePersonalTerms = () => personal(state => state.terms);
function save(terms: Term[]) {
  if (personal.getState().blocked) throw new Error();
  const json = JSON.stringify(terms);
  const checked = parse(json);
  if (new Blob([json]).size > 2 * 1024 * 1024) throw new Error();
  localStorage.setItem(storage, json);
  personal.setState({ terms: checked });
}

export function QuickDefinition({ text, expand }: { text: string; expand: () => void }) {
  const terms = personal(s => s.terms);
  const prelude = useReaderStore(s => s.prelude);
  const matches = text.length <= 100 ? lookup(text, terms, prelude?.glossary ?? [], true) : [];
  if (!matches.length) return null;
  const first = matches[0];
  return <button type="button" data-quick-definition onClick={expand}
    className="block w-full shrink-0 cursor-pointer text-left py-2 px-3 border border-[var(--border-hairline)] rounded-sm bg-[var(--bg-elevated)] text-[var(--text-primary)]">
    <span className="flex items-baseline gap-2">
      <strong className="font-editorial truncate">{first.zh}</strong>
      <span className={muted + " ml-auto shrink-0"}>{first.source}{matches.length > 1 && " · 共 " + matches.length + " 条"} ›</span>
    </span>
    <span className="text-xs leading-relaxed line-clamp-2 break-words mt-1">{first.gloss}</span>
  </button>;
}

function PersonalTerms({ query, select }: { query: string; select: (q: string) => void }) {
  const { terms, blocked } = personal();
  const [notice, setNotice] = useState("");
  const [edit, setEdit] = useState<Term>();
  const [zh, setZh] = useState("");
  const [forms, setForms] = useState(query);
  const [gloss, setGloss] = useState("");
  function reset() {
    setEdit(undefined); setZh(""); setForms(""); setGloss("");
  }
  function commit(next: Term[], message: string) {
    try { save(next); setNotice(message); reset(); return true; }
    catch { setNotice("未保存。请检查浏览器存储权限、剩余空间和词条长度。"); return false; }
  }
  async function addFile(file: File) {
    try {
      if (file.size > 2 * 1024 * 1024) throw new Error();
      const incoming = parse((await file.text()).replace(/^\uFEFF/, ""));
      const current = personal.getState().terms;
      const unique = new Set(current.map(t => JSON.stringify(t)));
      const extra = incoming.filter(t => {
        const key = JSON.stringify(t);
        if (unique.has(key)) return false;
        unique.add(key); return true;
      });
      commit([...current, ...extra], "导入 " + extra.length + " 条，跳过重复 " + (incoming.length - extra.length) + " 条。");
    } catch { setNotice("无法导入。请选择不超过 2 MB 的星注词库 JSON，原词库已保留。"); }
  }
  function download() {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([JSON.stringify(terms)], {type:"application/json"}));
    a.download = "Scholium-terms.json";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }
  return <div className="space-y-2 p-3 text-xs">
    <p className={muted}>只保存在当前浏览器的这个地址，跨书可用。清理浏览器或更换端口前请导出。不会自动加入 AI 提问。</p>
    {blocked ? <p role="alert">本机存储不可用或数据有损坏，已停止写入。仍可使用基础词典。</p> : <>
      <form className="space-y-2" onSubmit={e => {
        e.preventDefault();
        const row = { zh: zh.trim(), forms: forms.split(/[;；]/).map(s => s.trim()).filter(Boolean), gloss: gloss.trim() };
        if (edit && !terms.includes(edit)) { setNotice("词条已变动，请重新选择。"); return; }
        if (terms.some(t => t !== edit && JSON.stringify(t) === JSON.stringify(row))) {
          setNotice("已存在相同词条。"); return;
        }
        commit(edit ? terms.map(t => t === edit ? row : t) : [row, ...terms], "已保存到个人词库。");
      }}>
        <input required aria-label="词目或译名" placeholder="词目或译名" className={field} maxLength={100} value={zh} onChange={e=>setZh(e.target.value)}/>
        <input aria-label="原词和别名" placeholder="原词和别名，用分号隔开" className={field} value={forms} onChange={e=>setForms(e.target.value)}/>
        <textarea required aria-label="个人释义" placeholder="自己的释义，可注明版本和出处" className={field} maxLength={1500} value={gloss} onChange={e=>setGloss(e.target.value)}/>
        <button type="submit" className={link} disabled={!zh.trim() || !gloss.trim()}>{edit ? "保存修订" : "新增词条"}</button>
        {edit && <button type="button" className="ml-3 cursor-pointer" onClick={reset}>取消修订</button>}
      </form>
      <div className="flex gap-4">
        <label className={link}>导入 JSON<input hidden type="file" accept=".json" aria-label="导入个人词库" onChange={e=>{
          const file = e.target.files?.[0]; e.target.value = ""; if (file) void addFile(file);
        }}/></label>
        <button className={link} type="button" disabled={!terms.length} onClick={download}>导出 JSON</button>
      </div>
      <p role="status">{notice}</p>
      {terms.map((t,i)=><div key={i} className="border-t border-[var(--border-hairline)] py-2 break-words">
        <button type="button" className={link} onClick={() => select(t.zh)}>{t.zh}</button> · {t.forms.join(" / ")}
        <p className="my-1">{t.gloss}</p>
        <button type="button" className={link} onClick={e=>{
          setEdit(t); setZh(t.zh); setForms(t.forms.join("; ")); setGloss(t.gloss); setNotice("");
          e.currentTarget.closest("div")?.parentElement?.querySelector("input")?.focus();
        }}>修订</button>
        <button type="button" className="ml-3 cursor-pointer" onClick={()=>{
          if (window.confirm("移除个人词条「" + t.zh + "」？")) commit(terms.filter(x=>x!==t), "已移除。");
        }}>移除</button>
      </div>)}
    </>}
  </div>;
}

type AssetLookup = Awaited<ReturnType<typeof api.dictionaryAssets>>;

function TermPacksPanel({ onChanged }: { onChanged: () => void }) {
  const [overview, setOverview] = useState<TermPacksOverview>();
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [urlInput, setUrlInput] = useState("");
  const [showExport, setShowExport] = useState(false);
  const [expName, setExpName] = useState("哲学翻译词典");
  const [expVersion, setExpVersion] = useState("");
  const [expUrl, setExpUrl] = useState("");
  const [expNames, setExpNames] = useState(false);

  async function reload() {
    try {
      setOverview(await api.listTermPacks());
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "读取词典包失败。");
    }
  }
  useEffect(() => {
    if (localFileImport) void reload();
  }, []);

  if (!localFileImport) {
    return <p className={muted + " p-3"}>词典包（DLC）管理仅在本机运行环境可用。</p>;
  }

  async function handleImport(file: File) {
    setBusy(true);
    setNotice("正在导入词典包…");
    try {
      const saved = await api.importTermPack(file);
      await reload();
      onChanged();
      setNotice(`已导入「${saved.name}」v${saved.version}（${saved.entry_count} 条）。`);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "导入失败。");
    } finally {
      setBusy(false);
    }
  }

  async function handleInstallUrl(e: React.FormEvent) {
    e.preventDefault();
    const url = urlInput.trim();
    if (!url) return;
    setBusy(true);
    setNotice("正在从 HTTPS 链接拉取…");
    try {
      const saved = await api.installTermPackUrl(url);
      setUrlInput("");
      await reload();
      onChanged();
      setNotice(`已订阅安装「${saved.name}」v${saved.version}（${saved.entry_count} 条）。`);
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "订阅安装失败。");
    } finally {
      setBusy(false);
    }
  }

  async function handleExportLocal(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setNotice("正在打包导出 DLC…");
    try {
      const blob = await api.exportLocalTermPack({
        name: expName.trim() || "哲学翻译词典",
        version: expVersion.trim(),
        source_url: expUrl.trim(),
        include_names: expNames,
      });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      const ver = expVersion.trim() || "latest";
      a.download = `${expName.trim() || "termpack"}-${ver}.termpack.json`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
      setNotice("已导出可分享词典包 JSON（不含任何本机路径）。");
    } catch (err) {
      setNotice(err instanceof Error ? err.message : "打包导出失败。");
    } finally {
      setBusy(false);
    }
  }

  const localBank = overview?.local_bank;
  const packs = overview?.packs ?? [];

  return (
    <div className="space-y-3 p-3 text-xs">
      <div className="border border-[var(--border-hairline)] rounded-sm p-2.5 space-y-2 bg-[var(--bg-elevated)]">
        <div className="flex items-center justify-between gap-2">
          <strong className="font-medium text-[var(--text-primary)]">本机挂载术语库</strong>
          <span className={muted}>
            {localBank
              ? localBank.available
                ? `${localBank.entry_count} 条`
                : "未挂载"
              : "读取中…"}
          </span>
        </div>
        {localBank?.available && (
          <p className={muted + " break-words"}>
            来源：{localBank.source_files.join(" + ")}（改动后自动实时生效）
          </p>
        )}
        {localBank?.available && (
          <button type="button" className={link} onClick={() => setShowExport((v) => !v)}>
            {showExport ? "收起打包导出" : "打包导出可分享 DLC"}
          </button>
        )}
        {showExport && (
          <form className="space-y-2 pt-1 border-t border-[var(--border-hairline)]" onSubmit={handleExportLocal}>
            <input
              className={field}
              aria-label="词典包名称"
              placeholder="词典包名称"
              maxLength={200}
              value={expName}
              onChange={(e) => setExpName(e.target.value)}
            />
            <input
              className={field}
              aria-label="版本号"
              placeholder="版本号（留空按今天日期，如 2026.12.22）"
              maxLength={48}
              value={expVersion}
              onChange={(e) => setExpVersion(e.target.value)}
            />
            <input
              className={field}
              aria-label="可选同步链接"
              placeholder="可选 HTTPS 同步链接（供他人一键更新）"
              maxLength={500}
              value={expUrl}
              onChange={(e) => setExpUrl(e.target.value)}
            />
            <label className="flex items-center gap-2 cursor-pointer">
              <input type="checkbox" checked={expNames} onChange={(e) => setExpNames(e.target.checked)} />
              <span>同时打包人名翻译记忆</span>
            </label>
            <button type="submit" className={link} disabled={busy}>下载 .termpack.json</button>
          </form>
        )}
      </div>

      <div className="space-y-2">
        <div className="flex items-center justify-between gap-2">
          <strong className="font-medium text-[var(--text-primary)]">导入 / 订阅词典包 (DLC)</strong>
          <label className={link}>
            导入 JSON / TSV
            <input
              hidden
              type="file"
              accept=".json,.tsv"
              aria-label="导入词典包"
              disabled={busy}
              onChange={(e) => {
                const file = e.target.files?.[0];
                e.target.value = "";
                if (file) void handleImport(file);
              }}
            />
          </label>
        </div>
        <form className="flex gap-2" onSubmit={handleInstallUrl}>
          <input
            className={field}
            aria-label="词典包 HTTPS 同步链接"
            placeholder="粘贴 HTTPS .termpack.json 链接订阅…"
            maxLength={500}
            value={urlInput}
            onChange={(e) => setUrlInput(e.target.value)}
          />
          <button type="submit" className={link + " shrink-0"} disabled={busy || !urlInput.trim()}>
            订阅
          </button>
        </form>
      </div>

      {notice && <p role="status" className={muted + " break-words"}>{notice}</p>}

      <div className="divide-y divide-[var(--border-hairline)]">
        {!packs.length && (
          <p className={muted + " py-2"}>尚未安装词典 DLC。导入 JSON / TSV 或粘贴 HTTPS 链接即可启用并参与查词与整书体检。</p>
        )}
        {packs.map((p) => (
          <article key={p.id} className="py-2.5 space-y-1.5 break-words">
            <div className="flex items-center gap-2">
              <input
                type="checkbox"
                aria-label={`启用 ${p.name}`}
                checked={p.enabled}
                disabled={busy}
                onChange={async (e) => {
                  setBusy(true);
                  try {
                    await api.updateTermPack(p.id, { enabled: e.target.checked });
                    await reload();
                    onChanged();
                    setNotice(`已${e.target.checked ? "启用" : "停用"}「${p.name}」。`);
                  } catch (err) {
                    setNotice(err instanceof Error ? err.message : "切换状态失败。");
                  } finally {
                    setBusy(false);
                  }
                }}
              />
              <b className="font-editorial truncate">{p.name}</b>
              <span className={muted + " ml-auto shrink-0"}>v{p.version || "—"} · {p.entry_count} 条</span>
            </div>
            {p.description && <p className={muted}>{p.description}</p>}
            <div className="flex flex-wrap gap-3">
              {p.source_url && (
                <button
                  type="button"
                  className={link}
                  disabled={busy}
                  onClick={async () => {
                    setBusy(true);
                    setNotice(`正在同步「${p.name}」…`);
                    try {
                      const res = await api.syncTermPack(p.id);
                      await reload();
                      onChanged();
                      setNotice(`已同步「${res.name}」（v${res.previous_version || "—"} → v${res.version}，${res.entry_count} 条）。`);
                    } catch (err) {
                      setNotice(err instanceof Error ? err.message : "同步失败。");
                    } finally {
                      setBusy(false);
                    }
                  }}
                >
                  同步更新
                </button>
              )}
              <a className={link} href={api.exportTermPackUrl(p.id)}>导出</a>
              <button
                type="button"
                className="text-xs cursor-pointer text-[var(--text-secondary)] hover:underline disabled:opacity-50"
                disabled={busy}
                onClick={async () => {
                  if (!window.confirm(`卸载词典包「${p.name}」？`)) return;
                  setBusy(true);
                  try {
                    await api.deleteTermPack(p.id);
                    await reload();
                    onChanged();
                    setNotice(`已卸载「${p.name}」。`);
                  } catch (err) {
                    setNotice(err instanceof Error ? err.message : "卸载失败。");
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                移除
              </button>
            </div>
          </article>
        ))}
      </div>
    </div>
  );
}

function Sources({
  query,
  book,
  assets,
  assetsStatus,
  onRefreshAssets,
}: {
  query: string;
  book: string;
  assets?: AssetLookup;
  assetsStatus: string;
  onRefreshAssets: () => void;
}) {
  const jump = useReaderStore(s => s.jumpToPage);
  const activeEditionId = useReaderStore(s => s.activeEditionId);
  const contentRevision = useReaderStore(s => s.contentRevision);
  const [hits, setHits] = useState<SearchHit[]>();
  const [status, setStatus] = useState("");
  const control = useRef<AbortController | null>(null);
  useEffect(()=>()=>control.current?.abort(), []);
  useEffect(() => {
    control.current?.abort();
    setHits(undefined);
    setStatus("");
  }, [book, activeEditionId, contentRevision, query]);
  async function searchBook() {
    const request = new AbortController();
    control.current = request;
    setStatus("查询中…"); setHits(undefined);
    try {
      setHits(await api.searchBook(book, query, activeEditionId !== "primary" ? activeEditionId : undefined));
      setStatus("");
    } catch { if (!request.signal.aborted) setStatus("本次查询失败，可重试。"); }
  }
  const combinedStatus = status || assetsStatus;
  return <div className="space-y-2 text-xs pb-2">
    <div className="flex flex-wrap gap-x-4 gap-y-1">
      <button className={link} type="button" disabled={status==="查询中…"} onClick={()=>void searchBook()}>查本书用例</button>
      {localFileImport && <button className={link} type="button" disabled={assetsStatus==="联查本机词库中…"} onClick={onRefreshAssets}>刷新本机词库</button>}
    </div>
    {combinedStatus && <p role="status" className={muted}>{combinedStatus}</p>}
    {hits && (!hits.length ? <p className={muted}>本书可检索文字未命中。</p> : <div className="space-y-2 max-h-44 overflow-auto">
      {hits.map((h,i)=><button type="button" key={i} className="block w-full text-left cursor-pointer break-words" onClick={(e) =>
        jump(h.page_num, h.bbox ?? null, "primary", h.ocr && h.phrase ? {
          phrase: h.phrase, ocrRevision: h.ocr.revision, quality: h.ocr.quality, search: true,
        } : (h.phrase || query.trim()) ? { phrase: h.phrase || query.trim(), search: true } : undefined, e.currentTarget)}>
        <span className={link}>
          {h.ocr
            ? `p.${h.page_num} · ${h.ocr.quality==="reviewed" ? "人工校订" : h.ocr.quality==="low" ? "低置信 OCR" : "OCR 待核对"}`
            : h.source_kind === "overlay_unmapped"
              ? `MD 精排 · p.${h.page_num}`
              : h.source_kind === "overlay_mapped"
                ? `PDF p.${h.page_num} · MD 精排`
                : h.source_kind === "markdown"
                  ? `MD · p.${h.page_num}`
                  : h.source_kind === "epub"
                    ? `EPUB · p.${h.page_num}`
                    : `p.${h.page_num} · 原生文字`}
        </span>
        <span className="line-clamp-2">{h.snippet}</span>
      </button>)}
    </div>)}
    {assets && (assets.bank.length > 0 || assets.lexicons.length > 0) && (
      <div className="space-y-2 break-words pt-1 border-t border-[var(--border-hairline)]">
        {assets.bank.map((t,i)=><article key={`b-${i}`} className="space-y-0.5 text-sm">
          <div className="flex gap-2 items-baseline justify-between">
            <b className="font-editorial">{t.standard_zh}</b>
            <span className={muted+" shrink-0"}>{t.source_file}</span>
          </div>
          <p className="font-term text-xs text-[var(--accent-gold)]">{t.original_terms.join(" · ")}</p>
          {t.notes && <p className="text-xs leading-relaxed">{t.notes}</p>}
        </article>)}
        {assets.lexicons.map((t,i)=><article key={`l-${i}`} className="space-y-0.5 text-xs">
          <div><b className="font-editorial">{t.headword}</b> · {t.lexicon_title} {t.pages}</div>
          <p className={muted+" leading-relaxed"}>{t.excerpt || "仅有索引，未取得正文。"}</p>
        </article>)}
      </div>
    )}
  </div>;
}

export function Dictionary({ book }: { book: string }) {
  const {
    dictionaryQuery: raw,
    dictionaryContext,
    activeEditionId,
    compareEditionId,
    panes,
    setDictionaryQuery: select,
    setDictionaryContext,
    jumpToPage,
    prelude,
  } = useReaderStore();
  const terms = personal(s=>s.terms);
  const q = raw.trim();
  const [panelTab, setPanelTab] = useState<"search" | "manage" | "packs" | "audit">("search");
  const results = lookup(q, terms, prelude?.glossary ?? []);
  const [limit, setLimit] = useState(40);
  const [assets, setAssets] = useState<AssetLookup>();
  const [assetsStatus, setAssetsStatus] = useState("");
  const [packsRevision, setPacksRevision] = useState(0);
  const [manualTick, setManualTick] = useState(0);
  useEffect(()=>setLimit(40),[q]);
  useEffect(()=>{ if (raw) setPanelTab("search"); },[raw]);
  useEffect(() => {
    if (!localFileImport || q.length < 2) {
      setAssets(undefined);
      setAssetsStatus("");
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(async () => {
      setAssetsStatus("联查本机词库中…");
      try {
        const res = await api.dictionaryAssets(q, controller.signal);
        if (!controller.signal.aborted) {
          setAssets(res);
          setAssetsStatus("");
        }
      } catch {
        if (!controller.signal.aborted) {
          setAssets(undefined);
          setAssetsStatus("本机词库联查失败，可点击重试。");
        }
      }
    }, 250);
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [q, packsRevision, manualTick]);
  const assetCount = (assets?.bank.length ?? 0) + (assets?.lexicons.length ?? 0);
  const totalCount = results.length + assetCount;
  return <section aria-label="离线词典" className="min-h-0 flex-1 flex flex-col">
    <div className="px-3 pt-3 pb-1 space-y-2 text-sm border-b border-[var(--border-hairline)]">
      <input type="search" className={field} aria-label="检索术语" placeholder="输入中文、原词或别名…" value={raw} maxLength={100}
        onChange={e=>{setDictionaryContext(null);select(e.target.value);setPanelTab("search");}}/>
      <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
        <span className={muted}>{q ? totalCount + " 条匹配" : "星注简释 · " + basics.length + " 条"}</span>
        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
          <button
            type="button"
            data-book-term-audit-tab="true"
            className={link + " whitespace-nowrap"}
            aria-expanded={panelTab === "audit"}
            onClick={() => setPanelTab((cur) => (cur === "audit" ? "search" : "audit"))}
          >
            {panelTab === "audit" ? "返回查词" : "整书体检"}
          </button>
          {localFileImport && (
            <button
              type="button"
              data-term-packs-tab="true"
              className={link + " whitespace-nowrap"}
              aria-expanded={panelTab === "packs"}
              onClick={() => setPanelTab((cur) => (cur === "packs" ? "search" : "packs"))}
            >
              {panelTab === "packs" ? "返回查词" : "词典包"}
            </button>
          )}
          <button type="button" className={link + " whitespace-nowrap"} aria-expanded={panelTab === "manage"} onClick={()=>setPanelTab(cur => cur === "manage" ? "search" : "manage")}>
            {panelTab === "manage" ? "返回查词" : "个人词库 · " + terms.length}
          </button>
        </div>
      </div>
    </div>
    <div key={panelTab === "search" ? raw : panelTab} className="flex-1 min-h-0 overflow-auto">
      {panelTab === "audit" ? <BookTermAuditPanel bookId={book} personalTerms={terms} /> : panelTab === "packs" ? <TermPacksPanel onChanged={() => setPacksRevision((n) => n + 1)} /> : panelTab === "manage" ? <PersonalTerms query={q} select={value=>{select(value);setPanelTab("search");}}/> : <div className="px-3 divide-y divide-[var(--border-hairline)]">
        {q && (
          <div className="pt-2">
            <TermContextCard
              bookId={book}
              query={q}
              sourceEditionId={dictionaryContext?.sourceEditionId ?? activeEditionId}
              sourceSegmentId={dictionaryContext?.sourceSegmentId}
              sourcePageNum={dictionaryContext?.sourcePageNum ?? panes.primary.currentPage}
              targetEditionId={dictionaryContext?.targetEditionId ?? compareEditionId ?? undefined}
              variant="sidebar"
            />
            <Sources query={q} book={book} assets={assets} assetsStatus={assetsStatus} onRefreshAssets={() => setManualTick((n) => n + 1)}/>
          </div>
        )}
        {!results.length && !assetCount && assetsStatus !== "联查本机词库中…" && <p className={muted+" py-4"}>暂未收录。可换用原词、查本书用例或添加个人词条。</p>}
        {results.slice(0,limit).map((t,i)=><article key={i} className="py-3 space-y-1 text-sm break-words">
          <div className="flex gap-2 items-baseline justify-between">
            <b className="font-editorial">{t.zh}</b>
            <span className={muted+" shrink-0"}>{t.source}</span>
          </div>
          <p className="font-term text-[var(--accent-gold)]">{t.forms.join(" · ")}</p>
          <p className="leading-relaxed">{t.gloss}</p>
          {t.book && <div className="flex flex-wrap gap-2 items-center">
            <EvidenceBadge tier={t.book.evidence_tier} compact/>
            {Array.from(new Set([t.book.first_page,...(t.book.key_pages ?? [])])).filter(p=>p>0).map(p=>
              <PageAnchor key={p} pageNum={p} onJump={(n, el) => jumpToPage(n, null, "primary", { phrase: t.zh, altPhrases: t.forms, search: true }, el)}/>)}
          </div>}
        </article>)}
        {results.length > limit && <button className={link+" py-3"} type="button" onClick={()=>setLimit(limit+40)}>显示更多词条</button>}
      </div>}
    </div>
  </section>;
}
