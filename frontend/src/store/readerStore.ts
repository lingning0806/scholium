import { create } from "zustand";
import { api } from "../api/client";
import type {
  AiRuntimeConfig,
  BookManifest,
  CloudApiPreset,
  DocSlot,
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
  setDictionaryQuery: (query: string) => void;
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

  setActiveSelection: (sel: SelectionContext | null) => void;
  setActiveThreadId: (id: string | null) => void;

  loadModels: () => Promise<void>;
  saveAiConfig: (patch: Partial<AiRuntimeConfig>) => Promise<void>;
  reparseToc: (bookId: string) => Promise<TocDocument>;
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

// A tab can go away before the normal scroll debounce fires.
export function flushReadingState() {
  if (_saveTimer) void useReaderStore.getState().persistReadingState();
}

function schedulePersist(getState: () => ReaderStore) {
  if (!getState().activeBookId) return;
  if (_saveTimer) clearTimeout(_saveTimer);
  _saveTimer = setTimeout(() => {
    void getState().persistReadingState();
  }, 1500);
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
  setLeftWidth: (leftWidth) => set({ leftWidth: Math.max(210, Math.min(420, leftWidth)) }),
  setRightWidth: (rightWidth) =>
    set({ rightWidth: Math.max(300, Math.min(560, rightWidth)) }),
  setActiveRightTab: (activeRightTab) => {
    set({ activeRightTab });
    schedulePersist(get);
  },

  setCurrentPage: (slot, pageNum, pageLabel) => {
    set((s) => {
      const pane = s.panes[slot];
      if (!pane) return s;
      return {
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
    const total = get().manifest?.primary_doc.page_count ?? 1;
    const safePage = Math.max(1, Math.min(total, pageNum));
    set((s) => ({
      viewMode: "reader",
      preludeChapterId: null,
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
        nonce: Date.now() + Math.random(),
      },
    }));
    schedulePersist(get);
  },

  setDictionaryQuery: (dictionaryQuery) => set({ dictionaryQuery }),
  setActiveSelection: (activeSelection) => set({ activeSelection }),
  setJumpReturn: (jumpReturn) => set({ jumpReturn }),
  setActiveThreadId: (activeThreadId) => {
    set({ activeThreadId });
    schedulePersist(get);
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
    set({
      aiConfig: config,
      cliStatus: cli_status,
      qaMode: config.qa_mode,
      defaultPreludeModel: {
        provider: get().providerOverride ?? config.prelude_provider,
        model: config.prelude_model,
      },
    });
  },

  reparseToc: async (bookId) => {
    const nextToc = await api.reparseToc(bookId);
    const nextManifest = await api.getBook(bookId);
    set({ toc: nextToc, manifest: nextManifest });
    return nextToc;
  },

  openBook: async (bookId, preferredView) => {
    const [manifest, toc, prelude, readingState, threads, highlights] =
      await Promise.all([
        api.getBook(bookId),
        api.getToc(bookId),
        api.getPrelude(bookId),
        api.getReadingState(bookId),
        api.listThreads(bookId),
        api.listHighlights(bookId),
      ]);

    const lastPage = Math.max(1, Math.min(manifest.primary_doc.page_count, readingState.last_page || 1));
    const nextView: "prelude" | "reader" =
      preferredView ??
      (readingState.view_mode === "reader" && lastPage > 1
        ? "reader"
        : "prelude");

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
      viewMode: nextView,
      preludeChapterId: null,
      layoutMode: readingState.layout_mode || "single",
      leftCollapsed: readingState.left_collapsed,
      rightCollapsed: readingState.right_collapsed,
      activeRightTab: readingState.active_right_tab || (manifest.primary_doc.has_text_layer ? "qa" : "marginalia"),
      activeSelection: null,
      dictionaryQuery: "",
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
              nonce: Date.now(),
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
      last_page: s.panes.primary.currentPage,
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
    const bookId = get().activeBookId;
    if (_saveTimer || get().progressError) await get().persistReadingState();
    else if (saving) await saving;
    // An in-flight save may overlap the last page change.
    if (get().activeBookId !== bookId) return;
    if (_saveTimer) await get().persistReadingState();
    if (get().activeBookId !== bookId) return;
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
      activeSelection: null,
      dictionaryQuery: "",
      pendingJump: null,
      jumpReturn: null,
    });
  },
}));
