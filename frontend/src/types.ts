export type RevisionStatus = 'pending' | 'processing' | 'ready' | 'dirty' | 'failed'

/** Live up/down of the OCR and LLM servers, for the ingest page's pre-upload
 *  check (guide §2.5). */
export interface ModelStatus {
  ready: boolean
  ocr: { up: boolean; error: string | null }
  llm: { up: boolean; error: string | null }
  message: string | null
}

export interface TitleBlock {
  drawing_number: string
  drawing_number_core: string
  sheet_number: string
  revision: string
  size: string
  scale: string
  description: string
  contractor: string
  /** What the sheet was issued for — "AS BUILT", "FOR CONSTRUCTION", … Free
   *  text: the wording varies by contractor and era. */
  issue: string
  item_number: string[]
  drawing_number_status?: string | null
  drawing_number_raw?: string | null
  [key: string]: unknown
}

export interface RevisionRow {
  revision: string
  date: string
  description: string
  by: string
  [key: string]: unknown
}

export interface ReferenceRow {
  drawing_number: string
  drawing_number_raw: string
  description: string
  drawing_number_status?: string | null
  /** Worked out on every read, never stored: whether the referenced drawing is
   *  in the archive, and where. */
  in_archive?: boolean
  document_uuid?: string | null
  [key: string]: unknown
}

/** BOM columns mirror the source table, so rows stay free-form. */
export type BomRow = Record<string, unknown>

export interface TextStructured {
  bill_of_material: BomRow[]
  /** The BOM's column order as printed. The rows are stored as JSONB, which
   *  reorders an object's keys, so the order travels beside them. Empty for
   *  sheets processed before it was recorded. */
  bill_of_material_columns?: string[]
  revision_list: RevisionRow[]
  reference_dwg: ReferenceRow[]
  other_texts: string[]
}

/** How a sheet was uploaded: "pdf" (read from its rendered first page) or
 *  "image" (a scan). */
export type SourceFormat = 'pdf' | 'image'

export interface RevisionSummary {
  uuid: string
  revision_code: string
  is_latest: boolean
  status: RevisionStatus
  is_edited: boolean
  source_filename: string | null
  /** "pdf" or "image". A PDF is read from its rendered first page. */
  source_format?: SourceFormat
  created_at: string
}

/** "warning": for the operator, open until somebody reviews it.
 *  "info": the pipeline describing its own run — sent to superadmins only. */
export type WarningSeverity = 'warning' | 'info'
export type WarningStatus = 'open' | 'confirmed' | 'corrected' | 'rejected'

export interface RevisionWarning {
  id: string
  code: string
  severity: WarningSeverity
  /** English detail, for the log and for superadmins. The panel renders its
   *  own Persian text from `code` and `params`. */
  message: string
  params: Record<string, unknown>
  status: WarningStatus
  /** The warning reports a change that "Reject" can take back. */
  rejectable?: boolean
  resolved_by_id?: number | null
  resolved_by?: string | null
  resolved_at?: string | null
  note?: string | null
}

export type WarningReviewAction = 'confirmed' | 'corrected' | 'rejected' | 'reopened'

export interface WarningReview {
  id: number
  warning_id: string
  warning_code: string
  warning_message: string | null
  action: WarningReviewAction
  user_id: number | null
  username: string | null
  user_full_name: string | null
  note: string | null
  created_at: string
  /** False once the sheet was reprocessed and no longer carries that warning. */
  current: boolean
}

/** edit: saved from the page. reset: the pipeline's output restored.
 *  reject / unreject: a warning's change taken back, or put back.
 *  reprocess: the pipeline run again over the corrections. delete: the
 *  revision itself removed (the entry outlives it). */
export type RevisionEditAction =
  'edit' | 'reset' | 'reject' | 'unreject' | 'reprocess' | 'delete'

export interface RevisionEditChange {
  field: string
  before: unknown
  after: unknown
}

export interface RevisionEdit {
  id: number
  action: RevisionEditAction
  changes: RevisionEditChange[]
  warning_id: string | null
  warning_code: string | null
  user_id: number | null
  username: string | null
  user_full_name: string | null
  note: string | null
  created_at: string
}

export interface RevisionDetail extends RevisionSummary {
  document_uuid: string | null
  document_number: string | null
  title_block: TitleBlock | null
  text_structured: TextStructured | null
  warnings: RevisionWarning[]
  open_warning_count: number
  warning_log: WarningReview[]
  edit_log?: RevisionEdit[]
  dirty_reason: string | null
  dirty_detail: string | null
  error_message: string | null
  image_width: number | null
  image_height: number | null
  rotated_degrees_cw: number | null
  duration_seconds: number | null
  processing_attempts?: number
  processed_at?: string | null
  image_url: string | null
  updated_at: string
  /** Drawing number read from the file name (display only). */
  display_number?: string | null
  /** Who uploaded this revision (its ingest batch's creator). */
  uploaded_by?: string | null
  /** Who last corrected this revision by hand. */
  edited_by?: string | null
}

export interface DocumentListItem {
  uuid: string
  full_number: string
  sheet_number: string
  description: string | null
  size: string | null
  scale: string | null
  latest_revision_code: string
  revision_count: number
  reference_count: number
  updated_at: string
  /** OPEN warnings on the latest revision — never info, never reviewed ones.
   *  A count, not the notes: the list is where you decide which sheet to open,
   *  not where you read why. */
  warning_count: number
  contractor?: string | null
  is_edited?: boolean
  /** The latest revision's status. */
  status?: RevisionStatus | null
  /** Item numbers read from the sheet — shown in compact lists. */
  item_numbers?: string[]
  /** The drawing number read from the file name (FSS/NSC/WCS stripped,
   *  formatted). Display only — `full_number` stays the archive's key. */
  display_number?: string | null
  /** The drawing number the OCR read from the title block, without the sheet. */
  drawing_number_core?: string | null
  /** The name the latest revision was uploaded under — the list's title. */
  source_filename?: string | null
  /** Who uploaded the latest revision (the ingest batch's creator). */
  uploaded_by?: string | null
  /** Who last corrected the latest revision by hand. */
  edited_by?: string | null
  /** The latest revision's file kind: "pdf" or "image". */
  source_format?: SourceFormat
}

export interface DocumentDetail extends DocumentListItem {
  drawing_number_core: string | null
  contractor: string | null
  item_numbers: string[]
  tree_path: { key: string; label: string; code: string | null }[]
  revisions: RevisionSummary[]
  latest: RevisionDetail | null
  created_at: string
}

export interface PaginatedDocuments {
  total: number
  page: number
  page_size: number
  items: DocumentListItem[]
}

/** A drawing on the «اسناد بازنگری نهایی» card: its latest revision is filed and
 *  not in review or set aside. Carries every revision so the version history can
 *  be shown with the latest (the recorded final revision) highlighted. */
export interface FinalReviewDocument {
  uuid: string
  full_number: string
  display_number?: string | null
  /** The drawing number and sheet the OCR read from the title block. */
  drawing_number_core?: string | null
  sheet_number?: string
  /** The name the latest revision was uploaded under — the card's title. */
  source_filename?: string | null
  description: string | null
  latest_revision_code: string
  revision_count: number
  updated_at: string
  /** The latest (final) revision's file kind: "pdf" or "image". */
  source_format?: SourceFormat
  revisions: RevisionSummary[]
}

/** One file on the ingest page's «آخرین فایل‌ها»: a revision, whatever became
 *  of it — filed, still queued, set aside or failed. */
export interface RecentFile {
  uuid: string
  /** The document it was filed under; null while queued, or when set aside. */
  document_uuid: string | null
  full_number: string | null
  /** The drawing number the OCR read, when it read one. */
  drawing_number: string | null
  sheet_number: string
  display_number: string | null
  source_filename: string | null
  source_format?: SourceFormat
  description: string | null
  revision_code: string
  status: RevisionStatus
  dirty_reason: string | null
  is_edited: boolean
  warning_count: number
  created_at: string
  updated_at: string
}

export interface PaginatedFinalReview {
  total: number
  page: number
  page_size: number
  items: FinalReviewDocument[]
}

export interface TreeNode {
  key: string
  code: string
  label: string
  document_count: number
  path: string[]
}

export interface TreeResponse {
  kind: 'folders' | 'documents'
  level: { key: string; label: string } | null
  breadcrumb: { key: string; label: string; code: string; path: string[] }[]
  children: TreeNode[]
}

export interface TreeRoot {
  total: number
}

export interface TreeSearchResult {
  query: string
  paths: { path: string[]; labels: string[]; document_count: number }[]
}

export interface IngestBatch {
  uuid: string
  source: string
  root_path: string | null
  note: string | null
  discovered: number
  queued: number
  skipped_duplicate: number
  created_at: string
  finished_scan_at: string | null
}

export interface SystemStats {
  /** `needs_review`: documents whose latest revision has an open warning. */
  documents: { total: number; needs_review: number }
  revisions: {
    total: number; pending: number; processing: number
    ready: number; dirty: number; failed: number; edited: number
  }
  queue: { workers_online: number; active_tasks: number; reserved_tasks: number; error?: string }
  graph: Record<string, unknown>
}

export interface RejectedItem {
  uuid: string
  source_filename: string | null
  source_path: string | null
  source?: { kind: string; label: string }
  /** Drawing number read from the file name (display only). */
  display_number?: string | null
  /** Who uploaded this sheet (its ingest batch's creator). */
  uploaded_by?: string | null
  attempts?: number
  last_try_at?: string
  status: RevisionStatus
  /** "pdf" or "image". A PDF is read from its rendered first page. */
  source_format?: SourceFormat
  dirty_reason: string | null
  dirty_detail: string | null
  error_message: string | null
  created_at: string
  image_url: string | null
}

export type UserRole = 'superadmin' | 'admin' | 'viewer'

export interface User {
  id: number
  username: string
  full_name: string | null
  email: string | null
  role: UserRole
  is_active: boolean
  created_at: string
  updated_at: string
  last_login_at?: string | null
  password_changed_at?: string | null
  must_change_password?: boolean
  avatar_url?: string | null
}

export interface TokenResponse {
  access_token: string
  refresh_token: string
  token_type: string
  expires_in: number
}

/* ─── Service status (superadmin) ───────────────────────────────────────── */
export interface UptimeBucket {
  start: string
  checks: number
  up: number
}

export type ServiceState = 'up' | 'down' | 'unknown'

export interface ServiceStatus {
  key: string
  label: string
  group: 'models' | 'app' | 'data'
  status: ServiceState
  latency_ms: number | null
  last_checked_at: string | null
  last_error: string | null
  detail: string | null
  since: string | null
  uptime_24h: number | null
  uptime_30d: number | null
  hours: UptimeBucket[]
  days: UptimeBucket[]
}

export interface ServicesSummary {
  interval_seconds: number
  history_days: number
  checked_at: string | null
  availability?: number | null
  last_outage_at?: string | null
  services: ServiceStatus[]
}

/* ─── Workbench ─────────────────────────────────────────────────────────── */
export interface ActivityEntry {
  kind: 'edit' | 'review' | 'ingest'
  action: string
  fields: string[]
  warning_code: string | null
  document_number: string | null
  document_uuid: string | null
  label?: string
  count?: number
  user_id: number | null
  username: string | null
  user_full_name: string | null
  created_at: string
}

/** One sheet still in the processing queue (pending or being worked on). */
export interface QueueItem {
  uuid: string
  source_filename: string | null
  status: 'pending' | 'processing'
  source: { kind: string; label: string } | null
  display_number: string | null
  created_at: string
}

export interface QueueList {
  pending: number
  processing: number
  items: QueueItem[]
}

/** One sheet needing attention, with the pipeline's log of what happened. */
export interface IssueItem {
  uuid: string
  document_uuid: string | null
  document_number: string | null
  display_number: string | null
  source_filename: string | null
  category: 'needs_review' | 'has_warning' | 'processing_error'
  status: RevisionStatus
  warnings: RevisionWarning[]
  dirty_reason: string | null
  dirty_detail: string | null
  error_message: string | null
  created_at: string
  processed_at: string | null
  image_url: string | null
}

export interface IssuesPageData {
  total: number
  page: number
  page_size: number
  /** Every sheet carrying a log, whatever the current code filter. */
  all_count: number
  /** One entry per distinct log code (a warning code or a processing-error
   *  reason), most frequent first — the reportable categories. */
  codes: { code: string; count: number; category: IssueItem['category'] }[]
  items: IssueItem[]
}

/** A page of the system-wide activity history. */
export interface ActivityPage {
  total: number
  page: number
  page_size: number
  counts: { edit: number; review: number; ingest: number }
  items: ActivityEntry[]
}

export interface DashboardData {
  days: string[]
  /** Per day, oldest first: every sheet that came in (`uploaded`, by arrival),
   *  those filed (`processed`), of those the ones held for review
   *  (`needs_review`), and those set aside or failed (`rejected`). Older APIs
   *  sent no `uploaded`. */
  trend: { uploaded?: number[]; processed: number[]; needs_review: number[]; rejected: number[] }
  kpis: {
    documents_total: number; documents_week_ago: number
    processed_today: number; processed_yesterday: number
    needs_review: number; needs_review_today: number; needs_review_yesterday: number
    /** هشداردارها — a non-key field is in question. */
    has_warning: number
    /** کنار گذاشته شده — the sheet could not be filed and a person must look. */
    set_aside: number
    /** خطا در پردازش — the run itself failed; a retry usually clears it. */
    processing_error: number
    /** اسناد بازنگری نهایی — drawings whose latest revision is filed and not in
     *  نیازمند بررسی or کنار گذاشته شده. */
    final_review: number
    edited_week: number; rejected: number
  }
  sparks: { documents_total: number[]; processed: number[]; needs_review: number[]; edited: number[] }
  status: {
    ready: number; pending: number; processing: number; rejected: number
    set_aside: number; processing_error: number; total: number
  }
  queue: {
    queued: number; pending: number; processing: number
    workers: number; busy: number; capacity: number; eta_seconds: number | null
  }
  activity: ActivityEntry[]
}

export interface DocumentFacets {
  total: number; warned: number; edited: number; multi_revision: number; untitled: number
  needs_review: number; has_warning: number; set_aside: number; processing_error: number
  sizes: { value: string; count: number }[]
  contractors: { value: string; count: number }[]
  revisions: { value: string; count: number }[]
  sheets: { value: string; count: number }[]
  /** Who uploaded the latest revision: `value` is the username the `uploader`
   *  filter takes, `label` the name the Uploaded by column shows. */
  uploaders: { value: string; label: string; count: number }[]
  /** The latest revision's file kind: `value` is "pdf" or "image". */
  formats: { value: string; count: number }[]
}

/* ─── Ingest ────────────────────────────────────────────────────────────── */
export interface BrowseFile {
  name: string; relative_path: string; size: number | null
  modified_at: string | null; ingested: boolean
  /** Whether the pipeline can read this format. Files that are not processable
   *  (dwg, txt, xlsx, …) are still listed, but excluded from a processing run. */
  processable?: boolean
}

export interface BrowseResult {
  root: string; relative_path: string
  folders: {
    name: string; relative_path: string
    modified_at?: string | null
    /** Total bytes under the folder; null when it could not be measured in time. */
    size?: number | null
    /** True when `size` is only a lower bound (the folder was too large to finish). */
    size_partial?: boolean
  }[]
  file_count: number
  files?: BrowseFile[]
  page?: number; page_size?: number
  truncated?: boolean
}

export interface ExcelSheet {
  name: string; rows: number
  columns: { letter: string; header: string }[]
  path_column: string | null
  /** The column headed priority / اولویت, if there is one. */
  priority_column: string | null
  /** The column holding each file's folder, guessed when the path column holds
   *  bare file names (a catalogue export keeps the two apart). */
  folder_column?: string | null
}

export interface ExcelPreview {
  columns: { letter: string; header: string }[]
  rows: { row: number; cells: string[]; path: string; found: boolean; priority: number | null; skipped: boolean; unsupported: boolean }[]
  found: number; missing: number
  /** Rows left out because their priority was not asked for. */
  skipped: number
  /** Rows left out because their path names a format the pipeline cannot read. */
  unsupported: number
  /** Rows per priority in the chosen column; null without a priority column. */
  priority_counts: Record<'1' | '2' | '3' | 'none', number> | null
  missing_paths: { row: number; path: string }[]
}

/* ─── Reports ───────────────────────────────────────────────────────────── */
export type ReportStatus = 'new' | 'in_progress' | 'closed'

export interface Report {
  id: number
  code: string
  document_uuid: string | null
  revision_uuid: string | null
  document_number: string | null
  source_filename: string | null
  revision_code: string | null
  sheet_state: 'ready' | 'rejected' | 'processing' | null
  category: string
  description: string
  status: ReportStatus
  reporter: {
    id: number | null; username: string | null; full_name: string | null
    role: string | null; avatar_url: string | null
  }
  reply: string | null
  replied_by_name: string | null
  replied_at: string | null
  closed_at: string | null
  created_at: string
  updated_at: string
  attachments: { id: number; filename: string; size: number; content_type: string | null; url: string }[]
  reporter_report_count?: number
}

export interface ReportsSummary {
  new: number; in_progress: number; closed: number; closed_this_month: number; total: number
  reporters: { id: number; username: string | null; full_name: string | null; count: number }[]
  documents: { value: string; count: number }[]
}

export interface ReportTarget {
  kind: 'document' | 'revision'
  document_uuid: string | null
  revision_uuid: string | null
  number: string
  title: string | null
  sheet_state: 'ready' | 'rejected'
  reason: string | null
}

/* ─── Runs ──────────────────────────────────────────────────────────────── */
export type RunOutcome = 'running' | 'ok' | 'dirty' | 'failed' | 'retry'

export interface Run {
  id: number
  revision_uuid: string
  source_filename: string | null
  document_number: string | null
  kind: string
  attempt: number
  worker: string | null
  outcome: RunOutcome
  reason: string | null
  queued_at: string | null
  started_at: string
  finished_at: string | null
  duration_ms: number | null
  ocr_calls: number
  ocr_retries: number
  llm_calls: number
  vlm_fallbacks: number
  tokens_in: number
  tokens_out: number
}

export interface RunStage { key: string; label: string; started_ms: number; ms: number }
export interface RunCall {
  kind: string; stage: string | null; started_ms: number; ms: number; ok: boolean
  error: string | null; prompt_tokens: number | null; completion_tokens: number | null
}

export interface RunDetail extends Run {
  error: string | null
  megapixels: number | null
  text_regions: number | null
  stages: RunStage[]
  calls: RunCall[]
  events: { at_ms: number; kind: string; label: string | null; stage?: string | null; detail: string | null }[]
  time_share: { by_kind_ms: Record<string, number>; other_ms: number }
  queue_wait_ms: number | null
  document_uuid: string | null
  revision_status: string | null
  attempts: Run[]
  max_attempts: number
}

export interface RunsStats {
  total: number; ok: number; dirty: number; failed: number; retry: number; running: number
  success_rate: number | null; median_s: number | null; p95_s: number | null; p99_s: number | null
  vlm_fallbacks: number; vlm_fallback_share: number | null; tokens_in: number; tokens_out: number
  recovered?: number
}

export interface RunBucket { start: string; ok: number; dirty: number; failed: number; total: number }

export interface RunsSummary {
  range: string; start: string; end: string
  summary: RunsStats; previous: RunsStats; buckets: RunBucket[]
}

export interface PipelineWorker {
  range: string
  summary: RunsStats; previous: RunsStats
  capacity: { workers: number; busy: number; capacity: number }
  queued: number
  buckets: RunBucket[]
  histogram: { bin_seconds: number; counts: number[] }
  model_calls: {
    kind: string; count: number; failed: number; median_ms: number | null
    p95_ms: number | null; total_ms: number
  }[]
}

/* ─── Monitoring ────────────────────────────────────────────────────────── */
export interface Gpu {
  index: number | string; model?: string | null; driver?: string | null
  util?: number | null; mem_used?: number | null; mem_total?: number | null; temp?: number | null
  power?: number | null; sm_clock?: number | null; mem_clock?: number | null; mem_copy?: number | null
  pcie_tx?: number | null; pcie_rx?: number | null; xid?: number | null; ecc?: number | null
}

export interface ServerCard {
  name: string; address: string; role: string
  up: number | null
  health: 'ok' | 'warning' | 'critical' | 'unknown'
  uptime_s: number | null
  cpu: {
    percent: number | null; temp_c: number | null; cores: number | null
    load: (number | null)[]; series: (number | null)[]
  }
  memory: {
    used: number | null; total: number | null; percent: number | null
    swap_used: number | null; swap_total: number | null; series: (number | null)[]
  }
  disk: {
    percent: number | null; series: (number | null)[]
    mounts: { mount: string; size: number; free: number | null }[]
  }
  network: {
    mbps: number | null; rx_mbps: number | null; tx_mbps: number | null
    link_bps: number | null; errors: number | null; series: (number | null)[]
  }
  gpus: Gpu[]
}

export interface MonitoringAlert {
  level: 'warning' | 'critical'
  kind: 'gpu_temp' | 'disk' | 'server_down' | 'model_down'
  server?: string; gpu?: number | string; value?: number; threshold?: number
  model?: string; label?: string; since?: string | null
}

export interface ModelCard {
  key: string; label: string; job?: string; kind: string; host?: string | null; gpu?: string | null
  status: ServiceState
  latency_ms?: number | null
  app_calls?: { calls: number; failed: number; p95_ms: number | null; p50_ms: number | null } | null
  requests_per_min?: number | null; ttft_p95_ms?: number | null; tokens_per_s?: number | null
  kv_cache?: number | null; running?: number | null; waiting?: number | null
  latency?: { p50: (number | null)[]; p95: (number | null)[] }
}

export interface WorkerCard {
  key: string; label: string; status: ServiceState
  runs?: number; success_rate?: number | null; p95_s?: number | null
  detail?: string | null; series?: number[]
}

export interface MonitoringOverview {
  configured: boolean
  error: string | null
  range: string
  alerts: MonitoringAlert[]
  servers: ServerCard[]
  models: ModelCard[]
  workers: WorkerCard[]
}

export interface ServerDetail extends ServerCard {
  configured: boolean
  range: string
  servers: { name: string; address: string; role: string }[]
  alerts: MonitoringAlert[]
  system: {
    processes_running: number | null; processes_total: number | null; sockets: number | null
    tcp: number | null; fds: number | null; fds_max: number | null; containers: number
  }
  cpu_modes: Record<string, (number | null)[]>
  memory_series: { used: (number | null)[]; cache: (number | null)[]; swap: (number | null)[] }
  memory_cache: number | null
  disk_io: Record<'read_iops' | 'write_iops' | 'read_mbps' | 'write_mbps' | 'read_latency_ms'
    | 'write_latency_ms', (number | null)[]>
  network_series: { rx: (number | null)[]; tx: (number | null)[] }
  network_drops: {
    rx_errors: number | null; tx_errors: number | null
    rx_drops: number | null; tx_drops: number | null
  }
  interfaces: {
    device: string; up: number | null; speed_bps: number | null
    rx_mbps: number | null; tx_mbps: number | null
  }[]
  gpu_series: Record<string, Record<string, (number | null)[]>>
  containers: {
    name: string; cpu_percent: number | null; memory: number | null
    net_mbps: number | null; uptime_s: number | null
  }[]
}

export interface LatencyStats {
  p50: number | null; p95: number | null; avg: number | null
  series: { p50: (number | null)[]; p95: (number | null)[]; avg: (number | null)[] }
}

export interface ModelDetail extends ModelCard {
  configured: boolean
  range: string
  since?: string | null
  worker_timeouts: number
  models: { key: string; label: string; kind: string; status: ServiceState }[]
  totals?: { requests: number | null; generated_tokens: number | null; prompt_tokens: number | null }
  e2e?: LatencyStats
  ttft?: LatencyStats
  tokens_series?: { generation: (number | null)[]; prompt: (number | null)[] }
  requests_series?: { running: (number | null)[]; waiting: (number | null)[] }
  prefix_cache_hit?: number | null
  input_lengths?: { buckets: { le: string | null; values: (number | null)[] }[] }
  output_lengths?: { buckets: { le: string | null; values: (number | null)[] }[] }
}

/* ─── Profile ───────────────────────────────────────────────────────────── */
export interface MyActivity {
  edits: number
  reviews: number
  last_login_at: string | null
  password_changed_at: string | null
  created_at: string
  recent: ActivityEntry[]
}
