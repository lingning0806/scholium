import { useEffect, useRef, useState } from "react";
import { create } from "zustand";
import { api, localFileImport } from "../../api/client";
import { useReaderStore } from "../../store/readerStore";
import type { SearchHit } from "../../types/bookpack";
import { EvidenceBadge, PageAnchor } from "../common/EvidenceBadge";
import { BookTermAuditPanel } from "./BookTermAuditPanel";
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
    className="block w-full cursor-pointer text-left py-2 px-3 border border-[var(--border-hairline)] rounded-sm bg-[var(--bg-elevated)] text-[var(--text-primary)]">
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

function Sources({ query, book }: { query: string; book: string }) {
  const jump = useReaderStore(s => s.jumpToPage);
  const [hits, setHits] = useState<SearchHit[]>();
  const [assets, setAssets] = useState<Awaited<ReturnType<typeof api.dictionaryAssets>>>();
  const [status, setStatus] = useState("");
  const control = useRef<AbortController | null>(null);
  useEffect(()=>()=>control.current?.abort(), []);
  async function search(inBook: boolean) {
    const request = new AbortController();
    control.current = request;
    setStatus("查询中…"); setAssets(undefined); setHits(undefined);
    try {
      if (inBook) setHits(await api.searchBook(book, query));
      else setAssets(await api.dictionaryAssets(query, request.signal));
      setStatus("");
    } catch { if (!request.signal.aborted) setStatus("本次查询失败，可重试。"); }
  }
  return <div className="space-y-2 text-xs">
    <div className="flex gap-4">
      <button className={link} type="button" disabled={status==="查询中…"} onClick={()=>void search(true)}>查本书用例</button>
      {localFileImport && <button className={link} type="button" disabled={status==="查询中…"} onClick={()=>void search(false)}>查本机挂载词库</button>}
    </div>
    <p role="status">{status}</p>
    {hits && (!hits.length ? <p>本书可检索文字未命中。</p> : <div className="space-y-2 max-h-44 overflow-auto">
      {hits.map((h,i)=><button type="button" key={i} className="block w-full text-left cursor-pointer break-words" onClick={(e) =>
        jump(h.page_num, h.bbox ?? null, "primary", h.ocr && h.phrase ? {
          phrase: h.phrase, ocrRevision: h.ocr.revision, quality: h.ocr.quality, search: true,
        } : (h.phrase || query.trim()) ? { phrase: h.phrase || query.trim(), search: true } : undefined, e.currentTarget)}>
        <span className={link}>p.{h.page_num} · {!h.ocr ? "原生文字" : h.ocr.quality==="reviewed" ? "人工校订" : h.ocr.quality==="low" ? "低置信 OCR" : "OCR 待核对"}</span>
        <span className="line-clamp-2">{h.snippet}</span>
      </button>)}
    </div>)}
    {assets && <div className="space-y-2 break-words max-h-52 overflow-auto">
      {!assets.bank.length && !assets.lexicons.length && <p>本机词库未挂载或未命中。</p>}
      {assets.bank.map((t,i)=><div key={i}><b>{t.standard_zh}</b> · {t.original_terms.join(" / ")}<p>{t.notes}</p><small>本机术语库 · {t.source_file}</small></div>)}
      {assets.lexicons.map((t,i)=><div key={i}><b>{t.headword}</b> · {t.lexicon_title} {t.pages}<p>{t.excerpt || "仅有索引，未取得正文。"}</p></div>)}
    </div>}
  </div>;
}

export function Dictionary({ book }: { book: string }) {
  const { dictionaryQuery: raw, setDictionaryQuery: select, jumpToPage, prelude } = useReaderStore();
  const terms = personal(s=>s.terms);
  const q = raw.trim();
  const [panelTab, setPanelTab] = useState<"search" | "manage" | "audit">("search");
  const results = lookup(q, terms, prelude?.glossary ?? []);
  const [limit, setLimit] = useState(40);
  useEffect(()=>setLimit(40),[q]);
  useEffect(()=>{ if (raw) setPanelTab("search"); },[raw]);
  return <section aria-label="离线词典" className="min-h-0 flex-1 flex flex-col">
    <div className="px-3 pt-3 pb-1 space-y-2 text-sm border-b border-[var(--border-hairline)]">
      <input type="search" className={field} aria-label="检索术语" placeholder="输入中文、原词或别名…" value={raw} maxLength={100}
        onChange={e=>{select(e.target.value);setPanelTab("search");}}/>
      <div className="flex items-center justify-between gap-2">
        <span className={muted}>{q ? results.length + " 条匹配" : "星注简释 · " + basics.length + " 条"}</span>
        <div className="flex items-center gap-3">
          <button
            type="button"
            data-book-term-audit-tab="true"
            className={link}
            aria-expanded={panelTab === "audit"}
            onClick={() => setPanelTab((cur) => (cur === "audit" ? "search" : "audit"))}
          >
            {panelTab === "audit" ? "返回查词" : "整书体检"}
          </button>
          <button type="button" className={link} aria-expanded={panelTab === "manage"} onClick={()=>setPanelTab(cur => cur === "manage" ? "search" : "manage")}>
            {panelTab === "manage" ? "返回查词" : "个人词库 · " + terms.length}
          </button>
        </div>
      </div>
    </div>
    <div key={panelTab === "search" ? raw : panelTab} className="flex-1 min-h-0 overflow-auto">
      {panelTab === "audit" ? <BookTermAuditPanel bookId={book} personalTerms={terms} /> : panelTab === "manage" ? <PersonalTerms query={q} select={value=>{select(value);setPanelTab("search");}}/> : <div className="px-3 divide-y divide-[var(--border-hairline)]">
        {q && <div className="pt-2"><Sources query={q} book={book}/></div>}
        {!results.length && <p className={muted+" py-4"}>暂未收录。可换用原词、查本书用例或添加个人词条。</p>}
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
