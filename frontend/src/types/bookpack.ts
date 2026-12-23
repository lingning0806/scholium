export type EvidenceTier =
  | "book_text"
  | "ocr"
  | "reviewed"
  | "local_library"
  | "term_bank"
  | "personal_note"
  | "model_inference";

export type DocSlot = "primary" | "companion";

export interface ReflowOverlayInfo {
  abs_path: string;
  sha256: string;
  filename: string;
  page_count: number;
  page_mapped: boolean;
  ignore_page_markers?: boolean;
  updated_at: string;
}

export interface DocSlotInfo {
  slot: string;
  source_type: "pdf" | "epub" | "markdown";
  abs_path: string;
  sha256: string;
  file_size_bytes: number;
  language: string;
  page_count: number;
  has_text_layer: boolean;
  textless_pages: number[];
  avg_chars_per_page: number;
  toc_source:
    | "pdf_outline"
    | "printed_toc"
    | "heuristic"
    | "markdown_headings"
    | "epub_toc"
    | "ocr_toc"
    | "ocr_headings"
    | "projected";
  extracted_at: string;
  reflow_overlay?: ReflowOverlayInfo | null;
}

export interface EditionEntry {
  edition_id: string;
  label: string;
  short_label: string;
  language: string;
  translator?: string | null;
  year?: number | null;
  doc: DocSlotInfo;
  alignment: {
    status: "none" | "ready" | "stale";
    strategy?: string | null;
    updated_at?: string | null;
  };
  created_at: string;
  updated_at: string;
}

export interface EditionSummary {
  edition_id: string;
  is_primary: boolean;
  is_pivot: boolean;
  label: string;
  short_label: string;
  language: string;
  source_type: "pdf" | "epub" | "markdown";
  page_count: number;
  translator?: string | null;
  year?: number | null;
  source_exists: boolean;
  has_text_layer?: boolean;
  textless_count?: number;
  ocr_page_count?: number;
  segment_count: number;
  alignment_status: "none" | "ready" | "stale";
  alignment_strategy?: string | null;
  has_reflow_overlay?: boolean;
  reflow_overlay_name?: string | null;
}

export interface SourceSpan {
  page_num: number;
  page_label: string;
  block_ids: string[];
  bbox: number[];
  text: string;
  char_start: number;
  char_end: number;
  reflow_block_id?: string | null;
  margin_markers: string[];
  spine_href?: string | null;
}

export interface SegmentRecord {
  segment_id: string;
  edition_id: string;
  source_revision: string;
  kind: "heading" | "paragraph" | "quote" | "footnote";
  level: number;
  chapter_id?: string | null;
  chapter_title?: string | null;
  text: string;
  normalized_hash: string;
  prefix: string;
  suffix: string;
  margin_markers: string[];
  fragments: SourceSpan[];
  text_source?: "native" | "ocr_machine" | "ocr_reviewed";
  ocr_low_confidence?: boolean;
  stale: boolean;
}

export interface SegmentsDocument {
  schema_version: string;
  edition_id: string;
  source_sha256: string;
  source_revision: string;
  segment_count: number;
  segments: SegmentRecord[];
}

export interface AlignmentStats {
  chapter_count: number;
  link_count: number;
  high_confidence_count: number;
  medium_confidence_count: number;
  low_confidence_count: number;
  locked_count: number;
  stale_count: number;
  manual_anchor_count: number;
}

export interface ManualAnchorItem {
  anchor_id: string;
  pivot_segment_ids: string[];
  edition_segment_ids: string[];
  created_at: string;
  pivot_revision: string;
  edition_revision: string;
}

export interface AlignEditionResponse {
  book_id: string;
  edition_id: string;
  pivot_edition_id: string;
  status: "none" | "ready" | "stale";
  strategy: string;
  stats: AlignmentStats;
  page_label_map: Record<string, number>;
  chapter_map: { primary_node_id: string; companion_node_id: string; confidence: number }[];
  updated_at?: string | null;
  manual_anchors?: ManualAnchorItem[];
}

export interface ParallelTargetFragment {
  segment_id: string;
  kind: "heading" | "paragraph" | "quote" | "footnote";
  text: string;
  start_page: number;
  end_page: number;
  page_labels: string[];
  margin_markers: string[];
  text_source?: "native" | "ocr_machine" | "ocr_reviewed";
  ocr_low_confidence?: boolean;
}

export interface ParallelSegmentMatch {
  source_segment_id: string;
  status: "matched" | "low_confidence" | "unmatched" | "stale";
  confidence: number;
  method: string;
  locked: boolean;
  stale: boolean;
  link_id?: string | null;
  unmatched_reason?: "not_covered" | "untranslated" | "insufficient_evidence" | null;
  combined_text: string;
  has_ocr?: boolean;
  ocr_reviewed_only?: boolean;
  ocr_low_confidence?: boolean;
  target_segments: ParallelTargetFragment[];
}

export interface ParallelPageResponse {
  book_id: string;
  source_edition_id: string;
  target_edition_id: string;
  target_label: string;
  target_short_label: string;
  target_language: string;
  alignment_status: "none" | "ready" | "stale";
  start_page: number;
  end_page: number;
  target_ocr_covered_pages?: number | null;
  target_total_pages?: number | null;
  matches: ParallelSegmentMatch[];
}

export interface BookManifest {
  schema_version: string;
  book_id: string;
  profile: "auto" | "article" | "monograph";
  title: string;
  authors: string[];
  translator?: string | null;
  year?: number | null;
  primary_doc: DocSlotInfo;
  companion_doc: DocSlotInfo | null;
  alignment: {
    status: "none" | "ready" | "stale";
    strategy?: string | null;
    updated_at?: string | null;
  };
  alignment_pivot_id?: string;
  editions?: EditionEntry[];
  prelude_state: PreludeCoverage & {
    status: "idle" | "running" | "paused" | "ready" | "error";
    profile_used?: "article" | "monograph" | null;
    provider?: string | null;
    model?: string | null;
    generated_at?: string | null;
    error_message?: string | null;
    token_usage: { input: number; output: number; total: number };
  };
  created_at: string;
  updated_at: string;
}

export interface LibraryBookItem {
  progress_blocked?: boolean;
  book_id: string;
  title: string;
  authors: string[];
  language: string;
  page_count: number;
  source_type?: "pdf" | "epub" | "markdown";
  profile: "auto" | "article" | "monograph";
  prelude_status: "idle" | "running" | "paused" | "ready" | "error";
  prelude_profile_used?: "article" | "monograph" | null;
  last_page: number;
  source_abs_path: string;
  local_copy?: boolean;
  source_exists: boolean;
  has_companion: boolean;
  edition_count?: number;
  has_text_layer: boolean;
  textless_count: number;
  updated_at: string;
}

export interface TocNode {
  node_id: string;
  title: string;
  level: number;
  start_page: number;
  end_page: number;
  children: TocNode[];
}

export interface TocDocument {
  doc_slot: string;
  nodes: TocNode[];
}

export type InlineStyleKind = "em" | "strong" | "sup" | "sub" | "code";

export interface InlineStyleSpan {
  start: number;
  end: number;
  style: InlineStyleKind;
}

export interface PageBlock {
  block_id: string;
  kind: "heading" | "paragraph" | "quote" | "list_item" | "table" | "footnote" | "header_footer";
  text: string;
  bbox: number[];
  level?: number | null;
  inline_styles?: InlineStyleSpan[] | null;
  table_rows?: string[][] | null;
}

export interface PageData {
  page_num: number;
  page_label: string;
  width_pt: number;
  height_pt: number;
  chapter_node_id?: string | null;
  text: string;
  blocks: PageBlock[];
}

export type ReflowBlockKind = "heading" | "paragraph" | "quote" | "list_item" | "table" | "footnote";

export interface ReflowBlock {
  block_id: string;
  kind: ReflowBlockKind;
  text: string;
  bbox: number[];
  level: number;
  continued_from_prev: boolean;
  margin_markers?: string[];
  source_block_ids?: string[];
  segment_id?: string | null;
  fragment_index?: number;
  fragment_count?: number;
  inline_styles?: InlineStyleSpan[];
  table_rows?: string[][];
}

export interface InlineNoteItem {
  label: string;
  raw_marker: string;
  text: string;
  source: "page_footnote" | "chapter_endnote" | "epub_note" | "markdown_note" | "endnote_backref";
  target_page: number;
  block_id?: string | null;
  body_marker?: string | null;
  char_start?: number | null;
  char_end?: number | null;
}

export interface ReflowPage {
  page_num: number;
  page_label: string;
  chapter_title?: string | null;
  source: "native" | "ocr_reviewed" | "ocr_machine" | "scan_only";
  page_role?: "body" | "copyright" | "toc" | "abbreviations" | "frontmatter_sparse";
  ocr_revision?: string | null;
  blocks: ReflowBlock[];
  notes?: InlineNoteItem[];
  from_overlay?: boolean;
}

export interface ChapterBrief {
  node_id: string;
  title: string;
  start_page: number;
  end_page: number;
  core_thesis: string;
  argument_steps: string[];
  polemical_targets: string[];
  key_terms: string[];
  key_pages: number[];
  evidence_tier: EvidenceTier;
}

export interface GlossaryEntry {
  id: string;
  original_term: string;
  language: string;
  standard_zh: string;
  book_specific_sense: string;
  first_page: number;
  key_pages: number[];
  evidence_tier: EvidenceTier;
  term_bank_match?: Record<string, unknown> | null;
}

export interface CitationEntry {
  id: string;
  raw_ref: string;
  normalized_key: string;
  author: string;
  work: string;
  mentioned_pages: number[];
  page_bboxes?: Record<number, number[]>;
  page_segments?: Record<number, [string, string]>;
  local_status: "unverified_phase1" | "matched_local" | "missing_local";
  local_locator?: {
    edition_title?: string;
    volume_key?: string;
    page?: string;
    rel_path?: string;
    excerpt?: string;
  } | null;
  evidence_tier: EvidenceTier;
}

interface PreludeCoverage {
  scope?: "full" | "partial";
  covered_node_ids?: string[];
  selected_node_ids?: string[];
  completed_batches?: number;
  total_batches?: number;
}

export interface PreludeBundle extends PreludeCoverage {
  ocr_sources?: Record<number, OcrSource>;
  stale_ocr?: number[];
  book_id: string;
  status: "idle" | "running" | "paused" | "ready" | "error";
  profile_used?: "article" | "monograph" | null;
  reading_map_md: string;
  context_memo_md: string;
  chapter_briefs: ChapterBrief[];
  glossary: GlossaryEntry[];
  citations: CitationEntry[];
  inline_citations?: CitationRef[];
}

export interface ReadingState {
  progress_blocked?: boolean;
  last_page: number;
  zoom: number;
  view_mode: "prelude" | "reader";
  layout_mode: "single" | "split";
  left_collapsed: boolean;
  right_collapsed: boolean;
  active_right_tab: "qa" | "marginalia" | "glossary";
  active_thread_id?: string | null;
  updated_at?: string | null;
}

export interface StudyNote {
  kind: "摘录" | "疑问" | "解释" | "假说" | "反例" | "待核查" | "译文";
  locator: string;
  page_label: string;
  translation: string;
  translated_by: string;
  target: string;
}

export interface HighlightItem {
  study?: StudyNote | null;
  ocr_revision?: string | null;
  highlight_id: string;
  doc_slot: string;
  edition_id?: string | null;
  block_id?: string | null;
  segment_id?: string | null;
  page_num: number;
  text: string;
  rects: number[][];
  note: string;
  color: "gold" | "vermilion" | "slate";
  created_at: string;
}

export function highlightEditionId(h: Pick<HighlightItem, "edition_id" | "doc_slot">): string {
  return h.edition_id || (h.doc_slot === "companion" ? "companion" : "primary");
}

export interface SelectionContext {
  ocr_revision?: string | null;
  doc_slot: DocSlot;
  edition_id?: string | null;
  block_id?: string | null;
  segment_id?: string | null;
  page_num: number;
  selected_text: string;
  rects: number[][];
}

export type ReadingMode = "guide" | "close" | "research";
export type ReadingChoice = "auto" | ReadingMode;

export interface ContextManifest {
  book_ocr?: boolean;
  ocr_sources?: Record<number, OcrSource>;
  ocr_revision?: string | null;
  active_edition_id?: string | null;
  parallel_edition_id?: string | null;
  parallel_edition_label?: string | null;
  parallel_low_confidence?: boolean;
  reading_mode?: ReadingMode | null;
  previous_reading_mode?: ReadingMode | null;
  mode_source?: "question" | "manual" | "auto" | "followup" | null;
  budget_tokens: number;
  estimated_input_tokens: number;
  focus_page: number;
  has_selection: boolean;
  chapter_node_id?: string | null;
  chapter_title?: string | null;
  injected_terms: string[];
  recalled_pages: number[];
  history_turns: number;
  layers_summary: string[];
}

export interface CitationRef {
  page_num: number;
  edition_id?: string | null;
  edition_short_label?: string | null;
  printed_page_label?: string | null;
  verified: boolean;
  phrase?: string | null;
  requested_quote?: string | null;
  segments?: [string, string] | null;
  snippet: string;
  bbox?: number[] | null;
  tier: EvidenceTier;
}

export type QaMode = "fast" | "agent";

export type EffortLevel = "none" | "low" | "medium" | "high" | "xhigh" | "max";

export type ProviderKind =
  | "gemini"
  | "disabled"
  | "claude_cli"
  | "codex_cli"
  | "deepseek"
  | "openai_compat"
  | "ollama"
  | "mock";

export interface HarnessModelFamily {
  id: string;
  label: string;
  efforts: EffortLevel[];
  default_effort: EffortLevel;
  supports_suffix_slug: boolean;
}

export type HarnessCatalog = Record<string, HarnessModelFamily[]>;

export interface ToolTraceItem {
  tool_id: string;
  tool_name: string;
  args_preview: string;
  output_preview: string;
  status: "running" | "done" | "error";
  duration_seconds?: number | null;
}

export interface QaMessage {
  ocr_revision?: string | null;
  message_id: string;
  role: "user" | "assistant";
  content: string;
  created_at: string;
  selection?: SelectionContext | null;
  context_manifest?: ContextManifest | null;
  citations: CitationRef[];
  provider?: string | null;
  model?: string | null;
  effort?: string | null;
  mode?: QaMode;
  thinking_tokens?: number;
  thinking_seconds?: number | null;
  tool_traces?: ToolTraceItem[];
  usage?: {
    input_tokens?: number;
    output_tokens?: number;
    total_tokens?: number;
    thinking_tokens?: number;
    cache_read_tokens?: number;
  } | null;
}

export interface QaThread {
  thread_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  messages: QaMessage[];
  native_session_id?: string | null;
  native_provider?: string | null;
  native_model?: string | null;
  mode?: QaMode;
}

export interface CloudApiPreset {
  id: string;
  label: string;
  provider: "gemini" | "deepseek" | "openai_compat" | "ollama";
  base_url: string;
  default_model: string;
  requires_key: boolean;
}

export interface ModelTarget {
  provider: ProviderKind;
  model: string;
}

export interface AiRuntimeConfig {
  reading_models: Partial<Record<ReadingMode, ModelTarget>>;
  qa_provider: ProviderKind;
  qa_model: string;
  qa_effort: EffortLevel;
  qa_mode: QaMode;
  prelude_provider: ProviderKind;
  prelude_model: string;
  prelude_effort: EffortLevel;
  allow_bookpack_tools: boolean;
  allow_library_mcp: boolean;
  deepseek_api_key: string;
  deepseek_base_url: string;
  openai_api_key: string;
  openai_base_url: string;
  openai_model: string;
  ollama_base_url: string;
  ollama_model: string;
}

export interface AiConfigResponse {
  provider_override: ProviderKind | null;
  gemini_configured: boolean;
  config: AiRuntimeConfig;
  cloud_presets: CloudApiPreset[];
  cli_status: Record<string, boolean>;
  model_presets: ModelPreset[];
  harness_catalog?: HarnessCatalog;
}

export interface AiTestResult {
  ok: boolean;
  provider: string;
  model: string;
  latency_ms: number;
  reply: string;
  native_harness_supported: boolean;
  error?: string | null;
}

export interface SearchHit {
  phrase?: string;
  ocr?: OcrSource | null;
  page_num: number;
  page_label: string;
  chapter_node_id?: string | null;
  snippet: string;
  bbox?: number[] | null;
  source_kind?: "pdf" | "overlay_mapped" | "overlay_unmapped" | "epub" | "markdown" | null;
}

export interface ModelPreset extends ModelTarget {
  id: string;
  label: string;
  recommended_for: string[];
}

export interface AssetMountStatus {
  key: string;
  label: string;
  path: string;
  exists: boolean;
  read_only: boolean;
  note: string;
}

export interface HealthRow {
  batch_id: string;
  book_id: string;
  title: string;
  issue: "pending" | "ok" | "missing" | "corrupt" | "stale" | "legacy" |
    "pdf_missing" | "pdf_changed" | "unavailable" | "removed";
  detail: string;
  eligible: boolean;
  state: "queued" | "working" | "checked" | "blocked" | "failed" | "repaired" | "skipped";
  operation: "scan" | "repair" | "relink";
}

export interface HealthRun {
  scheduled: boolean;
  run_id: string;
  action: "scan" | "repair" | "retry" | "recheck" | "relink";
  alert_run_id?: string;
  paused: boolean;
  pause_requested: boolean;
  recoveries: number;
  updated_at: string;
  error: string;
  running: boolean;
  total: number;
  done: number;
  rows: HealthRow[];
}

export interface HealthPlan {
  frequency: "off" | "daily" | "weekly";
  weekday: number;
  at: string;
  next_at: string | null;
}

export interface HealthSummary extends Omit<HealthRun, "rows"> {
  books: number;
  healthy: number;
  failed: number;
  repaired: number;
  linked?: number;
  blocked: number;
  alerts: number;
  outstanding?: number;
  unread?: boolean;
  comparison?: { baseline: string; added: number; removed: number; new_issues: number;
    resolved: number; changed: number };
}

export interface HealthDashboard {
  total: number;
  unread: number;
  history: HealthSummary[];
  notices: HealthSummary[];
  pending: HealthSummary[];
  pending_books: number;
  pending_total: number;
  scans: HealthSummary[];
  plan: HealthPlan;
  schedule_error: string;
}

export interface ArchivedRun extends HealthRun {
  alert_ids: string[];
  alert_status: Record<string, {
    status: "open" | "blocked" | "failed" | "resolved" | "removed";
    issue: HealthRow["issue"];
    detail: string;
    last_run_id: string | null;
    checked_at: string;
    latest: boolean;
  }>;
  unread: boolean;
}

export interface SourceLink {
  previous: string;
  path: string;
  token: string;
}

export interface SourcePreview {
  scanned: number;
  hashed: number;
  skipped: number;
  results: { book_id: string; title: string; previous: string; options: SourceLink[]; same_name: boolean }[];
}

export type OcrEngine = "vision" | "tesseract";
export type OcrEngines = Partial<Record<OcrEngine, string[]>>;
export interface OcrWord { text: string; bbox: number[]; confidence: number }
export interface OcrSource {
  revision: string;
  engine: OcrEngine;
  language: string;
  quality: "machine" | "reviewed" | "low";
  confidence: number;
}
export interface OcrRefinement {
  refiner: string;
  mode: "line" | "block" | "region";
  base_revision: string;
  line_indices: number[];
  region_bbox?: number[] | null;
}

export interface PageOcr extends OcrSource {
  page_num: number;
  corrected: boolean;
  parent_revision?: string | null;
  refinement?: OcrRefinement | null;
  created_at: string;
  lines: (OcrWord & { words?: OcrWord[] })[];
}

export interface OcrRefinerInfo {
  id: string;
  label: string;
  kind: "http" | "subprocess" | "mock";
  available: boolean;
  detail: string;
}

export interface OcrRefineDiff {
  line_index: number;
  bbox: number[];
  crop_bbox: number[];
  old_text: string;
  new_text: string;
  changed: boolean;
  crop_png_b64: string;
}

export interface OcrRefineLineResult {
  refiner: string;
  candidate_key?: string | null;
  record?: PageOcr | null;
  actual_mode: "line" | "block";
  fallback_used: boolean;
  skew_overlap: boolean;
  alignment_mismatch: boolean;
  warning: string;
  diffs: OcrRefineDiff[];
  raw_block_lines: string[];
  block_crop_png_b64?: string | null;
}

export interface OcrRefineRegionResult {
  refiner: string;
  region_bbox: number[];
  crop_png_b64: string;
  lines: string[];
  raw_text: string;
}

export interface OcrVersion { key: string; record: PageOcr }
export type OcrAction = "start" | "pause" | "resume" | "retry";
export interface OcrJob {
  id: string;
  book: string;
  edition_id?: string;
  state: "running" | "paused" | "finished";
  cursor: number;
  total: number;
  native: number;
  skipped: number;
  next_page: number | null;
  in_flight: boolean;
  failed: Record<string,string>;
  low: number[];
  engine: OcrEngine;
  language: string;
  error: string;
  start_page?: number | null;
  end_page?: number | null;
  auto_align?: boolean;
  align_status?: "idle" | "running" | "done" | "error";
  align_error?: string;
  align_summary?: Record<string, unknown> | null;
}

export interface TermAuditHit {
  original_term: string;
  matched_foreign: string;
  expected_zh: string[];
  matched_zh: string | null;
  status: "aligned" | "mismatch";
  source: "book_glossary" | "term_bank" | "personal";
  source_label: string;
  notes: string;
}

export interface TermAuditResult {
  total_checked: number;
  aligned_count: number;
  mismatch_count: number;
  direction: string;
  mode?: "bilingual" | "zh_zh";
  hits: TermAuditHit[];
}

export interface BookTermAuditItem {
  link_id: string;
  pivot_segment_ids: string[];
  edition_segment_ids: string[];
  pivot_pages: number[];
  edition_pages: number[];
  zh_excerpt: string;
  foreign_excerpt: string;
  audit: TermAuditResult;
}

export interface BookTermAuditReport {
  book_id: string;
  edition_id: string;
  mode?: "bilingual" | "zh_zh";
  checked_links: number;
  links_with_hits: number;
  links_with_mismatches: number;
  total_term_hits: number;
  aligned_count: number;
  mismatch_count: number;
  items: BookTermAuditItem[];
}

export interface TranslationCheckIssue {
  category: "辨义" | "漏译增译" | "术语" | "史实" | "句法逻辑";
  original_locus: string;
  current_excerpt: string;
  suggested_excerpt: string;
  reason: string;
}

export interface TranslationCheckResult {
  check_key: string;
  source_edition_id: string;
  source_segment_id: string;
  target_edition_id: string;
  target_segment_ids: string[];
  content_hash: string;
  provider: string;
  model: string;
  effort?: string;
  updated_at: string;
  cached: boolean;
  ocr_warning: boolean;
  direction: string;
  zh_text: string;
  foreign_text: string;
  verdict: "ok" | "minor" | "major";
  summary: string;
  suggested_translation: string;
  issues: TranslationCheckIssue[];
  term_audit: TermAuditResult;
  decision?: "accepted" | "kept" | "custom" | null;
  reviewer_note?: string;
}

export interface UpdateCheckResult {
  status: "ok" | "disabled" | "error";
  current_version: string;
  has_update: boolean;
  latest_version?: string | null;
  release_name?: string | null;
  is_prerelease: boolean;
  published_at?: string | null;
  summary?: string | null;
  release_url: string;
  download_url?: string | null;
  download_label?: string | null;
  checked_at?: number | null;
  cached: boolean;
  message?: string | null;
}

export interface TermSpanHighlight {
  start: number;
  end: number;
  matched_text: string;
  canonical_term: string;
  source_label: string;
  gloss: string;
}

export interface TermCandidateSummary {
  canonical_term: string;
  zh: string;
  source_label: string;
  gloss: string;
  matched_in_segment: boolean;
}

export interface TermBookExample {
  edition_id: string;
  edition_label: string;
  page_num: number;
  page_label: string;
  segment_id: string;
  matched_text: string;
  canonical_term: string;
  snippet: string;
  match_start: number;
  match_end: number;
  paired_snippet: string;
  paired_page_num?: number | null;
}

export interface TermContextLookupRequest {
  query: string;
  source_edition_id?: string;
  source_segment_id?: string | null;
  source_page_num?: number | null;
  target_edition_id?: string | null;
  extra_terms?: { original: string; preferred: string }[];
  max_examples?: number;
}

export interface TermContextLookupResult {
  query: string;
  query_is_cjk: boolean;
  source_edition_id: string;
  source_segment_id?: string | null;
  source_page_num?: number | null;
  target_edition_id?: string | null;
  target_edition_label: string;
  target_pages: number[];
  target_page_labels: string[];
  aligned_text: string;
  matched_sentence: string;
  sentence_spans: TermSpanHighlight[];
  aligned_spans: TermSpanHighlight[];
  matched_terms: string[];
  candidates: TermCandidateSummary[];
  examples_edition_id: string;
  examples_edition_label: string;
  examples_total: number;
  examples: TermBookExample[];
  notice: string;
}
