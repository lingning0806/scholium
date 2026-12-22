import { create } from "zustand";
import { api } from "../api/client";
import type {
  AiRuntimeConfig,
  BookManifest,
  CloudApiPreset,
  DocSlot,
  EditionSummary,
  EffortLevel,
  HarnessCatalog,
  HighlightItem,
  ModelPreset,
  ModelTarget,
  ProviderKind,
  PreludeBundle,
  QaMode,
  QaThread,
  ReadingState,
  SelectionContext,
  TocDocument,
} from "../types/bookpack";

export type SelectedQaModel = ModelTarget & { effort?: EffortLevel | null };

export interface DictionaryLookupContext {
  sourceEditionId: string;
  sourceSegmentId?: string;
  sourcePageNum?: number;
  targetEditionId?: string;
}

export type ParallelBlockState = "collapsed" | "expanded" | "flipped";

export function makeParallelKey(
  sourceEditionId: string,
  segmentId: string,
  targetEditionId: string
): string {
  return `${sourceEditionId}::${segmentId}::${targetEditionId}`;
}

export interface PaneState {
  docSlot: DocSlot;
  currentPage: number;
  currentPageLabel: string;
  zoom: number;
}

export interface CitationTarget {
  phrase: string;
  altPhrases?: string[];
  segments?: [string, string] | null;
  unverified?: boolean;
  ocrRevision?: string;
  quality?: "machine" | "reviewed" | "low";
  search?: boolean;
}

export interface PendingJump {
  docSlot: DocSlot;
  pageNum: number;
  bbox?: number[] | null;
  resume?: boolean;
  nonce: number;
  citation?: CitationTarget;
  sourceEl?: HTMLElement | null;
}

export interface JumpReturnOrigin {
  fromPage: number;
  toPage: number;
  label?: string;
  rawMarker?: string;
}

interface ReaderStore {
  theme: "paper" | "dark";
  viewMode: "library" | "prelude" | "reader";
  layoutMode: "single" | "split";

  activeBookId: string | null;
  manifest: BookManifest | null;
  toc: TocDocument | null;
  prelude: PreludeBundle | null;
  threads: QaThread[];
  activeThreadId: string | null;
  highlights: HighlightItem[];
  editions: EditionSummary[];
  activeEditionId: string;
  compareEditionId: string | null;
  interleavedMode: boolean;
  parallelStates: Record<string, ParallelBlockState>;
  parallelRevision: number;
  contentRevision: number;
  lastPrimaryPage: number;

  // 双槽位原生状态机（Phase 3 只需激活 panes.companion 即可实现双栏同步）
  panes: {
    primary: PaneState;
    companion: PaneState | null;
  };

  leftCollapsed: boolean;
  rightCollapsed: boolean;
  leftWidth: number;
  rightWidth: number;
  activeRightTab: "qa" | "marginalia" | "glossary";

  activeSelection: SelectionContext | null;
  dictionaryQuery: string;
  dictionaryContext: DictionaryLookupContext | null;
  setDictionaryQuery: (query: string) => void;
  setDictionaryContext: (ctx: DictionaryLookupContext | null) => void;
  pendingJump: PendingJump | null;
  jumpReturn: JumpReturnOrigin | null;
  setJumpReturn: (origin: JumpReturnOrigin | null) => void;

  modelPresets: ModelPreset[];
  defaultPreludeModel: ModelTarget;
  providerOverride: ProviderKind | null;
  modelLoadError: string | null;
  connectionRequested: boolean;
  requestConnection: () => void;
  geminiConfigured: boolean;
  aiConfig: AiRuntimeConfig | null;
  cloudPresets: CloudApiPreset[];
  cliStatus: Record<string, boolean>;
  harnessCatalog: HarnessCatalog;
  qaMode: QaMode;
  selectedQaModel: SelectedQaModel | null;
  setSelectedQaModel: (target: SelectedQaModel | null) => void;

  setTheme: (theme: "paper" | "dark") => void;
  toggleTheme: () => void;
  preludeChapterId: string | null;
  setViewMode: (mode: "library" | "prelude" | "reader", chapterId?: string) => void;
  setLeftCollapsed: (v: boolean) => void;
  setRightCollapsed: (v: boolean) => void;
  setLeftWidth: (w: number) => void;
  setRightWidth: (w: number) => void;
  setActiveRightTab: (tab: "qa" | "marginalia" | "glossary") => void;

  setCurrentPage: (slot: DocSlot, pageNum: number, pageLabel?: string) => void;
  setZoom: (slot: DocSlot, zoom: number) => void;
  jumpToPage: (
    pageNum: number,
    bbox?: number[] | null,
    slot?: DocSlot,
    citation?: CitationTarget,
    sourceEl?: HTMLElement | null
  ) => void;
  jumpToEditionPage: (
    editionId: string,
    pageNum: number,
    citation?: CitationTarget,
    sourceEl?: HTMLElement | null
  ) => Promise<boolean>;

  setActiveSelection: (sel: SelectionContext | null) => void;
  setActiveThreadId: (id: string | null) => void;
  refreshEditions: (bookId: string) => Promise<EditionSummary[]>;
  setActiveEdition: (editionId: string, targetPage?: number) => Promise<boolean>;
  setCompareEdition: (editionId: string | null) => void;
  setInterleavedMode: (enabled: boolean) => void;
  setSegmentParallelState: (key: string, nextState: ParallelBlockState) => void;
  bumpParallelRevision: () => void;
  bumpContentRevision: () => void;

  loadModels: () => Promise<void>;
  saveAiConfig: (patch: Partial<AiRuntimeConfig>) => Promise<void>;
  reparseToc: (bookId: string, opts?: { edition?: string; scanTocOcr?: boolean }) => Promise<TocDocument>;
  refreshSource: (bookId: string, editionId?: string) => Promise<Awaited<ReturnType<typeof api.refreshSource>>>;
  replaceSourceFile: (
    bookId: string,
    file: File,
    editionId?: string,
    progress?: (percent: number) => void
  ) => Promise<Awaited<ReturnType<typeof api.refreshSource>>>;
  openBook: (bookId: string, preferredView?: "prelude" | "reader") => Promise<void>;
  refreshPrelude: (bookId: string) => Promise<void>;
  refreshThreads: (bookId: string) => Promise<void>;
  refreshHighlights: (bookId: string) => Promise<void>;
  persistReadingState: () => Promise<void>;
  closeBook: () => Promise<void>;
  progressError: string | null;
  progressBlocked: boolean;
}

let _saveTimer: ReturnType<typeof setTimeout> | null = null;

let saving: Promise<void> | undefined;
let _navSeq = 0;
let _refreshEditionsSeq = 0;
let _jumpNonce = 0;
const nextJumpNonce = () => ++_jumpNonce;

// A tab can go away before the normal scroll debounce fires.
export function flushReadingState() {
  if (_saveTimer) void useReaderStore.getState().persistReadingState();
}

export function getEffectivePageCount(
  doc: { source_type?: string; page_count?: number; reflow_overlay?: { page_count: number; page_mapped: boolean } | null } | null | undefined,
  renderMode: "pdf" | "reflow" = "reflow"
): number {
  if (!doc) return 1;
  if (
    renderMode === "reflow" &&
    doc.source_type === "pdf" &&
    doc.reflow_overlay &&
    !doc.reflow_overlay.page_mapped &&
    doc.reflow_overlay.page_count > 0
  ) {
    return doc.reflow_overlay.page_count;
  }
  return Math.max(1, doc.page_count ?? 1);
}

function editionPageCount(
  manifest: BookManifest | null,
  editions: EditionSummary[],
  editionId: string,
  renderMode: "pdf" | "reflow" = "reflow"
): number {
  if (!manifest) return 1;
  if (editionId === "primary") {
    return getEffectivePageCount(manifest.primary_doc, renderMode);
  }
  const fromManifest = manifest.editions?.find((e) => e.edition_id === editionId);
  if (fromManifest) {
    return getEffectivePageCount(fromManifest.doc, renderMode);
  }
  const fromSummary = editions.find((e) => e.edition_id === editionId);
  if (fromSummary) return Math.max(1, fromSummary.page_count);
  return getEffectivePageCount(manifest.primary_doc, renderMode);
}

function pickDefaultCompareEdition(
  activeEditionId: string,
  editions: EditionSummary[],
  currentCompare: string | null
): string | null {
  if (editions.length <= 1) return null;
  if (activeEditionId !== "primary") {
    return editions.some((e) => e.edition_id === "primary") ? "primary" : null;
  }
  const candidates = editions.filter((e) => !e.is_primary && e.edition_id !== activeEditionId);
  if (!candidates.length) return null;
  if (currentCompare && candidates.some((e) => e.edition_id === currentCompare)) {
    return currentCompare;
  }
  const ready = candidates.find((e) => e.alignment_status !== "none");
  return (ready ?? candidates[0]).edition_id;
}

function schedulePersist(getState: () => ReaderStore) {
  if (!getState().activeBookId) return;
  if (_saveTimer) clearTimeout(_saveTimer);
  _saveTimer = setTimeout(() => {
    void getState().persistReadingState();
  }, 1500);
}

async function reloadAfterSourceChange(
  bookId: string,
  get: () => ReaderStore,
  set: (partial: Partial<ReaderStore> | ((s: ReaderStore) => Partial<ReaderStore>)) => void
) {
  if (get().activeBookId !== bookId) return;
  const currentEd = get().activeEditionId;
  const [nextManifest, nextToc, nextEditions, nextPrelude, nextThreads] = await Promise.all([
    api.getBook(bookId),
    api.getToc(bookId, currentEd !== "primary" ? currentEd : undefined),
    api.listEditions(bookId).catch(() => get().editions),
    api.getPrelude(bookId),
    api.listThreads(bookId),
  ]);
  if (get().activeBookId !== bookId) return;
  set((s) => {
    const maxPages = editionPageCount(nextManifest, nextEditions, s.activeEditionId);
    const clampedCurrent = Math.max(1, Math.min(maxPages, s.panes.primary.currentPage || 1));
    const primaryMax = nextManifest.primary_doc.page_count;
    const clampedPrimary = Math.max(1, Math.min(primaryMax, s.lastPrimaryPage || 1));
    return {
      manifest: nextManifest,
      toc: nextToc,
      editions: nextEditions,
      prelude: nextPrelude,
      threads: nextThreads,
      lastPrimaryPage: clampedPrimary,
      pendingJump: null,
      contentRevision: s.contentRevision + 1,
      parallelRevision: s.parallelRevision + 1,
      panes: {
        ...s.panes,
        primary: {
          ...s.panes.primary,
          currentPage: clampedCurrent,
          currentPageLabel: String(clampedCurrent),
        },
      },
    };
  });
}

export const useReaderStore = create<ReaderStore>((set, get) => ({
  theme: "paper",
  progressError: null,
  progressBlocked: false,
  viewMode: "library",
  layoutMode: "single",

  activeBookId: null,
  manifest: null,
  toc: null,
  prelude: null,
  threads: [],
  activeThreadId: null,
  highlights: [],
  editions: [],
  activeEditionId: "primary",
  compareEditionId: null,
  interleavedMode: false,
  parallelStates: {},
  parallelRevision: 0,
  contentRevision: 0,
  lastPrimaryPage: 1,

  panes: {
    primary: { docSlot: "primary", currentPage: 1, currentPageLabel: "1", zoom: 1.15 },
    companion: null,
  },

  leftCollapsed: false,
  rightCollapsed: false,
  leftWidth: 276,
  rightWidth: 396,
  activeRightTab: "qa",

  activeSelection: null,
  dictionaryQuery: "",
  dictionaryContext: null,
  pendingJump: null,
  jumpReturn: null,

  modelPresets: [],
  defaultPreludeModel: { provider: "disabled", model: "" },
  providerOverride: null,
  connectionRequested: false,
  requestConnection: () => {
    const s = get();
    if (s.viewMode === "prelude") s.jumpToPage(s.panes.primary.currentPage);
    s.setRightCollapsed(false);
    s.setActiveRightTab("qa");
    set({ connectionRequested: true });
  },
  modelLoadError: null,
  geminiConfigured: false,
  aiConfig: null,
  cloudPresets: [],
  cliStatus: {},
  harnessCatalog: {},
  qaMode: "fast",
  selectedQaModel: null,
  setSelectedQaModel: (selectedQaModel) => set({ selectedQaModel }),

  setTheme: (theme) => {
    document.documentElement.setAttribute("data-theme", theme);
    set({ theme });
  },
  toggleTheme: () => {
    const next = get().theme === "paper" ? "dark" : "paper";
    document.documentElement.setAttribute("data-theme", next);
    set({ theme: next });
  },
  preludeChapterId: null,
  setViewMode: (viewMode, chapterId) => {
    set({ viewMode, preludeChapterId: chapterId ?? null });
    if (viewMode !== "library") schedulePersist(get);
  },
  setLeftCollapsed: (leftCollapsed) => {
    set({ leftCollapsed });
    schedulePersist(get);
  },
  setRightCollapsed: (rightCollapsed) => {
    set({ rightCollapsed });
    schedulePersist(get);
  },
  setLeftWidth: (leftWidth) => set({ leftWidth: Math.max(180, Math.min(480, leftWidth)) }),
  setRightWidth: (rightWidth) =>
    set({ rightWidth: Math.max(280, Math.min(680, rightWidth)) }),
  setActiveRightTab: (activeRightTab) => {
    set({ activeRightTab });
    schedulePersist(get);
  },

  setCurrentPage: (slot, pageNum, pageLabel) => {
    set((s) => {
      const pane = s.panes[slot];
      if (!pane) return s;
      return {
        lastPrimaryPage:
          slot === "primary" && s.activeEditionId === "primary" ? pageNum : s.lastPrimaryPage,
        panes: {
          ...s.panes,
          [slot]: {
            ...pane,
            currentPage: pageNum,
            currentPageLabel: pageLabel ?? String(pageNum),
          },
        },
      };
    });
    schedulePersist(get);
  },

  setZoom: (slot, zoom) => {
    const clamped = Math.round(Math.max(0.6, Math.min(2.4, zoom)) * 100) / 100;
    set((s) => {
      const pane = s.panes[slot];
      if (!pane) return s;
      return {
        panes: {
          ...s.panes,
          [slot]: { ...pane, zoom: clamped },
        },
      };
    });
    schedulePersist(get);
  },

  jumpToPage: (pageNum, bbox = null, slot = "primary", citation, sourceEl = null) => {
    const sNow = get();
    const total = editionPageCount(sNow.manifest, sNow.editions, sNow.activeEditionId);
    const safePage = Math.max(1, Math.min(total, pageNum));
    set((s) => ({
      viewMode: "reader",
      preludeChapterId: null,
      lastPrimaryPage:
        slot === "primary" && s.activeEditionId === "primary" ? safePage : s.lastPrimaryPage,
      panes: {
        ...s.panes,
        [slot]: s.panes[slot]
          ? { ...s.panes[slot]!, currentPage: safePage, currentPageLabel: String(safePage) }
          : s.panes[slot],
      },
      pendingJump: {
        docSlot: slot,
        pageNum: safePage,
        bbox,
        citation,
        sourceEl,
        nonce: nextJumpNonce(),
      },
    }));
    schedulePersist(get);
  },

  jumpToEditionPage: async (editionId, pageNum, citation, sourceEl = null) => {
    const s = get();
    const bookId = s.activeBookId;
    if (!bookId) return false;
    const reqSeq = ++_navSeq;
    if (editionId !== s.activeEditionId) {
      const ok = await get().setActiveEdition(editionId, pageNum);
      if (!ok) return false;
    } else if (_navSeq !== reqSeq) {
      return false;
    }
    const after = get();
    if (after.activeBookId !== bookId || after.activeEditionId !== editionId) return false;
    const total = editionPageCount(after.manifest, after.editions, editionId);
    const safePage = Math.max(1, Math.min(total, pageNum));
    set((cur) => ({
      viewMode: "reader",
      preludeChapterId: null,
      panes: {
        ...cur.panes,
        primary: {
          ...cur.panes.primary,
          currentPage: safePage,
          currentPageLabel: String(safePage),
        },
      },
      pendingJump: {
        docSlot: "primary",
        pageNum: safePage,
        bbox: citation?.search ? undefined : null,
        citation,
        sourceEl,
        nonce: nextJumpNonce(),
      },
    }));
    return true;
  },

  setDictionaryQuery: (dictionaryQuery) => set({ dictionaryQuery }),
  setDictionaryContext: (dictionaryContext) => set({ dictionaryContext }),
  setActiveSelection: (activeSelection) => set({ activeSelection }),
  setJumpReturn: (jumpReturn) => set({ jumpReturn }),
  setActiveThreadId: (activeThreadId) => {
    set({ activeThreadId });
    schedulePersist(get);
  },

  refreshEditions: async (bookId) => {
    const seq = ++_refreshEditionsSeq;
    const [nextManifest, nextEditions] = await Promise.all([
      api.getBook(bookId),
      api.listEditions(bookId),
    ]);
    if (_refreshEditionsSeq !== seq || get().activeBookId !== bookId) return [];
    const curActive = get().activeEditionId;
    const activeStillExists =
      curActive === "primary" || nextEditions.some((e) => e.edition_id === curActive);
    const nextCompare = pickDefaultCompareEdition(
      activeStillExists ? curActive : "primary",
      nextEditions,
      get().compareEditionId
    );
    const maxPages = editionPageCount(nextManifest, nextEditions, activeStillExists ? curActive : "primary", "reflow");
    set((cur) => ({
      manifest: nextManifest,
      editions: nextEditions,
      compareEditionId: nextCompare,
      panes: {
        ...cur.panes,
        primary: {
          ...cur.panes.primary,
          currentPage: Math.max(1, Math.min(maxPages, cur.panes.primary.currentPage)),
        },
      },
    }));
    if (!activeStillExists) {
      await get().setActiveEdition("primary", get().lastPrimaryPage);
    }
    return nextEditions;
  },

  setActiveEdition: async (editionId, targetPage) => {
    const s = get();
    const bookId = s.activeBookId;
    if (!bookId || !s.manifest) return false;
    if (editionId !== "primary" && !s.editions.some((e) => e.edition_id === editionId)) {
      return false;
    }
    if (editionId === s.activeEditionId) {
      if (targetPage !== undefined) get().jumpToPage(targetPage);
      return true;
    }
    const seq = ++_navSeq;
    const prevTotal = editionPageCount(s.manifest, s.editions, s.activeEditionId);
    const nextTotal = editionPageCount(s.manifest, s.editions, editionId);
    const mappedPage =
      targetPage !== undefined
        ? Math.max(1, Math.min(nextTotal, Math.round(targetPage)))
        : Math.max(
            1,
            Math.min(
              nextTotal,
              Math.round((s.panes.primary.currentPage * nextTotal) / Math.max(1, prevTotal))
            )
          );
    const nextToc = await api.getToc(bookId, editionId !== "primary" ? editionId : undefined);
    if (_navSeq !== seq || get().activeBookId !== bookId) return false;

    const latest = get();
    if (editionId !== "primary" && !latest.editions.some((e) => e.edition_id === editionId)) {
      return false;
    }
    const nextCompare = pickDefaultCompareEdition(editionId, latest.editions, null);
    set((cur) => ({
      activeEditionId: editionId,
      compareEditionId: nextCompare,
      interleavedMode: false,
      toc: nextToc,
      activeSelection: null,
      dictionaryQuery: "",
      dictionaryContext: null,
      jumpReturn: null,
      lastPrimaryPage:
        cur.activeEditionId === "primary" ? cur.panes.primary.currentPage : cur.lastPrimaryPage,
      panes: {
        ...cur.panes,
        primary: {
          ...cur.panes.primary,
          currentPage: mappedPage,
          currentPageLabel: String(mappedPage),
        },
      },
      pendingJump: {
        docSlot: "primary",
        pageNum: mappedPage,
        bbox: null,
        nonce: nextJumpNonce(),
      },
    }));
    return true;
  },

  setCompareEdition: (compareEditionId) => {
    const s = get();
    const active = s.activeEditionId;
    if (compareEditionId === null) {
      set({ compareEditionId: null });
      return;
    }
    if (compareEditionId === active) return;
    if (active !== "primary" && compareEditionId !== "primary") return;
    if (!s.editions.some((e) => e.edition_id === compareEditionId)) return;
    set({ compareEditionId });
  },

  setInterleavedMode: (interleavedMode) => {
    set({ interleavedMode, parallelStates: {} });
  },

  setSegmentParallelState: (key, nextState) => {
    set((s) => ({
      parallelStates: {
        ...s.parallelStates,
        [key]: nextState,
      },
    }));
  },

  bumpParallelRevision: () => {
    set((s) => ({ parallelRevision: s.parallelRevision + 1 }));
  },

  bumpContentRevision: () => {
    set((s) => ({
      contentRevision: s.contentRevision + 1,
      dictionaryContext: null,
    }));
  },

  loadModels: async () => {
    try {
      const { config, provider_override, ...data } = await api.getAiConfig();
      set({
        modelLoadError: null,
        aiConfig: config,
        providerOverride: provider_override,
        geminiConfigured: data.gemini_configured,
        cloudPresets: data.cloud_presets,
        modelPresets: data.model_presets,
        cliStatus: data.cli_status,
        harnessCatalog: data.harness_catalog ?? {},
        qaMode: config.qa_mode,
        defaultPreludeModel: {
          provider: provider_override ?? config.prelude_provider,
          model: config.prelude_model,
        },
      });
    } catch (err) {
      set({ modelLoadError: err instanceof Error ? err.message : "读取模型设置失败" });
    }
  },

  saveAiConfig: async (patch) => {
    const { config, cli_status } = await api.saveAiConfig(patch);
    const shouldClearOverride =
      patch.qa_provider !== undefined ||
      patch.qa_model !== undefined ||
      patch.qa_effort !== undefined;
    set((s) => ({
      aiConfig: config,
      cliStatus: cli_status,
      qaMode: config.qa_mode,
      ...(shouldClearOverride ? { selectedQaModel: null } : {}),
      defaultPreludeModel: {
        provider: s.providerOverride ?? config.prelude_provider,
        model: config.prelude_model,
      },
    }));
  },

  refreshSource: async (bookId, editionId) => {
    const edition = editionId ?? get().activeEditionId ?? "primary";
    const result = await api.refreshSource(bookId, edition);
    await reloadAfterSourceChange(bookId, get, set);
    return result;
  },

  replaceSourceFile: async (bookId, file, editionId, progress) => {
    const edition = editionId ?? get().activeEditionId ?? "primary";
    const result = await api.replaceSourceFile(bookId, file, edition, progress);
    await reloadAfterSourceChange(bookId, get, set);
    return result;
  },

  reparseToc: async (bookId, opts) => {
    const edition = opts?.edition ?? get().activeEditionId ?? "primary";
    const nextToc = await api.reparseToc(bookId, {
      edition,
      scanTocOcr: opts?.scanTocOcr,
    });
    const [nextManifest, nextEditions] = await Promise.all([
      api.getBook(bookId),
      api.listEditions(bookId).catch(() => get().editions),
    ]);
    if (get().activeBookId === bookId) {
      set({
        ...(get().activeEditionId === edition ? { toc: nextToc } : {}),
        manifest: nextManifest,
        editions: nextEditions,
      });
    }
    return nextToc;
  },

  openBook: async (bookId, preferredView) => {
    const seq = ++_navSeq;
    const [manifest, toc, prelude, readingState, threads, highlights, editions] =
      await Promise.all([
        api.getBook(bookId),
        api.getToc(bookId),
        api.getPrelude(bookId),
        api.getReadingState(bookId),
        api.listThreads(bookId),
        api.listHighlights(bookId),
        api.listEditions(bookId).catch(() => []),
      ]);
    if (_navSeq !== seq) return;

    const lastPage = Math.max(1, Math.min(manifest.primary_doc.page_count, readingState.last_page || 1));
    const nextView: "prelude" | "reader" =
      preferredView ??
      (readingState.view_mode === "reader" && lastPage > 1
        ? "reader"
        : "prelude");
    const defaultCompare = pickDefaultCompareEdition("primary", editions, null);

    set({
      activeBookId: bookId,
      progressError: null,
      progressBlocked: !!readingState.progress_blocked,
      manifest,
      toc,
      prelude,
      threads,
      activeThreadId: readingState.active_thread_id || threads[0]?.thread_id || null,
      highlights,
      editions,
      activeEditionId: "primary",
      compareEditionId: defaultCompare,
      interleavedMode: false,
      parallelStates: {},
      parallelRevision: 0,
      contentRevision: 0,
      lastPrimaryPage: lastPage,
      viewMode: nextView,
      preludeChapterId: null,
      layoutMode: readingState.layout_mode || "single",
      leftCollapsed: readingState.left_collapsed,
      rightCollapsed: readingState.right_collapsed,
      activeRightTab: readingState.active_right_tab || (manifest.primary_doc.has_text_layer ? "qa" : "marginalia"),
      activeSelection: null,
      dictionaryQuery: "",
  dictionaryContext: null,
      jumpReturn: null,
      panes: {
        primary: {
          docSlot: "primary",
          currentPage: lastPage,
          currentPageLabel: String(lastPage),
          zoom: readingState.zoom || 1.15,
        },
        companion: null,
      },
      pendingJump:
        nextView === "reader" && lastPage > 1
          ? {
              docSlot: "primary",
              pageNum: lastPage,
              resume: true,
              nonce: nextJumpNonce(),
            }
          : null,
    });
  },

  refreshPrelude: async (bookId) => {
    const [manifest, prelude] = await Promise.all([
      api.getBook(bookId),
      api.getPrelude(bookId),
    ]);
    if (get().activeBookId === bookId) set({ manifest, prelude });
  },

  refreshThreads: async (bookId) => {
    const threads = await api.listThreads(bookId);
    if (get().activeBookId !== bookId) return;
    set((s) => ({
      threads,
      activeThreadId: s.activeThreadId || threads[0]?.thread_id || null,
    }));
  },

  refreshHighlights: async (bookId) => {
    const highlights = await api.listHighlights(bookId);
    if (get().activeBookId === bookId) set({ highlights });
  },

  persistReadingState: async () => {
    if (_saveTimer) clearTimeout(_saveTimer);
    _saveTimer = null;
    const s = get();
    if (!s.activeBookId || s.progressBlocked || s.viewMode === "library") return;
    const payload: ReadingState = {
      last_page: s.activeEditionId === "primary" ? s.panes.primary.currentPage : s.lastPrimaryPage,
      zoom: s.panes.primary.zoom,
      view_mode: s.viewMode === "reader" ? "reader" : "prelude",
      layout_mode: s.layoutMode,
      left_collapsed: s.leftCollapsed,
      right_collapsed: s.rightCollapsed,
      active_right_tab: s.activeRightTab,
      active_thread_id: s.activeThreadId,
    };
    // Serialize writes so a slow earlier scroll can't overwrite the final page.
    const bookId = s.activeBookId;
    const save = async () => {
      try {
        await api.saveReadingState(bookId, payload);
        if (get().activeBookId === bookId) set({ progressError: null });
      } catch {
        if (get().activeBookId === bookId) set({
          progressError: "阅读进度保存失败，重开时请手动跳到第 " + payload.last_page + " 页。",
        });
      }
    };
    const task = saving ? saving.then(save) : save();
    saving = task;
    await task;
    if (saving === task) saving = undefined;
  },

  closeBook: async () => {
    const seq = ++_navSeq;
    const bookId = get().activeBookId;
    if (_saveTimer || get().progressError) await get().persistReadingState();
    else if (saving) await saving;
    // An in-flight save may overlap the last page change.
    if (_navSeq !== seq || get().activeBookId !== bookId) return;
    if (_saveTimer) await get().persistReadingState();
    if (_navSeq !== seq || get().activeBookId !== bookId) return;
    set({
      viewMode: "library",
      progressBlocked: false,
      activeBookId: null,
      connectionRequested: false,
      manifest: null,
      toc: null,
      prelude: null,
      threads: [],
      highlights: [],
      editions: [],
      activeEditionId: "primary",
      compareEditionId: null,
      interleavedMode: false,
      parallelStates: {},
      parallelRevision: 0,
      contentRevision: 0,
      lastPrimaryPage: 1,
      activeSelection: null,
      dictionaryQuery: "",
  dictionaryContext: null,
      pendingJump: null,
      jumpReturn: null,
    });
  },
}));
