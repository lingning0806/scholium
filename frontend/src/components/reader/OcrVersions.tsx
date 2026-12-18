import { useState } from "react";
import { api } from "../../api/client";
import { useReaderStore } from "../../store/readerStore";
import type { PageOcr, OcrVersion } from "../../types/bookpack";
import { OcrRefinePanel } from "./OcrRefinePanel";
import { publishOcr } from "./usePageOcr";

const btn = "px-2 py-1.5 border rounded-sm cursor-pointer disabled:opacity-50";

export function onRevision(book: string, previous: PageOcr | null | undefined, data: PageOcr, edition = "primary") {
  publishOcr(book, data, edition);
  const state = useReaderStore.getState();
  if (state.activeBookId !== book || !previous || previous.revision === data.revision) return;
  if (state.activeSelection?.ocr_revision === previous.revision) state.setActiveSelection(null);
  state.bumpContentRevision();
  void state.refreshThreads(book).catch(() => {});
  if (edition === "primary" && state.prelude?.ocr_sources?.[data.page_num]) void state.refreshPrelude(book).catch(() => {});
}

export function OcrVersions({book, page, record, editionId = "primary"}: {book: string; page: number; record?: PageOcr | null; editionId?: string}) {
  const [lines, setLines] = useState<string[]>();
  const [versions, setVersions] = useState<OcrVersion[]>();
  const [refining, setRefining] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const jump = useReaderStore(s => s.jumpToPage);
  async function handle(edit?: {lines: string[]} | {version: string}) {
    setBusy(true);
    setError("");
    try {
      if (!edit) setVersions(await api.ocrVersions(book, page, editionId));
      else {
        const data = await api.reviseOcr(book, page, record?.revision ?? "", edit, editionId);
        onRevision(book, record, data, editionId);
        setLines(undefined);
        setVersions(undefined);
        setRefining(false);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "版本读取失败");
    } finally { setBusy(false); }
  }

  return <div className="space-y-2">
    <div className="flex flex-wrap gap-2">
      {record && <button className={btn} disabled={busy || refining} onClick={() =>
        setLines(lines ? undefined : record.lines.map(l => l.text))}>{lines ? "取消校订" : "逐行校订"}</button>}
      {record && <button className={btn} disabled={busy || !!lines} onClick={() => {
        setVersions(undefined);
        setRefining(!refining);
      }}>{refining ? "收起精读" : "裁片精读"}</button>}
      <button className={btn} disabled={busy || !!lines} onClick={() => {
        setRefining(false);
        versions ? setVersions(undefined) : void handle();
      }}>{versions ? "收起版本" : "识别版本"}</button>
    </div>
    {error && <p role="alert" className="text-[var(--accent-vermilion)]">{error}</p>}
    {refining && record && <OcrRefinePanel book={book} editionId={editionId} page={page} record={record} onAdopted={() => setRefining(false)}/>}
    {lines && record ? <div className="space-y-2">
      <p>请对照原图核对每一行。保存后整页标为人工校订，原版本仍保留。</p>
      {lines.map((text, i) => <div className="flex items-start gap-2" key={i}>
        <button onClick={() => jump(page,record.lines[i].bbox)} className="underline cursor-pointer">{i+1}</button>
        <textarea aria-label={"校订第 " + (i+1) + " 行"} value={text} rows={2} disabled={busy}
          className="w-full border rounded-sm p-1 text-sm bg-[var(--bg-canvas)]"
          onChange={e => setLines(lines.map((v,j) => i === j ? e.target.value : v))}/>
      </div>)}
      <button className={btn} disabled={busy || lines.some(l=>!l.trim())}
        onClick={() => handle({lines})}>确认已核对整页并保存</button>
    </div> : versions && <div className="space-y-2">
      {!versions.length && <p>暂无可用版本。</p>}
      {versions.map(({key,record:v}) => <details key={key}>
        <summary className="cursor-pointer">
          {v.corrected ? "人工校订" : v.refinement ? "裁片精读 · " + v.refinement.refiner : v.engine + " · " + v.language + " · " + Math.round(v.confidence*100) + "%"}
          {" · " + new Date(v.created_at).toLocaleString()}
          {record?.created_at === v.created_at && record?.revision === v.revision && " · 当前"}
        </summary>
        <div className="max-h-44 overflow-auto whitespace-pre-wrap my-2 select-text">{v.lines.map(l=>l.text).join("\n")}</div>
        <button className={btn} disabled={busy || (record?.created_at === v.created_at && record?.revision === v.revision)}
          onClick={() => handle({version:key})}>采用此版本</button>
      </details>)}
    </div>}
  </div>;
}
