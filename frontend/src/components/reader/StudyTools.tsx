import { action, field, primary } from "./studyStyles";
import { useEffect, useImperativeHandle, useRef, useState, type Ref } from "react";
import type { PDFDocumentProxy } from "pdfjs-dist";
import { api } from "../../api/client";
import { useReaderStore } from "../../store/readerStore";
import { highlightEditionId, type HighlightItem, type SelectionContext, type StudyNote } from "../../types/bookpack";
import { usePageOcr } from "./usePageOcr";
import { PassageTranslation, type Version } from "./PassageTranslation";
import { ReferencePages } from "./ReferencePages";

type Section = "选段翻译" | "记录想法" | "脚注与尾注" | "全书笔记";
export interface StudyDraftPrefill {
  note?: string;
  kind?: StudyNote["kind"];
  locator?: string;
}
export type StudyHandle = (
  section: Section,
  selection?: SelectionContext,
  prefill?: StudyDraftPrefill
) => void;
const kinds: StudyNote["kind"][] = ["摘录","疑问","解释","假说","反例","待核查","译文"];
function reference(item: HighlightItem, labels: string[], shortLabel?: string) {
  const edId = highlightEditionId(item);
  const label = edId === "primary" ? (item.study?.page_label || labels[item.page_num-1]) : item.study?.page_label;
  return [shortLabel ? `${shortLabel} p.${item.page_num}` : "PDF p." + item.page_num,
    label && label !== String(item.page_num) ? "页签 " + label : "",
    item.study?.locator, item.ocr_revision ? "OCR 转写 · " + item.ocr_revision.slice(0,8) : ""].filter(Boolean).join(" · ");
}

function Notebook({ close, labels }: { close: () => void; labels: string[] }) {
  const { manifest, editions, activeEditionId, highlights, refreshHighlights, jumpToPage, jumpToEditionPage } = useReaderStore();
  const [query,setQuery] = useState("");
  const [kind,setKind] = useState("");
  const [editing,setEditing] = useState<HighlightItem>();
  const [text,setText] = useState("");
  const [error,setError] = useState("");
  const [busy,setBusy] = useState(false);
  if (!manifest) return null;
  const book = manifest;
  const shortByEdition = new Map(editions.map(e => [e.edition_id, e.short_label]));
  const items = highlights.slice().sort((a,b)=>{
    const ea = highlightEditionId(a);
    const eb = highlightEditionId(b);
    if (ea !== eb) return ea === "primary" ? -1 : eb === "primary" ? 1 : ea.localeCompare(eb);
    return a.page_num - b.page_num;
  });
  const category = (h: HighlightItem) => h.study?.kind || (h.note ? "页批注" : "高亮");
  const itemShort = (h: HighlightItem) => {
    const eid = highlightEditionId(h);
    return eid === "primary" ? undefined : (shortByEdition.get(eid) ?? eid);
  };
  const visible = items.filter(h=>(!kind || category(h)===kind) &&
    [h.text,h.note,h.study?.translation,reference(h,labels,itemShort(h))].join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  function download() {
    const lines = ["# " + book.title, "", book.authors.join("、"), "PDF SHA-256 · " + book.primary_doc.sha256];
    const quote = (s:string) => s.split(/\r?\n/).map(line=>"> "+line).join("\n");
    for (const h of items) {
      lines.push("", "## "+category(h)+" · "+reference(h,labels,itemShort(h)), "", h.created_at);
      if (h.text) lines.push("", h.ocr_revision ? "OCR 选段，引用前请核对原图" : "原文摘录", "", quote(h.text));
      if (h.study?.translation) lines.push("", "模型译文 · "+h.study.target+" · "+h.study.translated_by, "",quote(h.study.translation));
      if (h.note) lines.push("", "我的笔记", "", h.note);
    }
    const a=document.createElement("a");
    a.download=book.book_id+"-笔记.md";
    a.href=URL.createObjectURL(new Blob([lines.join("\n")],{type:"text/markdown;charset=utf-8"}));
    a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),10000);
  }
  async function change(h: HighlightItem, remove=false) {
    if (remove && !window.confirm("确定移除这条记录和对应高亮？")) return;
    setError(""); setBusy(true);
    try {
      if (remove) await api.deleteHighlight(book.book_id,h.highlight_id);
      else await api.reviseNote(book.book_id,h,text.trim());
      setEditing(undefined);
      await refreshHighlights(book.book_id);
    } catch (err) { setError(err instanceof Error ? err.message : "操作未完成，请重新打开书目核对。"); }
    finally { setBusy(false); }
  }
  return <div className="space-y-3">
    <div className="flex flex-wrap gap-2">
      <input type="search" className={field+" flex-1"} placeholder="搜索原文、译文、笔记或出处" aria-label="检索笔记" value={query} disabled={!!editing} onChange={e=>setQuery(e.target.value)}/>
      <select aria-label="筛选笔记" className={field} value={kind} disabled={!!editing} onChange={e=>setKind(e.target.value)}>
        <option value="">全部类型</option>
        {[...kinds,"高亮","页批注"].map(k=><option key={k}>{k}</option>)}
      </select>
      <button className={action} onClick={download} disabled={!items.length}>导出全书笔记 Markdown</button>
    </div>
    {error && <p role="alert">{error}</p>}
    {!visible.length && <p>暂无匹配记录。选中原文后点「笔记」，可连同出处一起保存。</p>}
    {visible.map(h=><article key={h.highlight_id} className="py-3 border-t border-[var(--border-hairline)] space-y-2 break-words">
      <div className="flex gap-2 items-center flex-wrap text-xs">
        <b>{category(h)}</b>
        <button className="mr-auto underline cursor-pointer text-[var(--accent-gold)]" onClick={()=>{
          close();
          const eid = highlightEditionId(h);
          if (eid !== activeEditionId) {
            void jumpToEditionPage(eid, h.page_num);
          } else {
            jumpToPage(h.page_num, h.rects[0] ?? null);
          }
        }}>{reference(h,labels,itemShort(h))}</button>
        <button className={action} disabled={!!editing || busy} onClick={()=>{setEditing(h);setText(h.note);}}>编辑笔记</button>
        <button className={action} disabled={!!editing || busy} onClick={()=>void change(h,true)}>移除记录</button>
      </div>
      {h.text && <blockquote className="border-l-2 border-[var(--accent-gold)] pl-3 whitespace-pre-wrap">{h.text}</blockquote>}
      {h.study?.translation && <p className="whitespace-pre-wrap text-[var(--text-secondary)]">模型译文 · {h.study.translated_by}{"\n"}{h.study.translation}</p>}
      {editing?.highlight_id===h.highlight_id ? <>
        <textarea className={field+" w-full"} aria-label="修订笔记" value={text} disabled={busy} onChange={e=>setText(e.target.value)}/>
        <button className={primary} disabled={!text.trim() || busy} onClick={()=>void change(editing)}>保存修改</button>
        <button className={action} disabled={busy} onClick={()=>setEditing(undefined)}>取消</button>
      </> : h.note && <p className="whitespace-pre-wrap">{h.note}</p>}
    </article>)}
  </div>;
}

export function StudyTools({ control, pdf, page, connect }: {
  control: Ref<StudyHandle>; pdf: PDFDocumentProxy | null; page: number; connect: () => void;
}) {
  const { manifest, activeEditionId, refreshHighlights } = useReaderStore();
  const dialog=useRef<HTMLDialogElement>(null);
  const [section,setSection]=useState<Section>("全书笔记");
  const [selected,setSelected]=useState<SelectionContext>();
  const [labels,setLabels]=useState<string[]>([]);
  const [kind,setKind]=useState<StudyNote["kind"]>("解释");
  const [locator,setLocator]=useState("");
  const [note,setNote]=useState("");
  const [translation,setTranslation]=useState<Version>();
  const [saving,setSaving]=useState(false);
  const [notice,setNotice]=useState("");
  const [opened,setOpened]=useState(false);
  const n=selected?.page_num ?? page;
  const selectedEdition = selected?.edition_id ?? activeEditionId;
  const {record}=usePageOcr(selected?.ocr_revision ? manifest?.book_id ?? null : null,n,selectedEdition);
  useEffect(()=>{
    let live=true;
    if (pdf) void pdf.getPageLabels().then(l=>{if(live)setLabels(l || []);}).catch(()=>{});
    return ()=>{live=false;};
  },[pdf]);
  useImperativeHandle(control,()=> (next,selection,prefill)=>{
    if (saving) return;
    if (selection && selection !== selected) {
      if ((note || locator || translation) && !window.confirm("当前有未保存的研读内容，放弃并切换选段？")) return;
      setSelected(selection);
      setNote(prefill?.note ?? "");
      setLocator(prefill?.locator ?? "");
      setTranslation(undefined);
      setKind(prefill?.kind ?? "摘录");
    } else if (prefill) {
      if (prefill.note !== undefined) setNote(prefill.note);
      if (prefill.locator !== undefined) setLocator(prefill.locator);
      if (prefill.kind !== undefined) setKind(prefill.kind);
    }
    setSection(next); setOpened(true); setNotice("");
    dialog.current?.showModal();
  },[note,locator,translation,selected,saving]);
  if (!manifest) return null;
  const book=manifest.book_id;
  const close=()=>dialog.current?.close();
  async function save() {
    if (saving || !selected) return;
    setSaving(true); setNotice("");
    try {
      await api.addHighlight(book,{
        doc_slot:selected.doc_slot,
        edition_id:selectedEdition !== "primary" ? selectedEdition : undefined,
        page_num:n, text:selected.selected_text, rects:selected.rects,
        ocr_revision:selected.ocr_revision, note:note.trim(),
        study:{kind, page_label: selectedEdition === "primary" ? (labels[n-1] || "").slice(0,160) : "", locator:locator.trim(), translation:translation?.translation || "",
          translated_by:translation ? translation.provider+" / "+translation.model : "",target:translation?.target || ""},
      });
      setNote(""); setLocator(""); setTranslation(undefined); setSelected(undefined);
      setSection("全书笔记"); setNotice("已保存。点击页码可回到原文。");
      await refreshHighlights(book);
    } catch { setNotice("未能确认保存，请先查看全书笔记，避免重复添加。"); }
    finally { setSaving(false); }
  }
  const ocrBlocked=!!selected?.ocr_revision && (record?.revision!==selected.ocr_revision || record?.quality==="low");
  return <dialog ref={dialog} aria-label="研读工具" onClose={e=>{if(e.currentTarget===e.target)setOpened(false);}}
    className="m-auto w-[min(820px,94vw)] max-h-[88vh] rounded-md text-sm bg-[var(--bg-elevated)] text-[var(--text-primary)] shadow-xl backdrop:bg-black/30">
    <div className="sticky top-0 flex items-center flex-wrap gap-2 border-b border-[var(--border-hairline)] px-4 py-3 bg-[var(--bg-elevated)] z-10">
      {(["选段翻译","记录想法","脚注与尾注","全书笔记"] as Section[]).map(s=>
        <button key={s} className={s===section ? primary : action} onClick={()=>{setSection(s);setNotice("");}}>{s}</button>)}
      <button className="ml-auto cursor-pointer underline" onClick={close}>回到正文</button>
    </div>
    <div className="p-5 leading-relaxed space-y-3">
      {notice && <p role="status">{notice}</p>}
      {opened && section==="全书笔记" && <Notebook labels={labels} close={close}/>}
      {section==="脚注与尾注" && opened && <ReferencePages book={book} page={page} pdf={pdf} labels={labels}/>}
      {!selected && (section==="选段翻译" || section==="记录想法") &&
        <p>在 PDF 正文中选中一个词、句子或段落，再点「翻译」或「笔记」。扫描页需先完成本地识别。</p>}
      {selected && <div hidden={section==="脚注与尾注" || section==="全书笔记"} className="space-y-3">
        <p className="text-xs text-[var(--text-secondary)]">PDF p.{n} {labels[n-1] && " · 页签 "+labels[n-1]} · {selected.ocr_revision ? ocrBlocked ? "识别版本已变或置信度低，请先核对原图" : record?.corrected ? "人工校订" : "OCR 待核对" : "文字层选段"}</p>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <blockquote className="font-editorial text-base border-l-2 pl-3 border-[var(--accent-gold)] whitespace-pre-wrap break-words max-h-[40vh] overflow-auto">{selected.selected_text}</blockquote>
          <div hidden={section!=="选段翻译" && !translation}>
            <PassageTranslation key={JSON.stringify([n,selected.selected_text,selected.ocr_revision])} selection={selected}
              blocked={ocrBlocked} value={translation} onResult={v=>{setTranslation(v);if(!v && kind==="译文")setKind("摘录");}} configure={()=>{close();connect();}}/>
          </div>
        </div>
        {section==="记录想法" ? <>
          <div className="flex flex-wrap gap-2">
            <select disabled={saving} aria-label="笔记类型" className={field} value={kind} onChange={e=>setKind(e.target.value as StudyNote["kind"])}>
              {kinds.map(k=><option key={k} disabled={k==="译文" && !translation}>{k}</option>)}
            </select>
            <input className={field+" flex-1"} disabled={saving} aria-label="原书定位" placeholder="原书页码或标准编号（选填，如 A 51 / B 75）" maxLength={160} value={locator} onChange={e=>setLocator(e.target.value)}/>
          </div>
          <textarea disabled={saving} aria-label="我的判断" className={field+" w-full"} rows={4} placeholder="写下自己的理解、依据或待核查的问题…" value={note} onChange={e=>setNote(e.target.value)}/>
          <button className={primary} onClick={()=>void save()} disabled={saving || kind==="译文" && !translation || !["摘录","译文"].includes(kind) && !note.trim()}>保存到本书</button>
          <p className="text-xs text-[var(--text-secondary)]">保存原选段、位置、已有译文和笔记。未保存内容仅在本次精读期间保留。</p>
        </> : <button className={action} onClick={()=>{setKind(translation?"译文":"摘录");setSection("记录想法");}}>带入笔记</button>}
      </div>}
    </div>
  </dialog>;
}
