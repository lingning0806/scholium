import type {
  AiConfigResponse,
  AiRuntimeConfig,
  AiTestResult,
  AlignEditionResponse,
  AlignmentStats,
  AssetMountStatus,
  BookManifest,
  CitationRef,
  ContextManifest,
  EditionSummary,
  HighlightItem,
  HealthRun,
  ManualAnchorItem,
  ParallelPageResponse,
  SourcePreview,
  SourceLink,
  ArchivedRun,
  HealthDashboard,
  HealthPlan,
  LibraryBookItem,
  ModelTarget,
  ReadingMode,
  PageData,
  ReflowPage,
  OcrEngine, OcrAction, OcrJob, OcrVersion,
  OcrEngines,
  OcrRefinerInfo,
  OcrRefineLineResult,
  OcrRefineRegionResult,
  PageOcr,
  PreludeBundle,
  QaMessage,
  QaMode,
  QaThread,
  ReadingState,
  ReadingChoice,
  SearchHit,
  SegmentsDocument,
  SelectionContext,
  TermAuditResult,
  TermContextLookupRequest,
  TermContextLookupResult,
  BookTermAuditReport,
  TocDocument,
  ToolTraceItem,
  TranslationCheckResult,
  UpdateCheckResult,
} from "../types/bookpack";

const API_BASE = "/api/v1";

async function apiJson<T>(url: string, init?: RequestInit): Promise<T> {
  const resp = await fetch(`${API_BASE}${url}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
  });
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const data = await resp.json();
      detail = data.detail || detail;
    } catch {
      // ignore
    }
    throw new Error(detail);
  }
  return (await resp.json()) as T;
}

type ImportResult = { book_id: string; already_exists: boolean; manifest: BookManifest };
type ImportOptions = { profile: "auto" | "article" | "monograph"; title_override?: string };

export type TermPackSummary = {
  id: string;
  name: string;
  version: string;
  description: string;
  author: string;
  updated_at: string;
  source_url: string;
  enabled: boolean;
  entry_count: number;
};

export type TermPacksOverview = {
  local_bank: {
    available: boolean;
    source_files: string[];
    entry_count: number;
  };
  packs: TermPackSummary[];
};

export const offlineTrial = !!document.querySelector('meta[name="scholium-trial"][content="offline"]');
export const localFileImport = ["localhost", "127.0.0.1", "[::1]"].includes(window.location.hostname);

function uploadContentType(filename: string): string {
  if (/\.epub$/i.test(filename)) return "application/epub+zip";
  if (/\.(md|markdown)$/i.test(filename)) return "text/markdown; charset=utf-8";
  return "application/pdf";
}

export const api = {
  checkUpdate: (force = false) =>
    apiJson<UpdateCheckResult>(`/system/update-check${force ? "?force=true" : ""}`),
  libraryHealth: () => apiJson<HealthRun>("/library/health"),
  healthHistory: (offset: number) =>
    apiJson<HealthDashboard>(`/library/health/history?offset=${offset}`),
  archivedRun: (id: string) => apiJson<ArchivedRun>(`/library/health/history/${id}`),
  archiveReport: (id: string, format: "json" | "csv") =>
    `${API_BASE}/library/health/history/${id}/report?format=${format}`,
  acknowledgeHealth: (id: string) =>
    apiJson<{ read: boolean }>(`/library/health/history/${id}/acknowledge`, { method: "POST" }),
  setHealthPlan: (plan: Omit<HealthPlan, "next_at">) =>
    apiJson<HealthPlan>("/library/health/schedule", { method: "PUT", body: JSON.stringify(plan) }),
  healthReport: (runId: string, format: "csv" | "json") =>
    `${API_BASE}/library/health/report?run_id=${encodeURIComponent(runId)}&format=${format}`,
  matchSources: (run_id: string, alert_run_id: string, book_ids: string[], paths: string[], recursive: boolean) =>
    apiJson<SourcePreview>("/library/health/relink/preview", {
      method: "POST", body: JSON.stringify({ run_id, alert_run_id, book_ids, paths, recursive }),
    }),
  startMaintenance: (action: HealthRun["action"] | "pause" | "resume", run_id: string, book_ids: string[], alert_run_id = "", links?: Record<string, SourceLink>) =>
    apiJson<HealthRun>("/library/health", {
      method: "POST", body: JSON.stringify({ action, run_id, book_ids, alert_run_id, links }),
    }),
  dictionaryAssets: (query: string, signal: AbortSignal) =>
    apiJson<{ bank: { standard_zh: string; original_terms: string[]; notes: string; source_file: string }[];
      lexicons: { headword: string; lexicon_title: string; excerpt: string; pages: string }[] }>(
      "/assets/dictionary", { method: "POST", signal, body: JSON.stringify({ query }) }),
  listTermPacks: () =>
    apiJson<TermPacksOverview>("/assets/term-packs"),
  importTermPack: async (
    file: File,
    meta?: { name?: string; version?: string; description?: string; author?: string; source_url?: string }
  ): Promise<TermPackSummary> => {
    const form = new FormData();
    form.append("file", file);
    if (meta?.name) form.append("name", meta.name);
    if (meta?.version) form.append("version", meta.version);
    if (meta?.description) form.append("description", meta.description);
    if (meta?.author) form.append("author", meta.author);
    if (meta?.source_url) form.append("source_url", meta.source_url);
    const resp = await fetch(`${API_BASE}/assets/term-packs/import`, { method: "POST", body: form });
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try { detail = (await resp.json()).detail || detail; } catch { /* ignore */ }
      throw new Error(detail);
    }
    return (await resp.json()) as TermPackSummary;
  },
  installTermPackUrl: (url: string) =>
    apiJson<TermPackSummary>("/assets/term-packs/install-url", {
      method: "POST", body: JSON.stringify({ url }),
    }),
  syncTermPack: (packId: string) =>
    apiJson<TermPackSummary & { previous_version?: string }>(
      `/assets/term-packs/${encodeURIComponent(packId)}/sync`,
      { method: "POST" }
    ),
  updateTermPack: (packId: string, patch: { enabled?: boolean; source_url?: string }) =>
    apiJson<TermPackSummary>(`/assets/term-packs/${encodeURIComponent(packId)}`, {
      method: "PATCH", body: JSON.stringify(patch),
    }),
  deleteTermPack: (packId: string) =>
    apiJson<{ deleted: boolean; id: string }>(`/assets/term-packs/${encodeURIComponent(packId)}`, {
      method: "DELETE",
    }),
  exportTermPackUrl: (packId: string) =>
    `${API_BASE}/assets/term-packs/${encodeURIComponent(packId)}/export`,
  exportLocalTermPack: async (payload: {
    name: string;
    version?: string;
    description?: string;
    author?: string;
    source_url?: string;
    include_names?: boolean;
  }) => {
    const resp = await fetch(`${API_BASE}/assets/term-packs/export-local`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!resp.ok) {
      let detail = `HTTP ${resp.status}`;
      try { detail = (await resp.json()).detail || detail; } catch { /* ignore */ }
      throw new Error(detail);
    }
    return await resp.blob();
  },
  listBooks: () => apiJson<LibraryBookItem[]>("/books"),
  readingSample: () => apiJson<ImportResult>("/books/reading-sample", { method: "POST" }),
  importBook: (payload: ImportOptions & { abs_path: string }) =>
    apiJson<ImportResult>("/books/import", { method: "POST", body: JSON.stringify(payload) }),
  importFile: (file: File, options: ImportOptions, progress: (percent: number) => void) =>
    new Promise<ImportResult>((resolve, reject) => {
      if (!localFileImport) return reject(new Error("请在本机打开星注后再选择文件。"));
      const xhr = new XMLHttpRequest();
      xhr.open("POST", API_BASE + "/books/import-file?profile=" + options.profile);
      xhr.responseType = "json";
      xhr.setRequestHeader("Content-Type", uploadContentType(file.name));
      xhr.setRequestHeader("X-PDF-Name", encodeURIComponent(file.name));
      if (options.title_override) xhr.setRequestHeader("X-Book-Title", encodeURIComponent(options.title_override));
      xhr.upload.onprogress = event => {
        if (event.lengthComputable && event.total) progress(Math.floor(100 * event.loaded / event.total));
      };
      xhr.upload.onload = () => progress(100);
      xhr.onload = () => {
        if (xhr.status === 200 && xhr.response?.manifest) resolve(xhr.response);
        else reject(new Error(xhr.response?.detail || "未能导入 PDF，请检查本地服务。"));
      };
      xhr.onerror = () => reject(new Error("文件读取或传输失败。请确认文件已下载至本机，并重新选择。"));
      xhr.onabort = () => reject(new Error("文件传输已取消。"));
      xhr.send(file);
    }),
  getBook: (bookId: string) => apiJson<BookManifest>(`/books/${bookId}`),
  deleteBook: (bookId: string) =>
    apiJson<{ deleted: boolean }>(`/books/${bookId}`, { method: "DELETE" }),
  pdfUrl: (bookId: string, slot: "primary" | "companion" = "primary", edition?: string, version?: string) => {
    const base = edition
      ? `${API_BASE}/books/${bookId}/pdf?edition=${encodeURIComponent(edition)}`
      : `${API_BASE}/books/${bookId}/pdf?slot=${slot}`;
    return version ? `${base}&v=${encodeURIComponent(version.slice(0, 24))}` : base;
  },
  importPack: (file: File) =>
    apiJson<Pick<LibraryBookItem, "book_id" | "title" | "source_exists">[]>("/books/import-pack", {
      method: "POST", headers: { "Content-Type": "application/zip" }, body: file,
    }),
  exportPacks: (book_ids: string[]) => fetch(API_BASE + "/books/export-packs", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ book_ids }),
  }),
  exportPackUrl: (bookId: string) => `${API_BASE}/books/${bookId}/export-pack`,
  getToc: (bookId: string, edition?: string, overlay?: boolean) => {
    const params = new URLSearchParams();
    if (edition) params.set("edition", edition);
    if (overlay) params.set("overlay", "true");
    const qs = params.toString();
    return apiJson<TocDocument>(`/books/${bookId}/toc${qs ? `?${qs}` : ""}`);
  },
  reparseToc: (bookId: string, opts?: { edition?: string; scanTocOcr?: boolean }) => {
    const params = new URLSearchParams();
    if (opts?.edition) params.set("edition", opts.edition);
    if (opts?.scanTocOcr) params.set("scan_toc_ocr", "true");
    const qs = params.toString();
    return apiJson<TocDocument>(`/books/${bookId}/reparse-toc${qs ? `?${qs}` : ""}`, {
      method: "POST",
    });
  },
  listEditions: (bookId: string) =>
    apiJson<EditionSummary[]>(`/books/${bookId}/editions`),
  attachEdition: (
    bookId: string,
    payload: {
      path: string;
      label: string;
      short_label: string;
      edition_id?: string;
      language?: string;
      translator?: string;
      year?: number;
    }
  ) =>
    apiJson<{ edition: EditionSummary; manifest: BookManifest }>(`/books/${bookId}/editions`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  uploadEdition: (
    bookId: string,
    file: File,
    options: {
      label: string;
      short_label: string;
      edition_id?: string;
      language?: string;
      translator?: string;
      year?: number;
    },
    progress: (percent: number) => void
  ) =>
    new Promise<{ edition: EditionSummary; manifest: BookManifest }>((resolve, reject) => {
      if (!localFileImport) return reject(new Error("请在本机打开星注后再选择文件。"));
      const params = new URLSearchParams({
        label: options.label,
        short_label: options.short_label,
      });
      if (options.edition_id) params.set("edition_id", options.edition_id);
      if (options.language) params.set("language", options.language);
      if (options.translator) params.set("translator", options.translator);
      if (options.year !== undefined) params.set("year", String(options.year));

      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${API_BASE}/books/${bookId}/editions/upload?${params.toString()}`);
      xhr.responseType = "json";
      xhr.setRequestHeader("Content-Type", uploadContentType(file.name));
      xhr.setRequestHeader("X-PDF-Name", encodeURIComponent(file.name));
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable && event.total) {
          progress(Math.floor((100 * event.loaded) / event.total));
        }
      };
      xhr.upload.onload = () => progress(100);
      xhr.onload = () => {
        if (xhr.status === 200 && xhr.response?.manifest) resolve(xhr.response);
        else reject(new Error(xhr.response?.detail || "版本文件挂载失败，请检查文件完整性。"));
      };
      xhr.onerror = () => reject(new Error("文件读取或传输失败，请确认文件已下载至本机。"));
      xhr.onabort = () => reject(new Error("文件传输已取消。"));
      xhr.send(file);
    }),
  deleteEdition: (bookId: string, editionId: string) =>
    apiJson<{ deleted: boolean; book_id: string; edition_id: string }>(
      `/books/${bookId}/editions/${encodeURIComponent(editionId)}`,
      { method: "DELETE" }
    ),
  getEditionSegments: (
    bookId: string,
    editionId: string,
    startPage?: number,
    endPage?: number,
    q?: string,
    limit?: number
  ) => {
    const params = new URLSearchParams();
    if (startPage !== undefined) params.set("start_page", String(startPage));
    if (endPage !== undefined) params.set("end_page", String(endPage));
    if (q !== undefined && q.trim()) params.set("q", q.trim());
    if (limit !== undefined) params.set("limit", String(limit));
    const qs = params.toString();
    return apiJson<SegmentsDocument>(
      `/books/${bookId}/editions/${encodeURIComponent(editionId)}/segments${qs ? `?${qs}` : ""}`
    );
  },
  rebuildEditionSegments: (bookId: string, editionId: string) =>
    apiJson<SegmentsDocument>(
      `/books/${bookId}/editions/${encodeURIComponent(editionId)}/segments/rebuild`,
      { method: "POST" }
    ),
  alignEdition: (bookId: string, editionId: string) =>
    apiJson<AlignEditionResponse>(
      `/books/${bookId}/editions/${encodeURIComponent(editionId)}/align`,
      { method: "POST" }
    ),
  getEditionAlignment: (bookId: string, editionId: string) =>
    apiJson<AlignEditionResponse>(
      `/books/${bookId}/editions/${encodeURIComponent(editionId)}/alignment`
    ),
  getParallelSegments: (
    bookId: string,
    target: string,
    startPage: number,
    endPage: number,
    edition = "primary",
    minConfidence = 0
  ) =>
    apiJson<ParallelPageResponse>(
      `/books/${bookId}/parallel?edition=${encodeURIComponent(edition)}&target=${encodeURIComponent(target)}&start_page=${startPage}&end_page=${endPage}&min_confidence=${minConfidence}`
    ),
  addManualAnchor: (
    bookId: string,
    editionId: string,
    payload: { pivot_segment_ids: string[]; edition_segment_ids: string[] }
  ) =>
    apiJson<{
      book_id: string;
      edition_id: string;
      anchor: ManualAnchorItem | null;
      status: "none" | "ready" | "stale";
      stats: AlignmentStats;
    }>(`/books/${bookId}/editions/${encodeURIComponent(editionId)}/anchors`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  deleteManualAnchor: (bookId: string, editionId: string, anchorId: string) =>
    apiJson<{
      book_id: string;
      edition_id: string;
      deleted_anchor_id: string | null;
      status: "none" | "ready" | "stale";
      stats: AlignmentStats;
    }>(
      `/books/${bookId}/editions/${encodeURIComponent(editionId)}/anchors/${encodeURIComponent(anchorId)}`,
      { method: "DELETE" }
    ),
  ocrEngines: () => apiJson<OcrEngines>("/system/ocr"),
  ocrRefiners: () => apiJson<{ refiners: OcrRefinerInfo[] }>("/system/ocr/refiners"),
  refineOcr: (
    book: string,
    page: number,
    payload: {
      expected: string;
      line_indices?: number[];
      region_bbox?: [number, number, number, number];
      mode?: "auto" | "line" | "block";
      refiner?: string | null;
    },
    edition = "primary"
  ) =>
    apiJson<OcrRefineLineResult | OcrRefineRegionResult>(
      edition && edition !== "primary"
        ? `/books/${book}/ocr/${page}/refine?edition=${encodeURIComponent(edition)}`
        : `/books/${book}/ocr/${page}/refine`,
      {
        method: "POST",
        body: JSON.stringify(payload),
      }
    ),
  ocrJob: (book: string, edition = "primary") =>
    apiJson<OcrJob | null>(
      edition && edition !== "primary"
        ? `/books/${book}/ocr-job?edition=${encodeURIComponent(edition)}`
        : `/books/${book}/ocr-job`
    ),
  changeOcrJob: (
    book: string,
    action: OcrAction,
    job_id?: string,
    engine?: OcrEngine,
    language?: string,
    opts?: {
      edition_id?: string;
      start_page?: number;
      end_page?: number;
      auto_align?: boolean;
    }
  ) =>
    apiJson<OcrJob>(`/books/${book}/ocr-job`, {
      method: "POST",
      body: JSON.stringify({ action, job_id, engine, language, ...opts }),
    }),
  ocrVersions: (book: string, page: number, edition = "primary") =>
    apiJson<OcrVersion[]>(
      edition && edition !== "primary"
        ? `/books/${book}/ocr/${page}/versions?edition=${encodeURIComponent(edition)}`
        : `/books/${book}/ocr/${page}/versions`
    ),
  reviseOcr: (
    book: string,
    page: number,
    expected: string,
    edit: { lines: string[] } | { version: string },
    edition = "primary"
  ) =>
    apiJson<PageOcr>(
      edition && edition !== "primary"
        ? `/books/${book}/ocr/${page}/versions?edition=${encodeURIComponent(edition)}`
        : `/books/${book}/ocr/${page}/versions`,
      {
        method: "POST",
        body: JSON.stringify({ expected, ...edit }),
      }
    ),
  cachedOcr: (book: string, page: number, edition = "primary") =>
    apiJson<PageOcr | null>(
      edition && edition !== "primary"
        ? `/books/${book}/ocr/${page}?edition=${encodeURIComponent(edition)}`
        : `/books/${book}/ocr/${page}`
    ),
  recognizePage: (
    book: string,
    page: number,
    engine: OcrEngine,
    language: string,
    force: boolean,
    edition = "primary"
  ) =>
    apiJson<PageOcr>(
      edition && edition !== "primary"
        ? `/books/${book}/ocr/${page}?edition=${encodeURIComponent(edition)}`
        : `/books/${book}/ocr/${page}`,
      {
        method: "POST",
        body: JSON.stringify({ engine, language, force }),
      }
    ),
  getPage: (bookId: string, pageNum: number) =>
    apiJson<PageData>(`/books/${bookId}/pages/${pageNum}`),
  getReflowPages: (
    bookId: string,
    start: number,
    end: number,
    slot: "primary" | "companion" = "primary",
    signal?: AbortSignal,
    edition?: string
  ) =>
    apiJson<ReflowPage[]>(
      edition
        ? `/books/${bookId}/reflow?start=${start}&end=${end}&edition=${encodeURIComponent(edition)}`
        : `/books/${bookId}/reflow?start=${start}&end=${end}&slot=${slot}`,
      { signal }
    ),
  searchBook: (bookId: string, q: string, edition?: string) =>
    apiJson<SearchHit[]>(
      edition
        ? `/books/${bookId}/search?q=${encodeURIComponent(q)}&edition=${encodeURIComponent(edition)}`
        : `/books/${bookId}/search?q=${encodeURIComponent(q)}`
    ),
  getReadingState: (bookId: string) =>
    apiJson<ReadingState>(`/books/${bookId}/reading-state`),
  saveReadingState: (bookId: string, state: ReadingState) =>
    apiJson<ReadingState>(`/books/${bookId}/reading-state`, {
      method: "PATCH",
      keepalive: true,
      body: JSON.stringify(state),
    }),

  textHealth: (bookId: string, edition?: string) =>
    apiJson<{
      status: string;
      detail: string;
      can_repair: boolean;
      can_refresh_source?: boolean;
      source_error: string | null;
      source_issue?: string | null;
      edition_id?: string;
    }>(
      edition && edition !== "primary"
        ? `/books/${bookId}/text-health?edition=${encodeURIComponent(edition)}`
        : `/books/${bookId}/text-health`
    ),
  refreshSource: (bookId: string, edition?: string) =>
    apiJson<{
      edition_id: string;
      changed: boolean;
      old_sha256: string;
      new_sha256: string;
      old_pages: number;
      pages: number;
      prelude: number;
      qa: number;
      unverified: number;
    }>(
      edition && edition !== "primary"
        ? `/books/${bookId}/refresh-source?edition=${encodeURIComponent(edition)}`
        : `/books/${bookId}/refresh-source`,
      { method: "POST" }
    ),
  replaceSourceFile: (
    bookId: string,
    file: File,
    edition?: string,
    progress?: (percent: number) => void
  ) =>
    new Promise<{
      edition_id: string;
      changed: boolean;
      old_sha256: string;
      new_sha256: string;
      old_pages: number;
      pages: number;
      prelude: number;
      qa: number;
      unverified: number;
    }>((resolve, reject) => {
      if (!localFileImport) return reject(new Error("请在本机打开星注后再选择文件。"));
      const qs = edition && edition !== "primary" ? `?edition=${encodeURIComponent(edition)}` : "";
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${API_BASE}/books/${bookId}/replace-source-file${qs}`);
      xhr.responseType = "json";
      xhr.setRequestHeader("Content-Type", uploadContentType(file.name));
      xhr.setRequestHeader("X-PDF-Name", encodeURIComponent(file.name));
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable && event.total) {
          progress?.(Math.floor((100 * event.loaded) / event.total));
        }
      };
      xhr.upload.onload = () => progress?.(100);
      xhr.onload = () => {
        if (xhr.status === 200 && xhr.response?.edition_id) resolve(xhr.response);
        else reject(new Error(xhr.response?.detail || "替换新版原件失败，请检查文件完整性。"));
      };
      xhr.onerror = () => reject(new Error("文件读取或传输失败，请确认文件已下载至本机。"));
      xhr.onabort = () => reject(new Error("文件传输已取消。"));
      xhr.send(file);
    }),
  attachReflowOverlay: (
    bookId: string,
    absPath: string,
    edition?: string,
    ignorePageMarkers = false
  ) => {
    const qs = edition && edition !== "primary" ? `?edition=${encodeURIComponent(edition)}` : "";
    return apiJson<import("../types/bookpack").ReflowOverlayInfo>(
      `/books/${bookId}/reflow-overlay${qs}`,
      {
        method: "POST",
        body: JSON.stringify({
          abs_path: absPath,
          ignore_page_markers: ignorePageMarkers,
        }),
      }
    );
  },
  uploadReflowOverlay: (
    bookId: string,
    file: File,
    edition?: string,
    ignorePageMarkers = false
  ) =>
    new Promise<import("../types/bookpack").ReflowOverlayInfo>((resolve, reject) => {
      if (!localFileImport) return reject(new Error("请在本机打开星注后再选择文件。"));
      const params = new URLSearchParams();
      if (edition && edition !== "primary") params.set("edition", edition);
      if (ignorePageMarkers) params.set("ignore_page_markers", "true");
      const qs = params.toString();
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${API_BASE}/books/${bookId}/reflow-overlay-file${qs ? `?${qs}` : ""}`);
      xhr.responseType = "json";
      xhr.setRequestHeader("Content-Type", "text/markdown; charset=utf-8");
      xhr.setRequestHeader("X-PDF-Name", encodeURIComponent(file.name));
      xhr.onload = () => {
        if (xhr.status === 200 && xhr.response?.sha256) resolve(xhr.response);
        else reject(new Error(xhr.response?.detail || "绑定精排 Markdown 失败。"));
      };
      xhr.onerror = () => reject(new Error("文件传输失败，请重试。"));
      xhr.send(file);
    }),
  refreshReflowOverlay: (bookId: string, edition?: string) => {
    const qs = edition && edition !== "primary" ? `?edition=${encodeURIComponent(edition)}` : "";
    return apiJson<import("../types/bookpack").ReflowOverlayInfo>(
      `/books/${bookId}/reflow-overlay/refresh${qs}`,
      { method: "POST" }
    );
  },
  detachReflowOverlay: (bookId: string, edition?: string) => {
    const qs = edition && edition !== "primary" ? `?edition=${encodeURIComponent(edition)}` : "";
    return apiJson<{ detached: boolean; edition_id: string }>(
      `/books/${bookId}/reflow-overlay${qs}`,
      { method: "DELETE" }
    );
  },
  repairText: (bookId: string) =>
    apiJson<{ pages: number; prelude: number; qa: number; unverified: number }>(
      `/books/${bookId}/repair-text`, { method: "POST" }
    ),
  reverifyCitations: (bookId: string) =>
    apiJson<{ prelude: number; qa: number; unverified: number }>(
      `/books/${bookId}/citations/reverify`, { method: "POST" }
    ),
  getPrelude: (bookId: string) => apiJson<PreludeBundle>(`/books/${bookId}/prelude`),
  pausePrelude: (bookId: string, immediate: boolean) =>
    apiJson<{stage: string}>(`/books/${bookId}/prelude/pause`, {
      method: "POST", body: JSON.stringify({ immediate }),
    }),
  generatePrelude: (
    bookId: string,
    payload: {
      profile?: "auto" | "article" | "monograph";
      provider?: string;
      model?: string;
      force?: boolean;
      chapter_node_ids?: string[];
      include_ocr?: boolean;
      reviewed_only?: boolean;
    }
  ) =>
    apiJson<{ started: boolean; already_running?: boolean; already_ready?: boolean }>(
      `/books/${bookId}/prelude/generate`,
      { method: "POST", body: JSON.stringify(payload) }
    ),
  preludeStreamUrl: (bookId: string) => `${API_BASE}/books/${bookId}/prelude/stream`,

  listThreads: (bookId: string) => apiJson<QaThread[]>(`/books/${bookId}/threads`),
  createThread: (bookId: string, title?: string) =>
    apiJson<QaThread>(`/books/${bookId}/threads`, {
      method: "POST",
      body: JSON.stringify({ title: title || "新伴读对话" }),
    }),
  deleteThread: (bookId: string, threadId: string) =>
    apiJson<{ deleted: boolean }>(`/books/${bookId}/threads/${threadId}`, {
      method: "DELETE",
    }),
  resetThreadSession: (bookId: string, threadId: string) =>
    apiJson<{ reset: boolean; thread_id: string }>(
      `/books/${bookId}/threads/${threadId}/reset-session`,
      { method: "POST" }
    ),

  listHighlights: (bookId: string) =>
    apiJson<HighlightItem[]>(`/books/${bookId}/highlights`),
  addHighlight: (
    bookId: string,
    payload: {
      doc_slot?: "primary" | "companion";
      edition_id?: string | null;
      block_id?: string | null;
      segment_id?: string | null;
      page_num: number;
      text: string;
      rects: number[][];
      ocr_revision?: string | null;
      note?: string;
      study?: HighlightItem["study"];
      color?: "gold" | "vermilion" | "slate";
    }
  ) =>
    apiJson<HighlightItem>(`/books/${bookId}/highlights`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  translate: (bookId: string, payload: ModelTarget & {
    page_num: number; text: string; ocr_revision?: string | null; target: string;
    edition_id?: string | null; segment_id?: string | null;
    terms: {original: string; preferred: string}[];
  }) => apiJson<ModelTarget & {translation: string; source: string}>(
    `/books/${bookId}/translate`, { method: "POST", body: JSON.stringify(payload) }),
  termAudit: (
    bookId: string,
    payload: {
      source_edition_id: string;
      source_segment_id: string;
      target_edition_id: string;
      extra_terms?: { original: string; preferred: string }[];
    }
  ) =>
    apiJson<TermAuditResult>(`/books/${bookId}/term-audit`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  bookTermAudit: (
    bookId: string,
    editionId: string,
    payload?: {
      only_mismatches?: boolean;
      start_page?: number;
      end_page?: number;
      extra_terms?: { original: string; preferred: string }[];
    }
  ) =>
    apiJson<BookTermAuditReport>(
      `/books/${bookId}/editions/${encodeURIComponent(editionId)}/term-audit`,
      {
        method: "POST",
        body: JSON.stringify(payload ?? {}),
      }
    ),
  getTranslationCheck: (
    bookId: string,
    params: {
      source_edition_id: string;
      source_segment_id: string;
      target_edition_id: string;
    }
  ) => {
    const q = new URLSearchParams(params);
    return apiJson<TranslationCheckResult | null>(
      `/books/${bookId}/translation-check?${q.toString()}`
    );
  },
  runTranslationCheck: (
    bookId: string,
    payload: ModelTarget & {
      effort?: string | null;
      source_edition_id: string;
      source_segment_id: string;
      target_edition_id: string;
      extra_terms?: { original: string; preferred: string }[];
      force?: boolean;
    }
  ) =>
    apiJson<TranslationCheckResult>(`/books/${bookId}/translation-check`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  termContextLookup: (
    bookId: string,
    payload: TermContextLookupRequest,
    signal?: AbortSignal
  ) =>
    apiJson<TermContextLookupResult>(`/books/${bookId}/term-lookup`, {
      method: "POST",
      body: JSON.stringify(payload),
      signal,
    }),
  reviseNote: (
    bookId: string,
    item: HighlightItem,
    note: string,
    updates?: {
      color?: HighlightItem["color"];
      kind?: HighlightItem["study"] extends infer S ? (S extends { kind: infer K } ? K : never) : never;
      locator?: string;
    }
  ) =>
    apiJson<HighlightItem>(`/books/${bookId}/highlights/${item.highlight_id}`, {
      method: "PATCH",
      body: JSON.stringify({ previous: item.note, note, ...updates }),
    }),
  deleteHighlight: (bookId: string, highlightId: string) =>
    apiJson<{ deleted: boolean }>(`/books/${bookId}/highlights/${highlightId}`, {
      method: "DELETE",
    }),

  assetsStatus: () => apiJson<AssetMountStatus[]>("/system/assets-status"),
  getAiConfig: () => apiJson<AiConfigResponse>("/ai/config"),
  saveAiConfig: (payload: Partial<AiRuntimeConfig>) =>
    apiJson<{ saved: boolean; config: AiRuntimeConfig; cli_status: Record<string, boolean> }>(
      "/ai/config",
      { method: "POST", body: JSON.stringify(payload) }
    ),
  testAiConnection: (payload: {
    provider?: string | null;
    model?: string | null;
    effort?: string | null;
    base_url?: string | null;
    api_key?: string | null;
  }) =>
    apiJson<AiTestResult>("/ai/test", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};

export interface QaStreamHandlers {
  onContextManifest: (threadId: string, manifest: ContextManifest) => void;
  onSession?: (payload: {
    thread_id: string;
    native_session_id: string;
    provider: string;
    model: string;
  }) => void;
  onStatus?: (message: string) => void;
  onThinking?: (payload: {
    delta: string;
    thinking_tokens: number;
    duration_seconds?: number | null;
  }) => void;
  onToolStart?: (tool: ToolTraceItem) => void;
  onToolDone?: (tool: ToolTraceItem) => void;
  onDelta: (delta: string) => void;
  onCitationsVerified: (content: string, citations: CitationRef[]) => void;
  onDone: (
    threadId: string,
    message: QaMessage,
    nativeSessionId?: string | null
  ) => void;
  onError: (msg: string) => void;
}

export class ModelChanged extends Error {
  constructor(readonly target: ModelTarget, readonly mode: ReadingMode) {
    super("本次模型已变化，请确认后发送");
  }
}

export async function streamQaRequest(
  bookId: string,
  payload: {
    thread_id?: string | null;
    question: string;
    page_num: number;
    active_edition_id?: string | null;
    parallel_edition_id?: string | null;
    selection?: SelectionContext | null;
    ocr_revision?: string;
    include_ocr?: boolean;
    reviewed_only?: boolean;
    provider?: string | null;
    model?: string | null;
    effort?: string | null;
    mode?: QaMode;
    reading_mode?: ReadingChoice;
    expected_model?: ModelTarget | null;
    reset_native_session?: boolean;
  },
  handlers: QaStreamHandlers,
  signal?: AbortSignal
): Promise<void> {
  const resp = await fetch(`${API_BASE}/books/${bookId}/qa/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal,
  });

  if (!resp.ok || !resp.body) {
    const detail = (await resp.json().catch(() => null))?.detail;
    if (resp.status === 409 && detail?.code === "model_changed") {
      throw new ModelChanged({ provider: detail.provider, model: detail.model }, detail.reading_mode);
    }
    if (typeof detail === "string") throw new Error(detail);
    throw new Error(`流式问答失败: HTTP ${resp.status}`);
  }

  const reader = resp.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    const blocks = buffer.split("\n\n");
    buffer = blocks.pop() || "";

    for (const rawBlock of blocks) {
      const lines = rawBlock.split("\n");
      let eventName = "message";
      const dataParts: string[] = [];
      for (const ln of lines) {
        if (ln.startsWith("event:")) {
          eventName = ln.slice(6).trim();
        } else if (ln.startsWith("data:")) {
          dataParts.push(ln.slice(5).trim());
        }
      }
      if (!dataParts.length) continue;
      const rawJson = dataParts.join("\n");
      try {
        const parsed = JSON.parse(rawJson);
        if (eventName === "context_manifest") {
          handlers.onContextManifest(parsed.thread_id, parsed.manifest);
        } else if (eventName === "session") {
          handlers.onSession?.(parsed);
        } else if (eventName === "status") {
          handlers.onStatus?.(parsed.message || "");
        } else if (eventName === "thinking") {
          handlers.onThinking?.(parsed);
        } else if (eventName === "tool_start") {
          handlers.onToolStart?.(parsed as ToolTraceItem);
        } else if (eventName === "tool_done") {
          handlers.onToolDone?.(parsed as ToolTraceItem);
        } else if (eventName === "delta") {
          handlers.onDelta(parsed.delta || "");
        } else if (eventName === "citations_verified") {
          handlers.onCitationsVerified(parsed.content || "", parsed.citations || []);
        } else if (eventName === "done") {
          await handlers.onDone(
            parsed.thread_id,
            parsed.message,
            parsed.native_session_id ?? null
          );
        } else if (eventName === "error") {
          handlers.onError(parsed.message || "流式问答异常");
        }
      } catch {
        // ignore partial JSON
      }
    }
  }
}
