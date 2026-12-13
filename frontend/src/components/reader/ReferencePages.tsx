import { useEffect, useRef, useState } from "react";
import type { PDFDocumentProxy, RenderTask } from "pdfjs-dist";
import type { PageBlock } from "../../types/bookpack";
import { api } from "../../api/client";
import { action, field } from "./studyStyles";

type Destination = { n: number; top?: number; label: string };

async function internalLinks(doc: PDFDocumentProxy, n: number) {
  const source=await doc.getPage(n);
  const annotations=await source.getAnnotations({intent:"display"});
  const result: Destination[]=[];
  for (const item of annotations) {
    if (item.subtype!=="Link" || !item.dest || item.url || item.action) continue;
    try {
      const dest=typeof item.dest==="string" ? await doc.getDestination(item.dest) : item.dest;
      if (!Array.isArray(dest) || !dest.length) continue;
      const index=typeof dest[0]==="number" ? dest[0] : await doc.getPageIndex(dest[0]);
      if (!Number.isInteger(index) || index<0 || index>=doc.numPages) continue;
      const y=dest[1]?.name==="XYZ" ? dest[3] : dest[1]?.name==="FitH" ? dest[2] : null;
      result.push({n:index+1,top:typeof y==="number"?y:undefined,label:"链接 "+(result.length+1)});
    } catch { /* Malformed link. Manual page preview remains available. */ }
  }
  return result;
}

function PageImage({ pdf, dest }: { pdf:PDFDocumentProxy; dest:Destination }) {
  const canvas=useRef<HTMLCanvasElement>(null);
  const viewport=useRef<HTMLDivElement>(null);
  const [message,setMessage]=useState("");
  useEffect(()=>{
    let cancelled=false;
    let job: RenderTask|undefined;
    const output=canvas.current!;
    const pane=viewport.current!;
    setMessage("正在载入原页…");
    void pdf.getPage(dest.n).then(async p=>{
      if (cancelled) return;
      const unit=p.getViewport({scale:1});
      const scale=Math.min(2,Math.sqrt(4000000/(unit.width*unit.height)));
      const view=p.getViewport({scale});
      output.width=Math.ceil(view.width);
      output.height=Math.ceil(view.height);
      job=p.render({canvas:output,viewport:view,canvasContext:output.getContext("2d")!});
      await job.promise;
      if (cancelled) return;
      setMessage("");
      const y=dest.top===undefined ? 0 : view.convertToViewportPoint(0,dest.top)[1]/view.height;
      pane.scrollTop=Math.max(0,y*output.clientHeight-40);
    }).catch(()=>{if(!cancelled)setMessage("无法预览该页，请返回正文核对原件。");});
    return ()=>{cancelled=true;job?.cancel();output.width=output.height=0;};
  },[pdf,dest]);
  return <>
    {message && <p role="status">{message}</p>}
    <div ref={viewport} className="max-h-[48vh] overflow-auto border border-[var(--border-hairline)]">
      <canvas ref={canvas} aria-label={"预览 PDF 第 "+dest.n+" 页"} className="block w-full"/>
    </div>
  </>;
}

export function ReferencePages({ book, page, pdf, labels }: {
  book:string; page:number; pdf:PDFDocumentProxy|null; labels:string[];
}) {
  const [footnotes,setFootnotes]=useState<PageBlock[]>();
  const [links,setLinks]=useState<Destination[]>([]);
  const [dest,setDest]=useState<Destination>();
  const [query,setQuery]=useState("");
  const [problem,setProblem]=useState("");
  const [unavailable,setUnavailable]=useState(false);
  useEffect(()=>{
    let live=true;
    setFootnotes(undefined);setUnavailable(false);setLinks([]);setDest(undefined);
    api.getPage(book,page).then(p=>{if(live)setFootnotes(p.blocks.filter(b=>b.kind==="footnote"));})
      .catch(()=>{if(live)setUnavailable(true);});
    if(pdf) internalLinks(pdf,page).then(list=>{if(live)setLinks(list);}).catch(()=>{if(live)setProblem("无法解析页内链接，请按页码预览。");});
    return ()=>{live=false;};
  },[book,page,pdf]);
  const title=(n:number)=>"PDF p."+n+(labels[n-1] && labels[n-1]!==String(n)?" · 页签 "+labels[n-1]:"");
  return <div className="space-y-3">
    <p>{title(page)} · 识别到的脚注</p>
    {footnotes?.map(b=><p key={b.block_id} className="whitespace-pre-wrap">{b.text}</p>)}
    <p className="text-xs text-[var(--text-secondary)]">{unavailable ? "逐页文本不可用，可查看原图。" :
      !footnotes ? "正在读取…" : !footnotes.length ? "未识别出独立脚注块。可按链接或页码查看原图。" :
      "脚注按版面推测，请核对原页。"} 关闭预览后正文位置不变。</p>
    <div className="flex gap-2 flex-wrap max-h-32 overflow-auto text-xs">
      <button className={action} onClick={()=>setDest({n:page,label:"本页"})}>本页原图</button>
      {links.map(l=><button key={l.label} className={action} onClick={()=>{setDest(l);setProblem("");}}>
        {l.label} → {title(l.n)}
      </button>)}
    </div>
    <form className="flex gap-2 flex-wrap text-xs" onSubmit={e=>{
      e.preventDefault();
      const q=query.trim();
      const n=/^\d+$/.test(q)?Number(q):labels.indexOf(q)+1;
      if (!pdf || !Number.isInteger(n) || n<1 || n>pdf.numPages) {setProblem("未找到该页，请输入有效的 PDF 页码或非数字页签。");return;}
      setProblem("");setDest({n,label:"手动定位"});
    }}>
      <input className={field+" flex-1"} aria-label="注释所在页" placeholder="PDF 页码或非数字页签" value={query} onChange={e=>setQuery(e.target.value)}/>
      <button className={action} disabled={!pdf || !query.trim()}>预览尾注页</button>
    </form>
    {labels.length>0 && <details className="text-xs">
      <summary className="cursor-pointer">按 PDF 内嵌页签定位（含印刷页数字）</summary>
      <div className="flex gap-2 flex-wrap max-h-32 overflow-auto mt-2">
        {labels.map((l,i)=>l && l===query.trim()?<button key={i} className={action} onClick={()=>{setProblem("");setDest({n:i+1,label:"页签"});}}>页签 {l} → PDF p.{i+1}</button>:null)}
        {!labels.includes(query.trim()) && <span>在上方输入框中填入页签。</span>}
      </div>
    </details>}
    {problem && <p role="alert">{problem}</p>}
    {pdf && dest && <>
      <div className="flex flex-wrap gap-2 items-center text-xs">
        <b className="mr-auto">{title(dest.n)}</b>
        <button className={action} disabled={dest.n<=1} onClick={()=>setDest({n:dest.n-1,label:"上一页"})}>预览上一页</button>
        <button className={action} disabled={dest.n>=pdf.numPages} onClick={()=>setDest({n:dest.n+1,label:"下一页"})}>预览下一页</button>
      </div>
      <PageImage pdf={pdf} dest={dest}/>
    </>}
  </div>;
}
