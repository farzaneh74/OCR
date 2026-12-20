import axios from 'axios'
import type {
  ActivityPage, BrowseResult, DashboardData, DocumentDetail, DocumentFacets, ExcelPreview,
  ExcelSheet, IngestBatch, IssuesPageData, ModelDetail, ModelStatus, MonitoringOverview, MyActivity,
  PaginatedDocuments, PaginatedFinalReview, PipelineWorker, QueueList, RecentFile, RejectedItem, Report,
  ReportsSummary, ReportTarget, RevisionDetail, Run, RunDetail, RunsSummary, ServerDetail,
  ServicesSummary, SystemStats, TokenResponse, TreeResponse, TreeRoot, TreeSearchResult, User,
} from '../types'

export const api = axios.create({
  baseURL: '/api/v1',
  // The archive is internal and the sheets are 300 dpi A0 scans, so neither the
  // request body nor the wait for it is capped here.
  timeout: 0,
  maxContentLength: Infinity,
  maxBodyLength: Infinity,
})

api.interceptors.request.use(config => {
  const token = localStorage.getItem('token')
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
})

/** What the API answers, with 403, every route but the change itself while
    the account owes a password change (app/api/deps.py). */
export const PASSWORD_CHANGE_REQUIRED = 'Password change required'

api.interceptors.response.use(
  response => response,
  error => {
    if (error.response?.status === 401 && !location.pathname.startsWith('/login')) {
      localStorage.removeItem('token')
      location.href = '/login'
    } else if (error.response?.status === 403
               && error.response?.data?.detail === PASSWORD_CHANGE_REQUIRED
               && !location.pathname.startsWith('/change-password')) {
      location.href = '/change-password'
    }
    return Promise.reject(error)
  },
)

/** Fetch a file with the session's token and hand it to the browser to save.
    A plain link carries no bearer token, so it would answer 401. */
export async function download(path: string, params?: Record<string, unknown>, fallbackName = 'download') {
  const response = await api.get(path.replace(/^\/api\/v1/, ''), {
    params, responseType: 'blob', paramsSerializer: { indexes: null },
  })
  const disposition = String(response.headers?.['content-disposition'] ?? '')
  const name = /filename\*=UTF-8''([^;]+)/.exec(disposition)?.[1]
    ?? /filename="([^"]+)"/.exec(disposition)?.[1] ?? fallbackName
  const url = URL.createObjectURL(response.data as Blob)
  const a = document.createElement('a')
  a.href = url
  a.download = decodeURIComponent(name)
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export const authApi = {
  login: (username: string, password: string) =>
    api.post<TokenResponse>('/auth/login', { username, password }),
  me: () => api.get<User>('/users/me'),
  changePassword: (current_password: string, new_password: string) =>
    api.post('/auth/change-password', { current_password, new_password }),
}

export const usersApi = {
  list: () => api.get<User[]>('/users', { params: { limit: 200 } }),
  create: (payload: Omit<Partial<User>, 'role'> & { password: string; role?: string }) =>
    api.post<User>('/users', payload),
  update: (id: number, payload: Omit<Partial<User>, 'role'> & { role?: string }) =>
    api.patch<User>(`/users/${id}`, payload),
  delete: (id: number) => api.delete(`/users/${id}`),
  resetPassword: (id: number) =>
    api.post<{ temporary_password: string }>(`/users/${id}/reset-password`),
  updateMe: (payload: { full_name?: string | null; email?: string | null }) =>
    api.patch<User>('/users/me', payload),
  activity: () => api.get<MyActivity>('/users/me/activity'),
  setAvatar: (file: File) => {
    const form = new FormData()
    form.append('file', file)
    return api.post<User>('/users/me/avatar', form)
  },
  removeAvatar: () => api.delete<User>('/users/me/avatar'),
}

export const treeApi = {
  root: () => api.get<TreeRoot>('/tree'),
  browse: (path: string[]) =>
    api.get<TreeResponse>('/tree/browse', {
      params: { path },
      paramsSerializer: { indexes: null },
    }),
  search: (q: string) =>
    api.get<TreeSearchResult>('/tree/search', { params: { q } }),
}

export interface DocumentQuery {
  page?: number
  page_size?: number
  path?: string[]
  q?: string
  sort?: string
  order?: string
  /** Tri-state: omit for everything, true for only the sheets with open
   *  warnings, false for only the ones with none. */
  has_warnings?: boolean
  /** The dashboard's attention category of the latest revision. */
  attention?: 'needs_review' | 'has_warning' | 'set_aside' | 'processing_error'
  size?: string[]
  contractor?: string[]
  /** Latest-revision codes, any of (the revision column's per-value filter). */
  revision?: string[]
  /** Usernames of who uploaded the latest revision, any of (the Uploaded by
   *  column's per-value filter). */
  sheet?: string[]
  uploader?: string[]
  /** Latest-revision file formats ("pdf", "image"), any of (the Format
   *  column's per-value filter). */
  format?: string[]
  edited?: boolean
  multi_revision?: boolean
  untitled?: boolean
}

export const documentsApi = {
  list: (params: DocumentQuery) =>
    api.get<PaginatedDocuments>('/documents', {
      params,
      paramsSerializer: { indexes: null },
    }),
  facets: (params: { path?: string[]; q?: string }) =>
    api.get<DocumentFacets>('/documents/facets', { params, paramsSerializer: { indexes: null } }),
  /* `revision` is sent whenever it is given, including "". A first issue has
     the empty revision code, and the truthiness check that used to be here
     dropped it — so choosing that revision silently loaded the latest one. */
  get: (uuid: string, revision?: string) =>
    api.get<DocumentDetail>(`/documents/${uuid}`, {
      params: revision !== undefined ? { revision } : {},
    }),
  updateRevision: (revisionUuid: string, payload: unknown) =>
    api.patch<RevisionDetail>(`/documents/revisions/${revisionUuid}`, payload),
  resetRevision: (revisionUuid: string) =>
    api.post<RevisionDetail>(`/documents/revisions/${revisionUuid}/reset`),
  /** Close one open warning: "confirmed" (the value stands) or "corrected". */
  reviewWarning: (revisionUuid: string, warningId: string,
                  body: { action: 'confirmed' | 'corrected' | 'rejected'; note?: string }) =>
    api.post<RevisionDetail>(
      `/documents/revisions/${revisionUuid}/warnings/${warningId}/review`, body),
  reopenWarning: (revisionUuid: string, warningId: string, note?: string) =>
    api.post<RevisionDetail>(
      `/documents/revisions/${revisionUuid}/warnings/${warningId}/reopen`, note ? { note } : {}),
  /** A sheet somebody corrected is only reprocessed with `discardCorrections`:
   *  the run replaces the corrections, and the API refuses (409) otherwise. */
  retryRevision: (revisionUuid: string, discardCorrections = false) =>
    api.post(`/documents/revisions/${revisionUuid}/retry`,
      discardCorrections ? { discard_corrections: true } : undefined),
  runs: (revisionUuid: string) =>
    api.get<Run[]>(`/documents/revisions/${revisionUuid}/runs`),
  /** «اسناد بازنگری نهایی» — drawings whose latest revision is filed and not in
   *  review or set aside, each with its whole revision history. */
  finalReview: (page = 1, page_size = 50, q?: string) =>
    api.get<PaginatedFinalReview>('/documents/final-review', {
      params: { page, page_size, q: q || undefined },
    }),
  remove: (uuid: string) => api.delete(`/documents/${uuid}`),
  removeRevision: (revisionUuid: string) =>
    api.delete<{
      deleted: string; document_deleted: boolean; was_latest?: boolean
      new_latest_revision?: string; revision_count?: number
    }>(`/documents/revisions/${revisionUuid}`),
}

/** Which column holds a priority, and which of 1-3 to read. No column: every row. */
export interface ExcelPriority { column: string; levels: number[] }

function appendPriority(form: FormData, priority?: ExcelPriority) {
  if (!priority?.column) return
  form.append('priority_column', priority.column)
  if (priority.levels.length) form.append('priorities', [...priority.levels].sort().join(','))
}

export const ingestApi = {
  upload: (files: File[], note?: string, onProgress?: (percent: number) => void) => {
    const form = new FormData()
    files.forEach(file => form.append('files', file))
    if (note) form.append('note', note)
    return api.post('/ingest/upload', form, {
      onUploadProgress: event => {
        if (onProgress && event.total) onProgress(Math.round((event.loaded / event.total) * 100))
      },
    })
  },
  modelStatus: () =>
    api.get<ModelStatus>('/ingest/model-status'),
  folder: (relative_path: string, note?: string) =>
    api.post<IngestBatch>('/ingest/folder', { relative_path, note }),
  selection: (body: { folders: string[]; files: string[]; note?: string }) =>
    api.post<IngestBatch>('/ingest/selection', body),
  browse: (relative_path = '', page = 1, page_size = 50) =>
    api.get<BrowseResult>('/ingest/browse', { params: { relative_path, page, page_size } }),
  batches: () => api.get<IngestBatch[]>('/ingest/batches'),
  /** The newest files, whatever became of each — set-aside ones included. */
  recent: (limit = 20) => api.get<{ items: RecentFile[] }>('/ingest/recent', { params: { limit } }),
  excelInspect: (file: File) => {
    const form = new FormData()
    form.append('file', file)
    return api.post<{ filename: string; size: number; sheets: ExcelSheet[] }>('/ingest/excel/inspect', form)
  },
  /** `folderColumn`: the column naming each bare file name's folder, if any. */
  excelPreview: (file: File, sheet: string, column: string, header: boolean, priority?: ExcelPriority,
    folderColumn?: string) => {
    const form = new FormData()
    form.append('file', file)
    form.append('sheet', sheet)
    form.append('column', column)
    form.append('header', String(header))
    appendPriority(form, priority)
    if (folderColumn) form.append('folder_column', folderColumn)
    return api.post<ExcelPreview>('/ingest/excel/preview', form)
  },
  excelStart: (file: File, sheet: string, column: string, header: boolean, note?: string,
    priority?: ExcelPriority, folderColumn?: string) => {
    const form = new FormData()
    form.append('file', file)
    form.append('sheet', sheet)
    form.append('column', column)
    form.append('header', String(header))
    appendPriority(form, priority)
    if (folderColumn) form.append('folder_column', folderColumn)
    if (note) form.append('note', note)
    return api.post<IngestBatch>('/ingest/excel', form)
  },
}

export const systemApi = {
  stats: () => api.get<SystemStats>('/system/stats'),
  dashboard: (days = 14) => api.get<DashboardData>('/system/dashboard', { params: { days } }),
  rejected: (page = 1, page_size = 50,
             opts: { reason?: string; category?: 'set_aside' | 'processing_error' | 'title_block' | 'unreadable'; q?: string } = {}) =>
    api.get<{
      total: number; page: number; page_size: number; by_reason: Record<string, number>
      categories?: { set_aside: number; processing_error: number }
      revisions_total?: number; items: RejectedItem[]
    }>('/system/rejected', {
      params: { page, page_size, reason: opts.reason, category: opts.category, q: opts.q || undefined },
    }),
  // The status page (superadmin only).
  services: (history = true) => api.get<ServicesSummary>('/system/services', { params: history ? undefined : { history: false } }),
  checkServices: () => api.post<ServicesSummary>('/system/services/check'),
  queue: () => api.get<QueueList>('/system/queue'),
  activity: (params: { page?: number; page_size?: number; kind?: string; q?: string }) =>
    api.get<ActivityPage>('/system/activity', { params }),
  issues: (params: { page?: number; page_size?: number; code?: string; q?: string }) =>
    api.get<IssuesPageData>('/system/issues', { params }),
}

export const reportsApi = {
  create: (body: {
    category: string; description: string; document_uuid?: string | null
    revision_uuid?: string | null; files?: File[]
  }) => {
    const form = new FormData()
    form.append('category', body.category)
    form.append('description', body.description)
    if (body.document_uuid) form.append('document_uuid', body.document_uuid)
    if (body.revision_uuid) form.append('revision_uuid', body.revision_uuid)
    ;(body.files ?? []).forEach(f => form.append('files', f))
    return api.post<Report>('/reports', form)
  },
  mine: (status: 'all' | 'open' | 'closed' = 'all', document_uuid?: string) =>
    api.get<{ counts: { all: number; open: number; closed: number }; items: Report[] }>(
      '/reports/mine', { params: { status, document_uuid } }),
  targets: (q: string, kind: 'all' | 'processed' | 'rejected' = 'all') =>
    api.get<ReportTarget[]>('/reports/targets', { params: { q, kind } }),
  list: (params: { status?: string; reporter_id?: number; document?: string; q?: string; page?: number }) =>
    api.get<{ total: number; page: number; page_size: number; items: Report[] }>('/reports', { params }),
  summary: () => api.get<ReportsSummary>('/reports/summary'),
  get: (id: number) => api.get<Report>(`/reports/${id}`),
  update: (id: number, body: { status?: string; reply?: string | null }) =>
    api.patch<Report>(`/reports/${id}`, body),
  export: (ids: number[] = []) => download('/reports/export', ids.length ? { ids } : undefined, 'reports.xlsx'),
}

export interface RunQuery {
  range?: string; q?: string; worker?: string; outcome?: string; duration?: string
  vlm_fallback?: boolean; sort?: string; page?: number; page_size?: number
}

export const runsApi = {
  list: (params: RunQuery) =>
    api.get<{ total: number; page: number; page_size: number; workers: string[]; items: Run[] }>(
      '/runs', { params }),
  summary: (range = '24h') => api.get<RunsSummary>('/runs/summary', { params: { range } }),
  get: (id: number) => api.get<RunDetail>(`/runs/${id}`),
  worker: (range = '24h') => api.get<PipelineWorker>('/runs/workers/pipeline', { params: { range } }),
  exportCsv: (params: RunQuery) => download('/runs/export.csv', { ...params }, 'runs.csv'),
}

export const monitoringApi = {
  overview: (range = '1h') => api.get<MonitoringOverview>('/monitoring/overview', { params: { range } }),
  server: (name: string, range = '1h') =>
    api.get<ServerDetail>(`/monitoring/servers/${encodeURIComponent(name)}`, { params: { range } }),
  model: (key: string, range = '1h') =>
    api.get<ModelDetail>(`/monitoring/models/${encodeURIComponent(key)}`, { params: { range } }),
}
