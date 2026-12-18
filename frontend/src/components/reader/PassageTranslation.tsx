import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { api } from "../../api/client";
import { useReaderStore } from "../../store/readerStore";
import type { ModelTarget, SelectionContext } from "../../types/bookpack";
import { endpoint } from "./modelAdvice";
import { modelOptions, ModelAdvice, ModelSelect, modelLabel } from "./ReadingModels";
import { usePersonalTerms } from "./Dictionary";
import { basics, normalize } from "./terms";
import { action, field, primary } from "./studyStyles";

export type Version = ModelTarget & {target:string; translation:string};
type Pair = { original: string; preferred: string; source: string };

export function PassageTranslation({ selection, blocked, value, onResult, configure }: {
  selection:SelectionContext; blocked:boolean; value?:Version;
  onResult:(v:Version|undefined)=>void; configure:()=>void;
}) {
  const { aiConfig, providerOverride, modelPresets, harnessCatalog, geminiConfigured, prelude, activeBookId } = useReaderStore();
  const live=useRef(false);
  useLayoutEffect(()=>{
    live.current=true;
    return ()=>{live.current=false;};
  },[]);
  const [chosen,setChosen]=useState<ModelTarget>();
  const [target,setTarget]=useState("简体中文");
  const [picked,setPicked]=useState<Pair[]>([]);
  const [busy,setBusy]=useState(false);
  const [notice,setNotice]=useState("");
  const personal=usePersonalTerms();
  const matches=useMemo(()=>{
    const text=normalize(selection.selected_text);
    const found: Pair[]=[];
    const book=prelude?.glossary.map(t=>({forms:[t.original_term],zh:t.standard_zh})) ?? [];
    for(const [source,terms] of [["个人词库",personal],["本书术语",book],["星注简释",basics]] as const) {
      for(const term of terms) {
        const form=term.forms.find(s=>{
          const key=normalize(s);
          if (!key || !text.includes(key)) return false;
          if (/\p{Script=Han}/u.test(key)) return true;
          const literal=key.replace(/[.*+?^$()|[\]{}\\]/g,"\\$&");
          return new RegExp("(?<![\\p{L}\\p{N}])"+literal+"(?![\\p{L}\\p{N}])","u").test(text);
        });
        if(form && form!==term.zh && !found.some(f=>f.original===form && f.preferred===term.zh))
          found.push({source, original:form, preferred:term.zh});
      }
    }
    return found;
  },[selection.selected_text,personal,prelude]);
  if (!aiConfig || !activeBookId) return <p>模型配置暂不可用。仍可查词或记录笔记。</p>;
  const options=modelOptions(aiConfig,modelPresets,harnessCatalog);
  const model=chosen ?? {provider:aiConfig.qa_provider,model:aiConfig.qa_model};
  const actual:ModelTarget=providerOverride==="mock" ? {provider:"mock",model:"mock-scholar"} : model;
  const mock=actual.provider==="mock";
  const unavailable=actual.provider==="disabled" || (actual.provider==="gemini" && !geminiConfigured) ||
    (!!providerOverride && providerOverride!==actual.provider);
  const destination=endpoint(actual,aiConfig)?.origin ??
    (actual.provider==="gemini" ? "Google 官方 API" : modelLabel(actual));
  async function translate() {
    if (!activeBookId || blocked || unavailable || busy) return;
    setBusy(true); setNotice("");
    try {
      const result=await api.translate(activeBookId,{ ...actual, text:selection.selected_text,
        page_num:selection.page_num, ocr_revision:selection.ocr_revision, target,
        edition_id:selection.edition_id, segment_id:selection.segment_id,
        terms:picked.map(({original,preferred})=>({original,preferred})) });
      // Discard a late reply if the reader saved this note or selected another passage.
      if (!live.current) return;
      if (result.provider==="mock") setNotice("模拟请求已完成。当前环境没有生成真实译文。");
      else onResult({...result,target});
    } catch(err) { setNotice(err instanceof Error ? err.message : "翻译失败"); }
    finally { setBusy(false); }
  }
  return <div className="space-y-3 min-w-0">
    {value && <div className="space-y-1">
      <p className="text-xs text-[var(--accent-gold)]">模型译文 · {value.target} · {modelLabel(value)}</p>
      <p className="whitespace-pre-wrap max-h-[40vh] overflow-auto break-words">{value.translation}</p>
      <button className="underline cursor-pointer text-xs" onClick={()=>onResult(undefined)}>移除译文</button>
    </div>}
    <fieldset disabled={busy} className="space-y-2 min-w-0">
      <div className="flex flex-wrap gap-2">
        <select className={field} value={target} aria-label="译入语言" onChange={e=>{setTarget(e.target.value);setPicked([]);setNotice("");}}>
          {["简体中文","English","Deutsch","Français"].map(l=><option key={l}>{l}</option>)}
        </select>
        <div className="min-w-0 flex-1">
          <ModelSelect label="翻译模型" value={chosen} fallback={mock?"离线模拟":"默认 · "+modelLabel(model)}
            options={options} disabled={!!providerOverride && mock} onChange={m=>{setChosen(m);setNotice("");}}/>
        </div>
      </div>
      <ModelAdvice task="translation" target={actual} options={options} ocr={!!selection.ocr_revision}
        disabled={busy} select={m=>{setChosen(m);setNotice("");}}/>
      {target==="简体中文" && matches.length>0 && <details>
        <summary className="cursor-pointer">可用译名 {matches.length} · 已选 {picked.length}</summary>
        <div className="max-h-40 overflow-auto">
          {matches.map((p,i)=>{
            const checked=picked.some(t=>t.original===p.original && t.preferred===p.preferred);
            return <label key={i} className="flex items-center gap-2 break-words text-xs my-2">
              <input type="checkbox" checked={checked} disabled={!checked && picked.length>=24}
                onChange={e=>{
                  const others=picked.filter(t=>normalize(t.original)!==normalize(p.original));
                  setPicked(e.target.checked?[...others,p]:others);
                }}/>
              {p.original} → {p.preferred} · {p.source}
            </label>;
          })}
        </div>
      </details>}
      <p className="text-xs break-all text-[var(--text-secondary)]">
        {unavailable ? "该服务未连接或与环境不符，请更换模型或设置连接。" : mock
          ? "离线模拟只核对选段和请求，不生成译文。" :
          "确认后将选段、来源类型和勾选的译名交给 "+destination+"。外部服务可能计费，请勿发送敏感材料。"}
      </p>
      {selection.selected_text.length>8000 && <p>请分段选择，每次最多 8000 个字符。</p>}
      <button className={primary} disabled={blocked || unavailable || selection.selected_text.length>8000}
        onClick={()=>void translate()}>{busy?"处理中…":mock?"模拟翻译请求":value?"确认重新翻译":"确认翻译"}</button>
      {!mock && <button className={action+" ml-2"} onClick={configure}>设置连接</button>}
    </fieldset>
    {notice && <p role="status" className="text-xs">{notice}</p>}
  </div>;
}
