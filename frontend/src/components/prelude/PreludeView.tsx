import {
  ArrowLeft,
  BookOpen,
  Moon,
  RefreshCw,
  Settings2,
  Sparkles,
  Sun,
} from "lucide-react";
import { useEffect, useLayoutEffect, useState } from "react";
import { ModelAdvice, modelKey } from "../reader/ReadingModels";
import { ReadingSettings } from "../common/ReadingSettings";
import { TextRepair } from "../common/TextRepair";
import { api, offlineTrial } from "../../api/client";
import { useReaderStore } from "../../store/readerStore";
import { EditorialSelect } from "../common/EditorialControls";
import { EvidenceBadge, PageAnchor, PageSources } from "../common/EvidenceBadge";
import { ScholarlyMarkdown } from "../common/ScholarlyMarkdown";

type PreludeTab = "reading_map" | "chapters" | "context_memo" | "glossary" | "citations";

function stripInlineTagsForPreview(text: string): string {
  return text
    .replace(/\[\[p[:：]?\s*\d+\]\]|\[p[.:：]?\s*\d+\]|\[页\s*\d+\]/gi, "")
    .replace(/\[(?:原书页码实证|原书实证(?:\s*p\.\d+)?|本地库原典实查|术语库命中|外部背景\/模型解释)\]/g, "")
    .replace(/[#>*`]/g, "")
    .replace(/\s+/g, " ")
    .trim();
}

interface ProgressState {
  stage: string;
  message: string;
  progress: number;
  completed_chapters: number;
  total_chapters: number;
}

export function PreludeView() {
  const {
    theme,
    toggleTheme,
    manifest, toc, preludeChapterId,
    prelude,
    threads,
    panes,
    modelPresets,
    defaultPreludeModel,
    requestConnection, aiConfig,
    geminiConfigured,
    closeBook,
    jumpToPage,
    refreshPrelude,
  } = useReaderStore();

  const [reviewedOnly, setReviewedOnly] = useState(false);
  const [includeOcr, setIncludeOcr] = useState(false);
  useEffect(() => {
    setIncludeOcr(prelude?.status === "paused" && !!Object.keys(prelude.ocr_sources ?? {}).length);
  }, [manifest?.book_id]);
  const [settings, setSettings] = useState(false);
  const [checking, setChecking] = useState(false);
  const [checkResult, setCheckResult] = useState("");
  const [activeTab, setActiveTab] = useState<PreludeTab>(preludeChapterId ? "chapters" : "reading_map");
  const [termQuery, setTermQuery] = useState("");
  const [chosenPreset, setSelectedPresetId] = useState<string | null>(null);
  const selectedPresetId = chosenPreset ?? modelPresets.find(p =>
    p.provider === defaultPreludeModel.provider && p.model === defaultPreludeModel.model
  )?.id ?? "configured";
  const preset = modelPresets.find(p => p.id === selectedPresetId) ?? defaultPreludeModel;
  const [profileChoice, setProfileChoice] = useState<"auto" | "article" | "monograph">("auto");
  const [streamProgress, setStreamProgress] = useState<ProgressState | null>(null);
  const [errMsg, setErrMsg] = useState<string | null>(null);

  const bookId = manifest?.book_id;
  const [selection, setSelection] = useState<string[] | null>(null);
  const [expandedChapters, setExpandedChapters] = useState<Set<string>>(() => new Set());
  const [activeChapterId, setActiveChapterId] = useState<string | null>(null);
  useEffect(() => {
    setSelection(null);
    setExpandedChapters(new Set());
    setActiveChapterId(preludeChapterId);
    setActiveTab(preludeChapterId ? "chapters" : "reading_map");
  }, [bookId, preludeChapterId]);
  useLayoutEffect(() => {
    if (!preludeChapterId) return;
    const entry = document.getElementById("prelude-nav-" + preludeChapterId);
    if (entry?.parentElement) {
      const nav = entry.parentElement;
      nav.scrollTop += entry.getBoundingClientRect().top - nav.getBoundingClientRect().top - nav.clientHeight/2;
    }
    const chapter = document.getElementById("prelude-chapter-" + preludeChapterId);
    chapter?.scrollIntoView({block:"start", behavior:"instant"});
    chapter?.focus({preventScroll:true});
  }, [preludeChapterId]);
  const isRunning =
    manifest?.prelude_state.status === "running" ||
    (streamProgress !== null &&
      streamProgress.stage !== "paused" &&
      streamProgress.stage !== "done" &&
      streamProgress.stage !== "error");

  useEffect(() => {
    if (!bookId) return;
    if (manifest?.prelude_state.status !== "running") {
      setStreamProgress(null);
      return;
    }

    const es = new EventSource(api.preludeStreamUrl(bookId));
    es.addEventListener("progress", (evt) => {
      try {
        const data = JSON.parse((evt as MessageEvent).data) as ProgressState;
        setStreamProgress(data);
        if (data.stage === "paused" || data.stage === "done" || data.stage === "error") {
          es.close();
          void refreshPrelude(bookId);
        }
      } catch {
        // ignore
      }
    });
    es.onerror = () => {
      es.close();
      void refreshPrelude(bookId);
    };
    return () => es.close();
  }, [bookId, manifest?.prelude_state.status, manifest?.prelude_state.generated_at, refreshPrelude]);

  if (!manifest || !prelude) return null;

  const jumpFromEssay = (pg: number, quote?: string) => {
    const ref = prelude.inline_citations?.find(c => c.page_num === pg && c.requested_quote === quote);
    const meta = prelude.ocr_sources?.[pg];
    jumpToPage(pg, ref?.bbox, "primary", quote ? {
      phrase: quote, segments: ref?.segments, unverified: meta ? !ref?.phrase : !ref?.verified,
      ocrRevision: meta?.revision, quality: meta?.quality,
    } : undefined);
  };

  const reverify = async () => {
    const id = manifest.book_id;
    setChecking(true);
    setCheckResult("");
    try {
      const report = await api.reverifyCitations(id);
      const [updated, threads] = await Promise.all([api.getPrelude(id), api.listThreads(id)]);
      if (useReaderStore.getState().activeBookId !== id) return;
      useReaderStore.setState({ prelude: updated, threads });
      setCheckResult(`本地核验完成 · 导读 ${report.prelude} 条 · 问答 ${report.qa} 条 · 未核实 ${report.unverified} 条`);
    } catch (error) {
      setCheckResult(error instanceof Error ? error.message : "重新核验失败");
    } finally {
      setChecking(false);
    }
  };

  const nodes = toc?.nodes.length ? toc.nodes : [{
    node_id: "ch-01", title: "全书正文", start_page: 1, end_page: manifest.primary_doc.page_count,
  }];
  const covered = new Set(prelude.scope === "partial" || prelude.covered_node_ids?.length
    ? prelude.covered_node_ids : prelude.chapter_briefs.map(b => b.node_id));
  const paused = prelude.status === "paused";
  const chosen = paused ? (prelude.selected_node_ids?.length ? prelude.selected_node_ids : null) : selection;
  const pausing = streamProgress?.stage === "pausing";
  async function pause() {
    if (!bookId) return;
    try {
      await api.pausePrelude(bookId, pausing);
    } catch (error) {
      setErrMsg(error instanceof Error ? error.message : "暂停失败");
      await refreshPrelude(bookId);
    }
  }

  const startGenerate = async (force: boolean) => {
    setErrMsg(null);
    try {
      await api.generatePrelude(manifest.book_id, {
        profile: paused ? prelude.profile_used ?? "monograph" : selection ? "monograph" : profileChoice,
        chapter_node_ids: paused ? prelude.selected_node_ids : selection ?? undefined,
        provider: preset.provider,
        model: preset.model,
        force: force && !selection && !paused,
        include_ocr: includeOcr || undefined,
        reviewed_only: includeOcr && reviewedOnly || undefined,
      });
      setSettings(false);
      setStreamProgress({
        stage: "starting",
        message: "正在准备导读…",
        progress: 0.05,
        completed_chapters: 0,
        total_chapters: 0,
      });
      await refreshPrelude(manifest.book_id);
      if (useReaderStore.getState().manifest?.prelude_state.status !== "running") setStreamProgress(null);
    } catch (err) {
      setErrMsg(err instanceof Error ? err.message : "触发导读生成失败");
    }
  };

  const filteredGlossary = prelude.glossary.filter((g) => {
    if (!termQuery.trim()) return true;
    const q = termQuery.trim().toLowerCase();
    return (
      g.original_term.toLowerCase().includes(q) ||
      g.standard_zh.toLowerCase().includes(q) ||
      g.book_specific_sense.toLowerCase().includes(q)
    );
  });

  const hasGuide = !!(prelude.reading_map_md || prelude.context_memo_md || prelude.chapter_briefs.length ||
    prelude.glossary.length || prelude.citations.length);
  const lastPage = panes.primary.currentPage || 1;

  return (
    <div
      className="min-h-screen flex flex-col"
      style={{ backgroundColor: "var(--bg-canvas)", color: "var(--text-primary)" }}
    >
      {/* 顶部栏 */}
      <header
        className="sticky top-0 z-20 border-b px-5 py-2.5 flex items-center justify-between"
        style={{ borderColor: "var(--border-hairline)", backgroundColor: "var(--bg-elevated)" }}
      >
        <div className="flex items-center gap-3 min-w-0">
          <button
            type="button"
            onClick={closeBook}
            className="inline-flex items-center gap-1 text-xs border px-2 py-1 rounded-[2px] cursor-pointer"
            style={{ borderColor: "var(--border-hairline)" }}
          >
            <ArrowLeft size={13} />
            书架
          </button>
          <span className="font-editorial font-semibold">星注</span>
        </div>

        <div className="flex items-center gap-2">
          <div
            className="inline-flex border rounded-[2px] overflow-hidden text-xs"
            style={{ borderColor: "var(--border-hairline)" }}
          >
            <button
              type="button"
              className="px-2.5 py-1 font-medium"
              style={{ backgroundColor: "var(--border-heavy)", color: "var(--bg-canvas)" }}
            >
              导读台
            </button>
            <button
              type="button"
              onClick={() => jumpToPage(lastPage)}
              className="px-2.5 py-1 cursor-pointer"
              style={{ backgroundColor: "var(--bg-canvas)" }}
            >
              精读台
            </button>
          </div>
          <ReadingSettings />
          <button
            type="button"
            onClick={toggleTheme}
            className="border p-1.5 rounded-[2px] cursor-pointer"
            style={{ borderColor: "var(--border-hairline)" }}
            title="切换主题"
          >
            {theme === "paper" ? <Moon size={14} /> : <Sun size={14} />}
          </button>
        </div>
      </header>

      <PageSources.Provider value={prelude.ocr_sources}>
      <main className="mx-auto w-full max-w-[1200px] flex-1 px-6 py-5 space-y-4">
        <TextRepair key={manifest.book_id} bookId={manifest.book_id} />
        <section className="space-y-3 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="min-w-0 flex-1 basis-64">
              <h1 className="font-editorial text-2xl font-semibold break-words">{manifest.title}</h1>
              {prelude.scope === "partial" && <p className="mt-1 text-[var(--accent-gold)]">
                局部导读 · 已覆盖 {covered.size}/{nodes.length} 章
              </p>}
              <p className="mt-1 text-[var(--text-secondary)] break-words">
                {manifest.authors.length ? manifest.authors.join(", ") + " · " : ""}
                全书 {manifest.primary_doc.page_count} 页
                {manifest.prelude_state.profile_used && (manifest.prelude_state.profile_used === "article" ? " · 论文导读" : " · 专著导读")}
                {manifest.prelude_state.model && " · " + manifest.prelude_state.model}
              </p>
            </div>
            <div className="flex items-center gap-3 flex-wrap">
              {hasGuide && !paused && <button type="button" aria-expanded={settings} aria-controls="guide-options"
                className="flex items-center gap-1 cursor-pointer text-[var(--text-secondary)] py-2 hover:underline"
                onClick={() => setSettings(!settings)}>
                <Settings2 size={14}/>导读设置
              </button>}
              {lastPage > 1 && <button type="button" className="cursor-pointer py-2 hover:underline"
                onClick={() => jumpToPage(1)}>从第 1 页开始</button>}
              <button type="button" onClick={() => jumpToPage(lastPage)}
                className="inline-flex items-center gap-1.5 px-4 py-2 text-sm font-medium rounded-sm cursor-pointer bg-[var(--accent-gold)] text-[var(--bg-elevated)]">
                <BookOpen size={15} />
                {lastPage > 1 ? "继续阅读 · 第 " + lastPage + " 页" : "从第 1 页开始"}
              </button>
            </div>
          </div>
          <div id="guide-options" hidden={hasGuide && !settings && !paused}>
            <div className="space-y-3 border border-[var(--border-hairline)] p-4 bg-[var(--bg-elevated)]">
            {!hasGuide && !isRunning && <div className="space-y-1">
              <h2 className="font-editorial font-semibold text-lg">前置导读</h2>
              <p className="text-sm text-[var(--text-secondary)]">{manifest.primary_doc.has_text_layer
                ? "先了解作者提出的问题和关键段落，也可以直接进入正文。"
                : "先在精读台识别书页，再勾选下方选项，用已识别的文字生成导读。"}</p>
            </div>}
            {paused && <p role="status" className="text-[var(--text-secondary)]">
              已暂停 · 已完成 {prelude.completed_batches ?? 0}/{prelude.total_batches ?? 0} 批
            </p>}
            <details>
              <summary className="cursor-pointer py-1">导读范围：{chosen ? `按章节选择 · ${chosen.length} 章` : "全书"}</summary>
              <fieldset disabled={isRunning || paused} className="min-w-0 space-y-2 py-2">
                {paused && <p className="text-[var(--text-secondary)]">暂停期间已锁定当前范围；点击下方「继续导读」可接续剩余批次。</p>}
                <div className="flex flex-wrap gap-3">
                  <button type="button" className="underline cursor-pointer" onClick={() => setSelection(null)}>全书</button>
                  <button type="button" className="underline cursor-pointer" onClick={() => setSelection(selection ?? [])}>按章节选择</button>
                  <button type="button" className="cursor-pointer" onClick={() => setSelection(nodes.map(n => n.node_id))}>全选</button>
                  <button type="button" className="cursor-pointer" onClick={() => setSelection(nodes.map(n => n.node_id).filter(id => !covered.has(id)))}>仅选未生成</button>
                  <button type="button" className="cursor-pointer" onClick={() => setSelection([])}>清空</button>
                </div>
                <div className="max-h-56 overflow-y-auto space-y-2">
                  {nodes.map(n => <label key={n.node_id} className="flex items-start gap-2 break-all">
                    <input type="checkbox" checked={chosen?.includes(n.node_id) ?? paused}
                      onChange={e => setSelection(e.target.checked ? [...(selection ?? []), n.node_id] :
                        (selection ?? []).filter(id => id !== n.node_id))}/>
                    <span>{n.title} · 第 {n.start_page}–{n.end_page} 页 {covered.has(n.node_id) && " · 已生成"}</span>
                  </label>)}
                </div>
              </fieldset>
            </details>
            <div className="flex flex-wrap items-center gap-2">
              {chosen || paused ? <span>{paused && prelude.profile_used === "article" ? "论文导读" : "专著导读"}</span> :
              <EditorialSelect
                value={profileChoice}
                options={[
                  { value: "auto", label: "分档：自动" },
                  { value: "article", label: "分档：论文轻量版" },
                  { value: "monograph", label: "分档：专著完整版" },
                ]}
                onChange={(val) =>
                  setProfileChoice(val as "auto" | "article" | "monograph")
                }
                compact
                placement="down"
              />}
              {offlineTrial ? <span>离线模拟</span> : <EditorialSelect
                value={selectedPresetId}
                options={[
                  ...(selectedPresetId === "configured" ? [{
                    value: "configured",
                    label: defaultPreludeModel.provider === "disabled"
                      ? "旧入口已停用 · 请选择模型"
                      : [defaultPreludeModel.provider, defaultPreludeModel.model].join(" · "),
                  }] : []),
                  ...modelPresets.map((p) => ({ value: p.id, label: p.label })),
                ]}
                onChange={setSelectedPresetId}
                compact
                placement="down"
              />}
              <button
                type="button"
                disabled={(!paused && selection?.length === 0) || (!manifest.primary_doc.has_text_layer && !includeOcr) || isRunning || preset.provider === "disabled" || (preset.provider === "gemini" && !geminiConfigured)}
                onClick={() => startGenerate(manifest.prelude_state.status === "ready")}
                className="inline-flex items-center gap-1 border px-2.5 py-1 rounded-[2px] cursor-pointer disabled:opacity-50"
                style={{
                  borderColor: "var(--border-heavy)",
                  backgroundColor: "var(--bg-surface)",
                }}
              >
                {paused ? "继续导读" : selection ? "生成所选章节导读" : manifest.prelude_state.status === "ready" ? (
                  <>
                    <RefreshCw size={12} /> 重新生成导读
                  </>
                ) : (
                  <>
                    <Sparkles size={12} /> 生成导读
                  </>
                )}
              </button>
              <ModelAdvice task="prelude" target={preset} ocr={includeOcr} disabled={isRunning}
                options={new Map([defaultPreludeModel,...modelPresets].map(m=>[modelKey(m),m]))}
                select={m=>setSelectedPresetId(modelPresets.find(p=>modelKey(p)===modelKey(m))?.id ?? null)}/>
            </div>

            {!!manifest.primary_doc.textless_pages?.length && <label className="flex gap-2 items-center cursor-pointer">
              <input type="checkbox" disabled={isRunning} checked={includeOcr} onChange={e => setIncludeOcr(e.target.checked)}/>
              导读包含已识别页面（低置信度页除外）
            </label>}
            {includeOcr && <>
              <label className="flex gap-2 items-center cursor-pointer"><input type="checkbox" disabled={isRunning}
                checked={reviewedOnly} onChange={e => setReviewedOnly(e.target.checked)}/>扫描页只用人工校订版</label>
              <p>所选模型会收到可用文字。旧字形和多语混排即使高分也可能误识。</p>
            </>}
            {preset.provider === "gemini" ? (
              <span style={{ color: "var(--text-secondary)" }}>
                {geminiConfigured
                  ? "生成导读会向 Google 发送原文及检索片段，可能计费。请勿发送敏感材料。"
                  : "尚未配置密钥。可直接阅读正文、查词和记笔记。"}
              </span>
            ) : preset.provider === "openai_compat" || preset.provider === "deepseek" ?
              <p>生成导读将向所选服务发送原文及检索片段，可能计费。</p> : null}
            {offlineTrial ? <p>此版本只演示生成流程。可直接进入正文查词和做笔记。</p> :
            <button type="button" disabled={!aiConfig || isRunning} onClick={requestConnection}
              className="underline cursor-pointer py-1 disabled:opacity-50">在精读台设置 AI 连接</button>}
            </div>
          </div>
          {!!Object.keys(prelude.ocr_sources ?? {}).length && <details className="w-full text-[var(--text-secondary)]" data-guide-sources>
              <summary className="cursor-pointer">本次导读材料 · 原生文字 {manifest.primary_doc.page_count - manifest.primary_doc.textless_pages.length} 页
                {" · 人工校订 " + Object.values(prelude.ocr_sources ?? {}).filter(m => m.quality === "reviewed").length}
                {" · OCR 待核对 " + Object.values(prelude.ocr_sources ?? {}).filter(m => m.quality === "machine").length}
                {" · 未采用 " + (manifest.primary_doc.textless_pages.length - Object.keys(prelude.ocr_sources ?? {}).length)}
                {!!prelude.stale_ocr?.length && " · 有识别版本已变化"}
              </summary>
              <div className="max-h-28 overflow-auto py-1">
                {manifest.primary_doc.textless_pages.map(n => {
                  const meta = prelude.ocr_sources?.[n];
                  return <button key={n} className="cursor-pointer underline mr-3 py-1" onClick={() => jumpToPage(n)}>
                    p.{n} · {!meta ? "未采用" : meta.quality === "reviewed" ? "人工校订" : "OCR " + Math.round(meta.confidence*100) + "%"}
                    {prelude.stale_ocr?.includes(n) && " · 旧版"}
                  </button>;
                })}
              </div>
            </details>}
            {errMsg || manifest.prelude_state.error_message ? (
              <p role="alert" className="break-words text-[var(--accent-vermilion)]">
                {errMsg || manifest.prelude_state.error_message}
              </p>
            ) : null}

          {isRunning && <div className="flex flex-wrap items-center gap-3">
            {pausing && <span role="status">本批完成后暂停…</span>}
            <button type="button" className="cursor-pointer border border-[var(--border-hairline)] px-2 py-1" onClick={pause}>
              {pausing ? "立即停止" : "暂停"}
            </button>
          </div>}
          {isRunning && !streamProgress && <p role="status">正在生成导读…</p>}
          {isRunning && streamProgress ? (
            <div className="space-y-1.5 pt-1">
              <div className="flex flex-wrap justify-between gap-2 text-xs" style={{ color: "var(--text-secondary)" }}>
                <span>{streamProgress.message}</span>
                <span className="font-index">{Math.round(streamProgress.progress * 100)}%</span>
              </div>
              <div className="h-1.5 w-full" style={{ backgroundColor: "var(--bg-surface)" }}>
                <div
                  className="h-full transition-all duration-300"
                  style={{
                    width: `${Math.max(4, Math.round(streamProgress.progress * 100))}%`,
                    backgroundColor: "var(--accent-gold)",
                  }}
                />
              </div>
            </div>
          ) : null}
        </section>

        {!hasGuide && threads.length > 0 && <div className="text-xs text-[var(--text-secondary)]">
          <button type="button" disabled={checking || isRunning} className="cursor-pointer underline mr-2"
            onClick={reverify}>{checking ? "正在本地核验…" : "重新核验历史问答引文"}</button>
          <span role="status">{checkResult}</span>
        </div>}
        {hasGuide && <>
        {/* 五页签切换 */}
        <div
          className="border-b flex flex-wrap items-center gap-1"
          style={{ borderColor: "var(--border-hairline)" }}
        >
          {(
            [
              ["reading_map", "通读脉络"],
              ["chapters", `章节导读 (${prelude.chapter_briefs.length})`],
              ["context_memo", "语境与研究备忘"],
              ["glossary", `本书术语表 (${prelude.glossary.length})`],
              ["citations", `原典引文盘点 (${prelude.citations.length})`],
            ] as [PreludeTab, string][]
          ).filter(([key]) => key === activeTab || key === "reading_map" ||
            (key === "chapters" ? prelude.chapter_briefs.length > 0 :
              key === "context_memo" ? prelude.context_memo_md :
              key === "glossary" ? prelude.glossary.length : prelude.citations.length)
          ).map(([tabKey, label]) => {
            const active = activeTab === tabKey;
            return (
              <button
                key={tabKey}
                type="button"
                onClick={() => setActiveTab(tabKey)}
                className="px-4 py-2.5 text-sm border-b-2 cursor-pointer"
                style={{
                  borderBottomColor: active ? "var(--accent-gold)" : "transparent",
                  color: active ? "var(--text-primary)" : "var(--text-secondary)",
                  fontWeight: active ? 600 : 400,
                }}
              >
                {label}
              </button>
            );
          })}
        </div>

        {/* 内容区 */}
        {activeTab === "reading_map" ? (
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
            <article
              className="lg:col-span-8 border p-6"
              style={{
                borderColor: "var(--border-hairline)",
                backgroundColor: "var(--bg-elevated)",
              }}
            >
              {prelude.reading_map_md ? (
                <ScholarlyMarkdown
                  content={prelude.reading_map_md}
                  onJumpPage={jumpFromEssay}
                />
              ) : (
                <div className="py-10 text-center text-sm space-y-2" style={{ color: "var(--text-muted)" }}>
                  <p>暂无通读脉络。</p>
                  <p className="text-xs">可展开导读设置重新生成。</p>
                </div>
              )}
            </article>

            {/* 结构侧栏（4栏）：桌面端粘性定高独立滚动，不再撑长主文页面 */}
            <aside className="lg:col-span-4 lg:sticky lg:top-16 space-y-4">
              <div
                className="border p-4 flex flex-col lg:max-h-[calc(100vh-5.5rem)]"
                style={{
                  borderColor: "var(--border-hairline)",
                  backgroundColor: "var(--bg-elevated)",
                }}
              >
                <div
                  className="flex items-center justify-between gap-2 border-b pb-2 shrink-0"
                  style={{ borderColor: "var(--border-hairline)" }}
                >
                  <h3 className="font-editorial text-base font-semibold">
                    {prelude.chapter_briefs.length
                      ? `章节导读 (${prelude.chapter_briefs.length})`
                      : "回到原文"}
                  </h3>
                  {prelude.chapter_briefs.length > 3 && (
                    <div className="flex items-center gap-2 text-xs">
                      <button
                        type="button"
                        onClick={() => {
                          const allExpanded = prelude.chapter_briefs.every((b) =>
                            expandedChapters.has(b.node_id)
                          );
                          setExpandedChapters(
                            allExpanded
                              ? new Set()
                              : new Set(prelude.chapter_briefs.map((b) => b.node_id))
                          );
                        }}
                        className="cursor-pointer hover:underline"
                        style={{ color: "var(--text-secondary)" }}
                      >
                        {prelude.chapter_briefs.every((b) => expandedChapters.has(b.node_id))
                          ? "全部收起"
                          : "展开全部"}
                      </button>
                      <button
                        type="button"
                        onClick={() => setActiveTab("chapters")}
                        className="cursor-pointer underline font-medium"
                        style={{ color: "var(--accent-gold)" }}
                      >
                        全宽浏览
                      </button>
                    </div>
                  )}
                </div>
                {prelude.chapter_briefs.length === 0 ? (
                  <p className="text-xs pt-3" style={{ color: "var(--text-muted)" }}>
                    点击导读里的页码，回到 PDF 核对原句。选中词语可查词，选中段落可写笔记。
                  </p>
                ) : (
                  <div className="space-y-3 overflow-y-auto pr-1 pt-3 min-h-0 flex-1">
                    {prelude.chapter_briefs.map((cb) => {
                      const compactDefault = prelude.chapter_briefs.length > 3;
                      const isExpanded = !compactDefault || expandedChapters.has(cb.node_id);
                      const toggleCard = () => {
                        setExpandedChapters((prev) => {
                          const next = new Set(prev);
                          if (next.has(cb.node_id)) next.delete(cb.node_id);
                          else next.add(cb.node_id);
                          return next;
                        });
                      };
                      return (
                        <div
                          key={cb.node_id}
                          className="border-l-2 pl-3 space-y-1.5"
                          style={{ borderLeftColor: "var(--accent-gold)" }}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-editorial text-sm font-semibold min-w-0 break-words">
                              {cb.title}
                            </span>
                            <PageAnchor pageNum={cb.start_page} onJump={(p) => jumpToPage(p)} />
                          </div>
                          {isExpanded ? (
                            <>
                              <ScholarlyMarkdown
                                content={cb.core_thesis}
                                variant="sidebar"
                                onJumpPage={jumpFromEssay}
                              />
                              {cb.argument_steps.length > 0 && (
                                <details className="text-xs">
                                  <summary className="cursor-pointer text-[var(--accent-gold)]">
                                    展开论证与回读问题
                                  </summary>
                                  {cb.argument_steps.map((step, i) => (
                                    <ScholarlyMarkdown
                                      key={i}
                                      content={step}
                                      variant="sidebar"
                                      onJumpPage={jumpFromEssay}
                                    />
                                  ))}
                                </details>
                              )}
                              {compactDefault && (
                                <button
                                  type="button"
                                  onClick={toggleCard}
                                  className="text-xs cursor-pointer hover:underline"
                                  style={{ color: "var(--text-secondary)" }}
                                >
                                  收起
                                </button>
                              )}
                            </>
                          ) : (
                            <div className="space-y-1">
                              <p
                                className="text-xs leading-relaxed line-clamp-3"
                                style={{ color: "var(--text-secondary)" }}
                              >
                                {stripInlineTagsForPreview(cb.core_thesis)}
                              </p>
                              <button
                                type="button"
                                onClick={toggleCard}
                                className="text-xs cursor-pointer hover:underline"
                                style={{ color: "var(--accent-gold)" }}
                              >
                                展开详情
                              </button>
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>

            </aside>
          </div>
        ) : null}

        {activeTab === "chapters" ? (
          <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-start">
            <aside
              className="lg:col-span-3 border p-3 max-h-40 lg:sticky lg:top-16 lg:max-h-[calc(100vh-5.5rem)] flex flex-col"
              style={{
                borderColor: "var(--border-hairline)",
                backgroundColor: "var(--bg-elevated)",
              }}
            >
              <h3
                className="font-editorial text-sm font-semibold border-b pb-2 shrink-0"
                style={{ borderColor: "var(--border-hairline)" }}
              >
                章节目录 ({prelude.chapter_briefs.length})
              </h3>
              <nav className="overflow-y-auto pt-2 space-y-1 text-xs min-h-0 flex-1">
                {prelude.chapter_briefs.map((cb) => {
                  const selected = activeChapterId === cb.node_id;
                  return (
                    <button
                      key={cb.node_id}
                      id={"prelude-nav-" + cb.node_id}
                      aria-current={selected ? "location" : undefined}
                      type="button"
                      onClick={() => {
                        setActiveChapterId(cb.node_id);
                        document
                          .getElementById(`prelude-chapter-${cb.node_id}`)
                          ?.scrollIntoView({ behavior: "smooth", block: "start" });
                      }}
                      className="w-full text-left px-2 py-1.5 rounded-[2px] cursor-pointer flex items-baseline justify-between gap-2 transition-colors hover:bg-[var(--bg-surface)]"
                      style={{
                        backgroundColor: selected ? "var(--accent-gold-soft)" : undefined,
                        color: selected ? "var(--text-primary)" : "var(--text-secondary)",
                        fontWeight: selected ? 600 : 400,
                      }}
                    >
                      <span className="min-w-0 truncate">{cb.title}</span>
                      <span className="font-index text-[10.5px] shrink-0">
                        p.{cb.start_page}
                        {cb.end_page > cb.start_page ? `–${cb.end_page}` : ""}
                      </span>
                    </button>
                  );
                })}
              </nav>
            </aside>

            <div className="lg:col-span-9 space-y-4">
              {prelude.chapter_briefs.length === 0 ? (
                <div
                  className="border p-10 text-center text-sm"
                  style={{
                    borderColor: "var(--border-hairline)",
                    backgroundColor: "var(--bg-elevated)",
                    color: "var(--text-muted)",
                  }}
                >
                  暂无章节导读。
                </div>
              ) : (
                prelude.chapter_briefs.map((cb) => (
                  <section
                    key={cb.node_id}
                    id={`prelude-chapter-${cb.node_id}`}
                    tabIndex={-1}
                    className="scroll-mt-20 border p-5 space-y-3"
                    style={{
                      borderColor: "var(--border-hairline)",
                      backgroundColor: "var(--bg-elevated)",
                    }}
                  >
                    <div
                      className="flex flex-wrap items-center justify-between gap-2 border-b pb-2.5"
                      style={{ borderColor: "var(--border-hairline)" }}
                    >
                      <div className="space-y-0.5 min-w-0">
                        <h3 className="font-editorial text-lg font-semibold break-words">
                          {cb.title}
                        </h3>
                        <p className="font-index text-[11px]" style={{ color: "var(--text-muted)" }}>
                          第 {cb.start_page}
                          {cb.end_page > cb.start_page ? `–${cb.end_page}` : ""} 页
                        </p>
                      </div>
                      <div className="flex items-center gap-1.5 flex-wrap">
                        <PageAnchor pageNum={cb.start_page} onJump={(p) => jumpToPage(p)} />
                        {cb.key_pages
                          .filter((pg) => pg !== cb.start_page)
                          .slice(0, 4)
                          .map((pg) => (
                            <PageAnchor key={pg} pageNum={pg} onJump={(p) => jumpToPage(p)} />
                          ))}
                      </div>
                    </div>

                    <ScholarlyMarkdown
                      content={cb.core_thesis}
                      variant="editorial"
                      onJumpPage={jumpFromEssay}
                    />

                    {cb.argument_steps.length > 0 && (
                      <div
                        className="border-t pt-3 space-y-1.5"
                        style={{ borderColor: "var(--border-hairline)" }}
                      >
                        <div className="text-xs font-semibold" style={{ color: "var(--accent-gold)" }}>
                          论证推进与回读问题
                        </div>
                        <ol className="list-decimal pl-5 space-y-1.5 text-sm">
                          {cb.argument_steps.map((step, i) => (
                            <li key={i}>
                              <ScholarlyMarkdown
                                content={step}
                                variant="sidebar"
                                onJumpPage={jumpFromEssay}
                              />
                            </li>
                          ))}
                        </ol>
                      </div>
                    )}

                    {(cb.polemical_targets.length > 0 || cb.key_terms.length > 0) && (
                      <div
                        className="border-t pt-2.5 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs"
                        style={{
                          borderColor: "var(--border-hairline)",
                          color: "var(--text-secondary)",
                        }}
                      >
                        {cb.polemical_targets.length > 0 && (
                          <span>
                            <strong style={{ color: "var(--text-primary)" }}>交锋对象：</strong>
                            {cb.polemical_targets.join("、")}
                          </span>
                        )}
                        {cb.key_terms.length > 0 && (
                          <div className="flex flex-wrap gap-1.5">
                            {cb.key_terms.map((term) => (
                              <span
                                key={term}
                                className="font-term text-[11px] border px-1.5 py-0.5 rounded-[2px]"
                                style={{
                                  borderColor: "var(--border-hairline)",
                                  backgroundColor: "var(--bg-surface)",
                                }}
                              >
                                {term}
                              </span>
                            ))}
                          </div>
                        )}
                      </div>
                    )}
                  </section>
                ))
              )}
            </div>
          </div>
        ) : null}

        {activeTab === "context_memo" ? (
          <article
            className="border p-6"
            style={{
              borderColor: "var(--border-hairline)",
              backgroundColor: "var(--bg-elevated)",
            }}
          >
            {prelude.context_memo_md ? (
              <ScholarlyMarkdown
                content={prelude.context_memo_md}
                onJumpPage={jumpFromEssay}
              />
            ) : (
              <div className="py-10 text-center text-sm" style={{ color: "var(--text-muted)" }}>
                暂无语境与研究备忘。
              </div>
            )}
          </article>
        ) : null}

        {activeTab === "glossary" ? (
          <section
            className="border p-5 space-y-4"
            style={{
              borderColor: "var(--border-hairline)",
              backgroundColor: "var(--bg-elevated)",
            }}
          >
            <div className="flex flex-wrap items-center justify-between gap-3">
              <h2 className="font-editorial text-lg font-semibold">本书核心术语表</h2>
              <input
                type="text"
                value={termQuery}
                onChange={(e) => setTermQuery(e.target.value)}
                placeholder="筛选原文 / 译名 / 释义…"
                className="border px-3 py-1.5 text-xs rounded-[2px] w-64"
                style={{
                  borderColor: "var(--border-hairline)",
                  backgroundColor: "var(--bg-canvas)",
                }}
              />
            </div>

            {filteredGlossary.length === 0 ? (
              <p className="text-sm py-6 text-center" style={{ color: "var(--text-muted)" }}>
                暂无匹配术语。
              </p>
            ) : (
              <div className="divide-y" style={{ borderColor: "var(--border-hairline)" }}>
                {filteredGlossary.map((g) => (
                  <div
                    key={g.id}
                    className="py-3 grid grid-cols-1 md:grid-cols-12 gap-3 items-start"
                    style={{ borderColor: "var(--border-hairline)" }}
                  >
                    <div className="md:col-span-3 space-y-1">
                      <div className="font-term text-base font-medium">{g.original_term}</div>
                      <div className="text-sm font-semibold">{g.standard_zh}</div>
                      {g.term_bank_match ? (
                        <div className="font-index text-[10.5px]" style={{ color: "var(--accent-slate)" }}>
                          主库：{String(g.term_bank_match.source_file || "术语记忆")}
                        </div>
                      ) : null}
                    </div>
                    <div className="md:col-span-7 text-sm leading-relaxed">
                      <ScholarlyMarkdown
                        variant="editorial"
                        content={g.book_specific_sense}
                        onJumpPage={(pg) => jumpToPage(pg)}
                      />
                    </div>
                    <div className="md:col-span-2 flex flex-col items-end gap-1.5">
                      <EvidenceBadge tier={g.evidence_tier} compact />
                      <div className="flex flex-wrap justify-end gap-1">
                        <PageAnchor pageNum={g.first_page} onJump={(p) => jumpToPage(p)} />
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </section>
        ) : null}

        {activeTab === "citations" ? (
          <section
            className="border p-5 space-y-4"
            style={{
              borderColor: "var(--border-hairline)",
              backgroundColor: "var(--bg-elevated)",
            }}
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="font-editorial text-lg font-semibold">全书原典引文盘点</h2>
              <button type="button" disabled={checking || isRunning} onClick={reverify}
                className="cursor-pointer rounded-sm border px-3 py-1.5 text-xs disabled:opacity-50"
                style={{ color: "var(--accent-vermilion)", borderColor: "var(--border-hairline)" }}>
                {checking ? "正在本地核验…" : "重新核验导读与历史问答"}
              </button>
            </div>
            <p role="status" className="text-xs" style={{ color: "var(--text-secondary)" }}>
              {checkResult || "打开书包时自动更新引文定位。重新核验只读取本书已提取的文本，无需重新生成导读。"}
            </p>

            {prelude.citations.length === 0 ? (
              <p className="text-sm py-6 text-center" style={{ color: "var(--text-muted)" }}>
                当前尚未检测到标准原典引文或尚未运行导读提取。
              </p>
            ) : (
              <div className="divide-y" style={{ borderColor: "var(--border-hairline)" }}>
                {prelude.citations.map((c) => (
                  <div
                    key={c.id}
                    data-citation-ref={c.raw_ref}
                    className="py-3 space-y-2"
                    style={{ borderColor: "var(--border-hairline)" }}
                  >
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <div className="space-y-0.5">
                        <div className="flex items-center gap-2">
                          <span className="font-index text-sm font-semibold">{c.raw_ref}</span>
                          {c.local_status === "matched_local" ? (
                            <span
                              className="font-index text-[10.5px] border px-1.5 py-0.5 rounded-[2px]"
                              style={{
                                borderColor: "var(--accent-vermilion)",
                                color: "var(--accent-vermilion)",
                                backgroundColor: "var(--accent-vermilion-soft)",
                              }}
                            >
                              本地批判版已命中
                            </span>
                          ) : null}
                        </div>
                        <div className="text-xs" style={{ color: "var(--text-secondary)" }}>
                          {[c.author, c.work].filter(Boolean).join(" · ") || "原典引文候选"}
                        </div>
                      </div>
                      <div className="flex items-center gap-2">
                        <EvidenceBadge tier={c.evidence_tier} compact />
                        {!c.mentioned_pages.length && (
                          <span className="text-xs" style={{ color: "var(--text-muted)" }}>未找到有效页码</span>
                        )}
                        {c.mentioned_pages.slice(0, 6).map((pg) => (
                          <PageAnchor
                            key={pg}
                            pageNum={pg}
                            endPage={c.page_segments?.[pg] ? pg + 1 : undefined}
                            onJump={(p) => jumpToPage(p, c.page_bboxes?.[p], "primary", {
                              phrase: c.raw_ref, segments: c.page_segments?.[p],
                              ocrRevision: prelude.ocr_sources?.[p]?.revision,
                              quality: prelude.ocr_sources?.[p]?.quality,
                              unverified: !!prelude.ocr_sources?.[p] && !c.page_bboxes?.[p],
                            })}
                          />
                        ))}
                      </div>
                    </div>

                    {c.local_status === "matched_local" && c.local_locator?.excerpt ? (
                      <details className="text-xs">
                        <summary
                          className="cursor-pointer font-index"
                          style={{ color: "var(--accent-vermilion)" }}
                        >
                          查看本地批判版原文（{c.local_locator.volume_key} p.{c.local_locator.page}）
                        </summary>
                        <blockquote
                          className="mt-1.5 border-l-2 pl-3 py-1.5 whitespace-pre-wrap leading-relaxed font-term not-italic"
                          style={{
                            borderLeftColor: "var(--accent-vermilion)",
                            backgroundColor: "var(--bg-surface)",
                            color: "var(--text-primary)",
                          }}
                        >
                          {c.local_locator.excerpt}
                        </blockquote>
                      </details>
                    ) : null}
                  </div>
                ))}
              </div>
            )}
          </section>
        ) : null}
        </>}
      </main>
      </PageSources.Provider>
    </div>
  );
}
