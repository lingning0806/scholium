import { OcrAdvice, engineName, languageLabel } from "./OcrAdvice";
import { useEffect, useRef, useState } from "react";
import { create } from "zustand";
import { api, offlineTrial } from "../../api/client";
import { useReaderStore } from "../../store/readerStore";
import { highlightEditionId, type HighlightItem, type OcrEngine, type OcrEngines } from "../../types/bookpack";
import { useImeCompositionGuard } from "../../utils/ime";
import { registerNoteFlusher } from "../../utils/noteFlushRegistry";
import { OcrVersions, onRevision } from "./OcrVersions";
import { OcrProgress } from "./OcrProgress";
import { usePageOcr } from "./usePageOcr";

// Unsubmitted notes live only in this tab, outside the switching sidebar.
const useDrafts = create<{ byBook: Record<string, Record<number, string>> }>(() => ({ byBook: {} }));
const _inFlightPageFlushes = new Map<string, Promise<boolean>>();

export function discardNoteDrafts(book: string) {
  useDrafts.setState(({byBook}) => {
    const next = { ...byBook };
    for (const k of Object.keys(next)) {
      if (k === book || k.startsWith(`${book}::`)) delete next[k];
    }
    return { byBook: next };
  });
}

/** Flush an unsubmitted sidebar page-note draft even when PageNotes is unmounted (e.g. user switched back to QA). */
export async function flushPageNoteDraft(
  bookId: string,
  pageNum: number,
  editionId = "primary"
): Promise<boolean> {
  const draftKey = editionId === "primary" ? bookId : `${bookId}::${editionId}`;
  const raw = useDrafts.getState().byBook[draftKey]?.[pageNum] ?? "";
  const cleaned = raw.trim();
  if (!cleaned) return false;

  const lockKey = `${draftKey}::${pageNum}`;
  const existing = _inFlightPageFlushes.get(lockKey);
  if (existing) return existing;

  const task = (async () => {
    await api.addHighlight(bookId, {
      doc_slot: editionId === "companion" ? "companion" : "primary",
      edition_id: editionId !== "primary" ? editionId : undefined,
      page_num: pageNum,
      rects: [],
      text: "",
      note: cleaned,
    });
    useDrafts.setState(({ byBook }) => {
      if (byBook[draftKey]?.[pageNum] !== raw) return { byBook };
      const pages = { ...byBook[draftKey] };
      delete pages[pageNum];
      return { byBook: { ...byBook, [draftKey]: pages } };
    });
    await useReaderStore.getState().refreshHighlights(bookId);
    return true;
  })().finally(() => {
    _inFlightPageFlushes.delete(lockKey);
  });

  _inFlightPageFlushes.set(lockKey, task);
  return task;
}

// Session only. Never copy local engine paths into a bookpack or shared settings.
const preferences = new Map<string, {engine: OcrEngine; language: string}>();
const button = "border rounded-sm px-2.5 py-1.5 cursor-pointer disabled:opacity-50";
const field = "border rounded-sm px-2 py-1.5 min-w-0 bg-[var(--bg-canvas)] border-[var(--border-hairline)]";

export function PageNotes({ book, page, noText, editionId = "primary" }: { book: string; page: number; noText: boolean; editionId?: string }) {
  const { manifest, highlights, refreshHighlights, jumpToPage } = useReaderStore();
  const [engines, setEngines] = useState<OcrEngines>();
  const [engine, setEngine] = useState<OcrEngine>();
  const [language, setLanguage] = useState("");
  const [pending, setPending] = useState<number>();
  const { record: result, failed } = usePageOcr(book, page, editionId);
  const [versionRefresh, setVersionRefresh] = useState(0);
  const [message, setMessage] = useState("");
  const [saving, setSaving] = useState(false);
  const [noteError, setNoteError] = useState("");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editDraft, setEditDraft] = useState("");
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [itemBusy, setItemBusy] = useState(false);
  const [itemError, setItemError] = useState("");
  const editor = useRef<HTMLTextAreaElement>(null);
  const current = useRef(page);
  const viewport = useRef<HTMLElement>(null);
  const ime = useImeCompositionGuard();
  current.current = page;
  const draftKey = editionId === "primary" ? book : `${book}::${editionId}`;
  const notes = highlights.filter(h => h.page_num === page && highlightEditionId(h) === editionId && (h.note || h.study));
  const editStateRef = useRef({ editingId, editDraft, notes, itemBusy, book });
  editStateRef.current = { editingId, editDraft, notes, itemBusy, book };
  const draft = useDrafts(s => s.byBook[draftKey]?.[page] ?? "");
  function updateDraft(value: string, expected?: string) {
    useDrafts.setState(({byBook}) => {
      if (expected !== undefined && byBook[draftKey]?.[page] !== expected) return { byBook };
      const pages = { ...byBook[draftKey] };
      if (value) pages[page] = value;
      else delete pages[page];
      return { byBook: { ...byBook, [draftKey]: pages } };
    });
  }
  const text = result?.lines.map(line => line.text).join("\n") ?? "";

  function choose(id: OcrEngine, lang: string) {
    if (pending || !engines?.[id]?.includes(lang)) return;
    preferences.set(book, {engine: id, language: lang});
    setEngine(id);
    setLanguage(lang);
  }

  function detect() {
    setEngines(undefined);
    api.ocrEngines().then(list => {
      const first = (Object.keys(list) as OcrEngine[])[0];
      const saved = preferences.get(book);
      setEngines(list);
      if (saved && list[saved.engine]?.includes(saved.language)) {
        setEngine(saved.engine);
        setLanguage(saved.language);
      } else {
        setEngine(first);
        setLanguage(first ? list[first]![0] : "");
        if (saved && first) setMessage("上次使用的本地引擎或语言不可用，请核对当前选项。");
      }
    }).catch(() => { setEngines({}); setEngine(undefined); });
  }
  const activeDoc =
    editionId === "primary"
      ? manifest?.primary_doc
      : manifest?.editions?.find(e => e.edition_id === editionId)?.doc;
  const [expanded, setExpanded] = useState(false);
  const isEpub = activeDoc?.source_type === "epub" || activeDoc?.source_type === "markdown";
  const nativeOnly = !isEpub && !noText && !activeDoc?.textless_pages?.length;
  const showOcr = !isEpub && (!nativeOnly || expanded);
  useEffect(() => {
    if (showOcr) detect();
  }, [showOcr, editionId]);
  useEffect(() => {
    if (viewport.current) viewport.current.scrollTop = 0;
    setMessage("");
    setNoteError("");
    setEditingId(null);
    setConfirmDeleteId(null);
    setItemError("");
  }, [book, page, editionId]);

  useEffect(() => {
    return registerNoteFlusher(async () => {
      const st = editStateRef.current;
      if (!st.editingId || st.itemBusy) return false;
      const target = st.notes.find((n) => n.highlight_id === st.editingId);
      const cleaned = st.editDraft.trim();
      if (!target || !cleaned || cleaned === target.note) return false;
      await api.reviseNote(st.book, target, cleaned);
      setEditingId(null);
      await refreshHighlights(st.book);
      return true;
    });
  }, [refreshHighlights]);

  async function recognize() {
    if (pending || !engine || !language) return;
    setPending(page);
    setMessage("");
    try {
      const data = await api.recognizePage(book, page, engine, language, !!result, editionId);
      onRevision(book, result, data, editionId);
      setVersionRefresh(v => v+1);
      if (data.corrected && current.current === page) setMessage("新识别结果已另存至「识别版本」，当前仍使用人工校订。");
    } catch (e) {
      if (current.current === page) setMessage(e instanceof Error ? e.message : "本页识别失败");
    } finally {
      setPending(undefined);
    }
  }

  async function saveNote() {
    if (!draft.trim() || saving) return;
    setSaving(true);
    setNoteError("");
    try {
      await api.addHighlight(book, {
        doc_slot: editionId === "companion" ? "companion" : "primary",
        edition_id: editionId !== "primary" ? editionId : undefined,
        page_num: page,
        rects: [],
        text: "",
        note: draft.trim(),
      });
      updateDraft("", draft);
      await refreshHighlights(book).catch(() => {
        if (current.current === page) setNoteError("批注已保存，请重新打开本书查看。");
      });
    } catch {
      if (current.current === page) setNoteError("未能确认保存，草稿仍在。请检查连接和已有笔记。");
    } finally {
      setSaving(false);
    }
  }

  async function saveItemEdit(item: HighlightItem) {
    if (itemBusy) return;
    const cleaned = editDraft.trim();
    if (!cleaned && !item.text.trim()) {
      setItemError("页批注内容不能为空。");
      return;
    }
    setItemBusy(true);
    setItemError("");
    try {
      await api.reviseNote(book, item, cleaned);
      setEditingId(null);
      await refreshHighlights(book);
    } catch (err) {
      setItemError(err instanceof Error ? err.message : "修订失败，请重试。");
    } finally {
      setItemBusy(false);
    }
  }

  async function removeItem(item: HighlightItem) {
    if (itemBusy) return;
    setItemBusy(true);
    setItemError("");
    try {
      await api.deleteHighlight(book, item.highlight_id);
      setConfirmDeleteId(null);
      if (editingId === item.highlight_id) setEditingId(null);
      await refreshHighlights(book);
    } catch (err) {
      setItemError(err instanceof Error ? err.message : "删除失败，请重试。");
    } finally {
      setItemBusy(false);
    }
  }

  return (
    <section ref={viewport} className="overflow-auto min-h-0 p-4 text-xs space-y-4 leading-relaxed" aria-label="本页识别与笔记">
      {nativeOnly && <button type="button" aria-expanded={expanded}
        className="cursor-pointer text-[var(--text-secondary)] underline underline-offset-4"
        onClick={()=>setExpanded(!expanded)}>
        {expanded ? "收起本地识别" : result ? "查看已有识别与校订" : "文字层有误？展开本地识别"}
      </button>}
      {showOcr && <>
      <div>
        <div className="flex items-center justify-between">
          <h2 className="font-editorial text-base">第 {page} 页 · 本地识别</h2>
          <button type="button" className="underline cursor-pointer" onClick={() => {
            editor.current?.scrollIntoView({block:"center"});
            editor.current?.focus({preventScroll:true});
          }}>{draft ? "继续写笔记" : notes.length ? "本页笔记（" + notes.length + "）" : "写笔记"}</button>
        </div>
        <p className="mt-1 text-[var(--text-secondary)]">
          {noText ? "本页没有可用的文本层。" : "本页已有文本层，必要时可另行识别。"}
          识别结果保存在本地，不会自动发送给模型。
        </p>
      </div>
      {engines && <div className="flex flex-wrap gap-1 items-center justify-between">
        <OcrAdvice key={`${editionId}:${page}`} engines={engines} engine={engine} language={language}
          bookLanguage={activeDoc?.language} native={!noText} record={result}
          pending={!!pending} choose={choose}/>
        {noText && <span className="text-[var(--text-secondary)]">{result?.quality==="low"
          ? "先核对语种和原图" : result?.corrected ? "已保留校订" : "先试一页，再识别全书"}</span>}
      </div>}
      {!engines ? <p>检测本地引擎…</p> : engine ? (
        <div className="space-y-2">
          <div className="grid grid-cols-2 gap-2">
            <select aria-label="OCR 引擎" value={engine} disabled={!!pending} className={field} onChange={e => {
              const id = e.target.value as OcrEngine;
              choose(id, engines[id]![0]);
            }}>
              {(Object.keys(engines) as OcrEngine[]).map(id => <option key={id} value={id}>{engineName[id]}</option>)}
            </select>
            <select aria-label="OCR 语言" value={language} disabled={!!pending} className={field}
              onChange={e => {
                choose(engine, e.target.value);
              }}>
              {engines[engine]?.map(id => <option key={id} value={id}>
                {languageLabel(id)}
              </option>)}
            </select>
          </div>
          <button type="button" className={button + " w-full bg-[var(--border-heavy)] text-[var(--bg-canvas)]"}
            disabled={!!pending || result === undefined} onClick={recognize}>
            {pending ? "正在识别第 " + pending + " 页…" : result ? "重新识别本页" : "识别当前页"}
          </button>
          {engine === "tesseract" && <div className="text-[var(--text-secondary)]">仅列出已安装的语言包。请核对书页语种，英文包可能漏掉变音符。
            <button className="underline cursor-pointer" disabled={!!pending} onClick={detect}>重新检测</button>
          </div>}
        </div>
      ) : (
        <div className="border border-[var(--border-hairline)] p-3 space-y-2 rounded-sm">
          <p>未检测到可用的本地 OCR。仍可阅读原图、查看已识别的文字和写笔记。</p>
          {offlineTrial ? <p>验收包未附带识别引擎，本轮可跳过 OCR，无需安装。</p> : <p>Windows 请安装 Tesseract 和对应语言包。若安装位置特殊，请将后端的 <code className="break-all">SCHOLIUM_TESSERACT_BIN</code> 设为 tesseract.exe 的完整路径，再重启星注。</p>}
          <button className={button} onClick={detect}>重新检测</button>
        </div>
      )}
      {!!(activeDoc && (!activeDoc.has_text_layer || activeDoc.textless_pages?.length)) &&
        <OcrProgress book={book} editionId={editionId} engine={engine} language={language}/>}
      {failed && <p role="status">无法读取缓存，请重新打开本书。</p>}
      {message && <p role="status" className="text-[var(--accent-vermilion)]">{message}</p>}
      {result !== undefined && <OcrVersions key={editionId + ":" + page + ":" + result?.revision + ":" + versionRefresh}
        book={book} editionId={editionId} page={page} record={result}/>}
      {result && <div className="space-y-2">
        <div className="flex justify-between items-center">
          <span>{engineName[result.engine]} · {languageLabel(result.language)} · {result.lines.length} 行</span>
          <button className={button} onClick={async () => {
            try { await navigator.clipboard.writeText(text); setMessage("已复制本页识别文字"); }
            catch { setMessage("无法访问剪贴板，请选中文字复制。"); }
          }}>复制本页</button>
        </div>
        <p className="text-[var(--accent-gold)]">{result.corrected ? "人工校订。" : (result.quality === "low" ? "低置信度，校订前不用于模型。" : "机器识别，未经校订。")
            + "平均置信度 " + Math.round(result.confidence*100) + "%。"}点击行号对照原图。
          {noText && result.quality !== "low" && "可在原图上划选文字、高亮或追问。"}</p>
        {noText && result.quality !== "low" && <button className={button} onClick={() => {
          const state = useReaderStore.getState();
          state.setActiveSelection(null);
          state.setActiveRightTab("qa");
        }}>就本页提问</button>}
        <div className="space-y-1.5 text-sm select-text">
          {result.lines.map((line, i) => (
            <div key={i} className="flex items-start gap-2">
              <button type="button" className="shrink-0 text-xs cursor-pointer underline text-[var(--accent-gold)]"
                aria-label={"对照原图第 " + (i+1) + " 行"} onClick={(e) => jumpToPage(page, line.bbox, "primary", undefined, e.currentTarget)}>{i+1}</button>
              <span className="min-w-0 break-words">{line.text}
                {!result.corrected && line.confidence < .8 && <small className="text-[var(--accent-vermilion)]"> · 请核对 {Math.round(line.confidence*100)}%</small>}</span>
            </div>
          ))}
        </div>
      </div>}
      </>}
      <div className="border-t border-[var(--border-hairline)] pt-3 space-y-2">
        <h3 className="font-editorial text-base font-medium">第 {page} 页笔记</h3>
        <p className="text-[var(--text-secondary)]">草稿仅在当前标签页暂存，刷新或关闭前请保存（支持 ⌘/Ctrl+Enter 提交）。</p>
        <textarea ref={editor} className={field + " w-full resize-y"} rows={3} placeholder="记录本页疑问或校读笔记…"
          disabled={saving} value={draft} onChange={e => updateDraft(e.target.value)}
          onCompositionStart={ime.onCompositionStart}
          onCompositionEnd={ime.onCompositionEnd}
          onKeyDown={e => {
            if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && !ime.isComposingOrRecent(e)) {
              e.preventDefault();
              void saveNote();
            }
          }}/>
        <div className="flex gap-2 items-center">
          <button className={button + " shrink-0"} disabled={!draft.trim() || saving} onClick={saveNote}>保存页批注</button>
          {noteError && <span role="alert" className="text-[var(--accent-vermilion)]">{noteError}</span>}
        </div>
        {itemError && <p role="alert" className="text-[var(--accent-vermilion)]">{itemError}</p>}
        {notes.map(note => {
          const isEditing = editingId === note.highlight_id;
          const isConfirming = confirmDeleteId === note.highlight_id;
          return (
            <div key={note.highlight_id} data-sidebar-note-id={note.highlight_id}
              className="border-t border-[var(--border-hairline)] pt-2.5 space-y-1.5 whitespace-pre-wrap break-words">
              <div className="flex items-center justify-between gap-2 flex-wrap">
                <button type="button"
                  onClick={() => jumpToPage(note.page_num, note.rects[0] ?? null)}
                  className="text-left underline cursor-pointer text-[var(--accent-gold)]">
                  <strong>{note.study ? `${note.study.kind} · ${note.study.locator || "PDF p." + note.page_num}` : `页批注 · p.${note.page_num}`}</strong>
                </button>
                <div className="flex items-center gap-1.5">
                  {!isEditing && (
                    <button type="button" disabled={itemBusy}
                      className="underline cursor-pointer text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                      onClick={() => {
                        setEditingId(note.highlight_id);
                        setEditDraft(note.note);
                        setConfirmDeleteId(null);
                        setItemError("");
                      }}>
                      编辑
                    </button>
                  )}
                  {isConfirming ? (
                    <>
                      <button type="button" disabled={itemBusy}
                        className="underline cursor-pointer text-[var(--accent-vermilion)]"
                        onClick={() => void removeItem(note)}>
                        确认删除
                      </button>
                      <button type="button" disabled={itemBusy}
                        className="underline cursor-pointer text-[var(--text-secondary)]"
                        onClick={() => setConfirmDeleteId(null)}>
                        取消
                      </button>
                    </>
                  ) : (
                    <button type="button" disabled={itemBusy}
                      className="underline cursor-pointer text-[var(--text-secondary)] hover:text-[var(--accent-vermilion)]"
                      onClick={() => {
                        setConfirmDeleteId(note.highlight_id);
                        setItemError("");
                      }}>
                      删除
                    </button>
                  )}
                </div>
              </div>
              {note.text && (
                <blockquote className="border-l-2 border-[var(--accent-gold)] pl-2 text-[var(--text-secondary)]">
                  {note.ocr_revision && "OCR 转写 · "}{note.text}
                </blockquote>
              )}
              {note.study?.translation && <p>模型译文 · {note.study.translated_by}{"\n"}{note.study.translation}</p>}
              {isEditing ? (
                <div className="space-y-1.5 pt-1">
                  <textarea aria-label="修订本页笔记" className={field + " w-full resize-y"} rows={3}
                    disabled={itemBusy} value={editDraft} onChange={e => setEditDraft(e.target.value)}
                    onCompositionStart={ime.onCompositionStart}
                    onCompositionEnd={ime.onCompositionEnd}
                    onKeyDown={e => {
                      if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && !ime.isComposingOrRecent(e)) {
                        e.preventDefault();
                        void saveItemEdit(note);
                      }
                    }}/>
                  <div className="flex gap-2">
                    <button type="button" className={button} disabled={itemBusy} onClick={() => void saveItemEdit(note)}>
                      保存修改
                    </button>
                    <button type="button" className={button} disabled={itemBusy} onClick={() => setEditingId(null)}>
                      取消
                    </button>
                  </div>
                </div>
              ) : (
                note.note && <p>{note.note}</p>
              )}
            </div>
          );
        })}
      </div>
    </section>
  );
}
