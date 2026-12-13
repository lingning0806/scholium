import { useState } from "react";
import { Link2 } from "lucide-react";
import { api } from "../../api/client";
import type { HealthRun, SourceLink, SourcePreview } from "../../types/bookpack";

export type RelinkTask = (action: "relink", ids: string[], alertId: string,
  links: Record<string, SourceLink>) => Promise<void>;

export function sourceProblem(issue: string) {
  return issue === "pdf_missing" || issue === "pdf_changed" || issue === "unavailable";
}

const button = "inline-flex items-center gap-1.5 cursor-pointer rounded-sm border border-[var(--border-hairline)] px-3 py-1.5 disabled:opacity-50 disabled:cursor-default";

export function SourceRelink({ run, ids, alertId = "", busy, submit }: {
  run: HealthRun; ids: string[]; alertId?: string; busy: boolean; submit: RelinkTask;
}) {
  const [open, setOpen] = useState(false);
  const [input, setInput] = useState("");
  const [recursive, setRecursive] = useState(false);
  const [searching, setSearching] = useState(false);
  const [preview, setPreview] = useState<SourcePreview>();
  const [links, setLinks] = useState<Record<string, SourceLink>>({});
  const [error, setError] = useState("");
  if (!ids.length) return null;

  async function match() {
    setError("");
    setSearching(true);
    setPreview(undefined);
    try {
      const paths = input.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
      const data = await api.matchSources(run.run_id, alertId, ids, paths, recursive);
      setLinks(Object.fromEntries(data.results.filter(r => r.options.length === 1)
        .map(r => [r.book_id, r.options[0]])));
      setPreview(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : "匹配失败，请检查路径");
    } finally {
      setSearching(false);
    }
  }
  const picked = Object.keys(links).filter(id => ids.includes(id));
  return <div className="space-y-2">
    <button className={button} aria-expanded={open} disabled={busy}
      onClick={() => setOpen(!open)}>
      <Link2 size={13} />{open ? "收起原件匹配" : `重新关联原件（${ids.length}）`}
    </button>
    {open && <section aria-label="原件匹配" className="p-3 space-y-3 bg-[var(--bg-elevated)] border border-[var(--border-hairline)]">
      <p>输入本地 PDF 或目录的绝对路径，每行一个。仅匹配 SHA-256 完全一致的文件，不移动原件。</p>
      <textarea aria-label="候选原件路径" placeholder="粘贴文件或文件夹的完整路径，每行一个" rows={2} disabled={busy || searching}
        className="w-full border border-[var(--border-hairline)] px-2 py-1.5 font-index bg-[var(--bg-canvas)]"
        value={input} onChange={e => { setInput(e.target.value); setPreview(undefined); }} />
      <div className="flex gap-3 items-center flex-wrap">
        <label className="flex items-center gap-1">
          <input type="checkbox" checked={recursive} disabled={busy || searching}
            onChange={e => { setRecursive(e.target.checked); setPreview(undefined); }} />包含子目录
        </label>
        <button className={button} disabled={!input.trim() || busy || searching} onClick={match}>
          {searching ? "正在核对指纹…" : "按指纹匹配"}
        </button>
        {preview && <span>发现 {preview.scanned} 份 PDF · 核对指纹 {preview.hashed} 份 · 跳过 {preview.skipped} 项</span>}
      </div>
      {error && <p role="alert">{error}</p>}
      {preview && <>
        <div className="max-h-72 overflow-auto divide-y divide-[var(--border-hairline)]">
          {preview.results.map(({ book_id: id, title, previous, options, same_name }) =>
            <div key={id} className="py-2 space-y-1 break-all">
              <b>{title}</b>
              <p className="text-[var(--text-muted)]">原路径 · {previous}</p>
              {!options.length ? <span className="text-[var(--accent-vermilion)]">
                {same_name ? "同名 PDF 指纹不符，已拦截错版" : "未找到指纹一致的原件"}
              </span> : <>
                {options.length > 1 && <p>找到 {options.length} 份相同副本，请选定一个路径。</p>}
                {options.map(link => <label key={link.token} className="flex gap-2 items-center">
                  <input type="checkbox" disabled={busy} checked={links[id]?.token === link.token}
                    aria-label={`${title} 关联到 ${link.path}`}
                    onChange={e => {
                      const next = { ...links };
                      if (e.target.checked) next[id] = link;
                      else delete next[id];
                      setLinks(next);
                    }} />
                  <span>{link.path}</span>
                </label>)}
              </>}
            </div>)}
        </div>
        <button className={button + " bg-[var(--accent-gold)] text-white"} disabled={busy || !picked.length}
          onClick={() => submit("relink", picked, alertId, Object.fromEntries(picked.map(id => [id, links[id]])))}>
          确认关联并复查（{picked.length}）
        </button>
      </>}
    </section>}
  </div>;
}
