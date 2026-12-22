import { FolderOpen } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "../../api/client";

type Entry = {
  file: File;
  path: string;
  selected: boolean;
  status?: "新增" | "已复用" | "失败";
  error?: string;
};

const pageSize = 50;
const action = "cursor-pointer text-sm px-3 py-2 rounded-sm disabled:opacity-50 disabled:cursor-default";
const check = "accent-[var(--accent-gold)] cursor-pointer shrink-0";

export function fileSize(bytes: number) {
  if (bytes < 1024) return bytes + " 字节";
  if (bytes < 1048576) return Math.ceil(bytes / 1024) + " KB";
  if (bytes < 1073741824) return (bytes / 1048576).toFixed(1) + " MB";
  return (bytes / 1073741824).toFixed(2) + " GB";
}

export function FolderImport({ disabled, onImported }: { disabled: boolean; onImported: () => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [folder, setFolder] = useState<{ name: string; entries: Entry[] }>();
  if (!("webkitdirectory" in HTMLInputElement.prototype)) {
    return <span className="text-xs">当前浏览器不支持选择文件夹，请用 Edge 或 Chrome。</span>;
  }

  function preview(files: FileList) {
    if (!files.length) return;
    const entries: Entry[] = [];
    for (const file of files) {
      if (!/\.(pdf|epub|md|markdown)$/i.test(file.name)) continue;
      const path = file.webkitRelativePath.split("/").slice(1).join("/") || file.name;
      entries.push({ file, path, selected: true });
    }
    const collator = new Intl.Collator(undefined, { numeric: true });
    entries.sort((a, b) => Number(a.path.includes("/")) - Number(b.path.includes("/"))
      || collator.compare(a.path, b.path));
    setFolder({ name: files[0].webkitRelativePath.split("/")[0], entries });
  }

  return <>
    <input hidden disabled={disabled} type="file" multiple ref={input} {...{ webkitdirectory: "" }}
      onChange={e => {
        if (e.target.files) preview(e.target.files);
        e.target.value = "";
      }} />
    <button type="button" disabled={disabled} onClick={() => input.current?.click()}
      className={action + " inline-flex items-center gap-2 border border-[var(--border-hairline)] hover:bg-[var(--bg-surface)]"}>
      <FolderOpen size={16}/>选择文件夹
    </button>
    {folder && <FolderDialog {...folder} close={() => setFolder(undefined)} onImported={onImported}/>}
  </>;
}

function FolderDialog({ name, entries, close, onImported }: {
  name: string; entries: Entry[]; close: () => void; onImported: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const stop = useRef(false);
  const [rows, setRows] = useState(entries);
  const [nested, setNested] = useState(false);
  const [page, setPage] = useState(0);
  const [running, setRunning] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [active, setActive] = useState("");
  const [transfer, setTransfer] = useState(0);
  const [started, setStarted] = useState(false);

  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);

  const nestedCount = entries.filter(row => row.path.includes("/")).length;
  const scope = nested ? rows : rows.filter(row => !row.path.includes("/"));
  const selected = scope.filter(row => row.selected);
  const visible = started ? selected : scope;
  const pending = selected.filter(row => !row.status);
  const failed = selected.filter(row => row.status === "失败");
  const added = selected.filter(row => row.status === "新增").length;
  const reused = selected.length - pending.length - failed.length - added;
  const total = selected.reduce((sum, row) => sum + row.file.size, 0);

  async function run(queue: Entry[]) {
    if (running || !queue.length) return;
    stop.current = false;
    setStopping(false);
    setRunning(true);
    setStarted(true);
    setPage(0);
    const retry = new Set(queue);
    setRows(current => current.map(row => retry.has(row) ? { ...row, status: undefined, error: undefined } : row));
    try {
      // Keep only one browser transfer and one extraction in flight at a time.
      for (const { file, path } of queue) {
        if (stop.current) break;
        setActive(path);
        setTransfer(0);
        let status: Entry["status"];
        let error: string | undefined;
        try {
          if (!file.size) throw new Error("空文件，请先确认 PDF 已下载到本机。");
          const result = await api.importFile(file, { profile: "auto" }, setTransfer);
          status = result.already_exists ? "已复用" : "新增";
        } catch (err) {
          status = "失败";
          error = err instanceof Error ? err.message : "无法导入这本 PDF。";
        }
        setRows(current => current.map(row => row.file === file ? { ...row, status, error } : row));
      }
    } finally {
      setActive("");
      setRunning(false);
      onImported();
    }
  }

  return <dialog ref={dialog} aria-labelledby="folder-heading" onCancel={e => {
    e.preventDefault();
    if (!running) close();
  }} className="m-auto w-[min(640px,94vw)] max-h-[92vh] rounded-sm border border-[var(--border-hairline)] bg-[var(--bg-elevated)] text-[var(--text-primary)] shadow-xl backdrop:bg-black/35">
    <div className="p-5 space-y-4 text-sm">
      <h2 id="folder-heading" className="font-editorial font-semibold text-xl break-all">从文件夹导入{name && " · " + name}</h2>
      <p className="text-xs leading-relaxed text-[var(--text-secondary)]">
        仅将勾选的 PDF / EPUB 逐本复制到本机书库。原件只读，重复文件复用书包。不会自动生成导读。
      </p>
      {!started && <div className="flex flex-wrap gap-3 items-center justify-between">
        {!!scope.length && <label className="flex items-center gap-2 cursor-pointer">
          <input type="checkbox" className={check} checked={selected.length === scope.length}
            ref={el => { if (el) el.indeterminate = !!selected.length && selected.length < scope.length; }}
            onChange={e => {
              const all = e.target.checked;
              setRows(rows.map(row => nested || !row.path.includes("/") ? { ...row, selected: all } : row));
            }}/>全选（{scope.length}）
        </label>}
        {!!nestedCount && <label className="flex items-center gap-2 cursor-pointer">
          <input type="checkbox" className={check} checked={nested}
            onChange={e => { setNested(e.target.checked); setPage(0); }}/>包含子文件夹（另有 {nestedCount} 份）
        </label>}
      </div>}
      {started && <div role="status" className="space-y-2">
        <p>{running ? "正在导入" : pending.length ? "已暂停" : "处理完成"} · 新增 {added} · 复用 {reused} · 失败 {failed.length} · 待处理 {pending.length}</p>
        {running && <>
          <progress className="w-full block accent-[var(--accent-gold)]" aria-label="文件夹导入进度"
            max={selected.length} value={selected.length - pending.length}/>
          <p className="break-all text-xs">{active} · {transfer === 100 ? "核对指纹和解析中…" : transfer + "%"}</p>
        </>}
      </div>}
      {!visible.length ? <p className="py-4">{nestedCount ? "当前目录没有 PDF 或 EPUB，可勾选「包含子文件夹」。" : "没有找到 PDF 或 EPUB，请选择其他文件夹。"}</p> :
        <div key={page + "-" + nested + "-" + started} className="max-h-[38vh] overflow-auto border-y border-[var(--border-hairline)] divide-y divide-[var(--border-hairline)]">
          {visible.slice(page * pageSize, (page + 1) * pageSize).map(row =>
            <label key={row.path} className="flex items-center gap-3 py-2.5 pr-2 hover:bg-[var(--bg-surface)]">
              {!started && <input type="checkbox" aria-label={row.path} className={check} checked={row.selected}
                onChange={() => setRows(rows.map(r => r === row ? { ...r, selected: !r.selected } : r))}/>}
              <span className="flex-1 min-w-0 break-all">{row.path}
                {row.error && <span className="block text-xs text-[var(--accent-vermilion)]">{row.error}</span>}
              </span>
              <span className="text-xs text-[var(--text-secondary)]">{started ? row.status || (active === row.path ? "处理中" : "待处理") : fileSize(row.file.size)}</span>
            </label>)}
        </div>}
      {visible.length > pageSize && <div className="flex items-center justify-center text-xs gap-4">
        <button type="button" disabled={!page} onClick={() => setPage(page - 1)}>上一页</button>
        {page + 1} / {Math.ceil(visible.length / pageSize)}
        <button type="button" disabled={(page + 1) * pageSize >= visible.length} onClick={() => setPage(page + 1)}>下一页</button>
      </div>}
      <div className="flex items-center justify-end flex-wrap gap-2">
        {!started && !!scope.length && <span className="mr-auto text-xs">已选 {selected.length} 份 · {fileSize(total)}</span>}
        {running ? <button type="button" className={action} disabled={stopping}
          onClick={() => { stop.current = true; setStopping(true); }}>{stopping ? "正在完成当前文件…" : "当前文件完成后暂停"}</button> : <>
          <button type="button" className={action} onClick={close}>{started ? pending.length ? "结束本批" : "返回书架" : "取消"}</button>
          {!!scope.length && (!started || pending.length > 0 || failed.length > 0) &&
            <button type="button" className={action + " bg-[var(--border-heavy)] text-[var(--bg-canvas)]"}
              disabled={!selected.length} onClick={() => void run(pending.length ? pending : failed)}>
              {!started ? "导入所选" : pending.length ? "继续导入" : "重试失败项"}
            </button>}
        </>}
      </div>
    </div>
  </dialog>;
}
