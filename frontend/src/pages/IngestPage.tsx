import { Fragment, useCallback, useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { useDropzone } from 'react-dropzone'
import {
  Check, ChevronLeft, CircleAlert, File as FileIcon, FileImage, FileSpreadsheet, FileText, Folder, TriangleAlert, Upload, X,
} from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { NativeSelect, NativeSelectOption } from '@/components/ui/native-select'
import { Skeleton } from '@/components/ui/skeleton'
import { Spinner } from '@/components/ui/spinner'
import { Segmented } from '@/components/controls'
import { DrawingNumber } from '@/components/drawing-number'
import { Page, PageHeader, Panel } from '@/components/page'
import { Pager } from '@/components/pager'
import { Pill } from '@/components/pill'
import { errorMessage } from '@/lib/errors'
import { fa, faBytes, faDate, plainNumber, shortAgo } from '@/lib/format'
import { fileState } from '@/lib/labels'
import { cn } from '@/lib/utils'
import { ingestApi, type ExcelPriority } from '../services/api'
import type { BrowseResult, ExcelPreview, ExcelSheet, ModelStatus, RecentFile } from '../types'

/* ═══════════════════════════════════════════════════════════════════════════
   ورود اسناد — three ways in, and the latest files under them.

     فایل‌های آرشیو   folders and sheets picked from the mounted archive;
                      a folder picked whole takes everything under it
     آپلود دستی       the handful of sheets someone has on their desk
     از فایل Excel    a catalogue that already lists where each scan lives

   Content already in the archive is skipped by the server, whichever way it
   arrives. Under the three ways in, the twenty most recently added files, each
   with its state, whatever became of it: a processed one opens in the archive,
   one the pipeline set aside (or failed on) opens in the set-aside worklist, and
   one still in the queue is listed as being processed.
   ═══════════════════════════════════════════════════════════════════════════ */

type Mode = 'archive' | 'upload' | 'excel'
const RECENT_COUNT = 20

/* The formats the pipeline can actually read — images and PDF, mirroring the
   server's INGEST_SUFFIXES. Every other type (dwg, txt, xlsx, …) is shown in
   all three modes so the archive looks like itself, but is left out of a
   processing run with a message rather than silently dropped. */
const PROCESSABLE_EXTENSIONS = ['.png', '.jpg', '.jpeg', '.tif', '.tiff', '.bmp', '.webp', '.pdf']
const isProcessable = (name: string) => {
  const lower = name.toLowerCase()
  return PROCESSABLE_EXTENSIONS.some(ext => lower.endsWith(ext))
}

export default function IngestPage() {
  const [mode, setMode] = useState<Mode>('archive')
  const [recent, setRecent] = useState<RecentFile[]>([])
  const [loading, setLoading] = useState(true)
  // Guide §2.5: whether the OCR and LLM servers are up. While they are down,
  // nothing uploaded can be processed, so the page says so before work is sent.
  const [models, setModels] = useState<ModelStatus | null>(null)

  const loadRecent = useCallback(() => {
    // Files, not documents: a set-aside sheet never becomes a document, and
    // would never show up in a list of them.
    ingestApi.recent(RECENT_COUNT)
      .then(r => setRecent(r.data.items))
      .catch(() => {})
      .finally(() => setLoading(false))
  }, [])

  const loadModels = useCallback(() => {
    ingestApi.modelStatus().then(r => setModels(r.data)).catch(() => setModels(null))
  }, [])

  useEffect(() => {
    loadRecent()
    // Processing runs on the server; the list is how its progress shows here.
    const timer = setInterval(loadRecent, 8000)
    return () => clearInterval(timer)
  }, [loadRecent])

  useEffect(() => {
    loadModels()
    const timer = setInterval(loadModels, 20000)
    return () => clearInterval(timer)
  }, [loadModels])

  return (
    <Page maxWidth="max-w-[1180px]" header={
      <PageHeader
        title="ورود اسناد"
        actions={
          <Segmented<Mode> value={mode} onChange={setMode} ariaLabel="روش ورود" options={[
            { value: 'archive', label: 'فایل‌های آرشیو' },
            { value: 'upload', label: 'آپلود دستی' },
            { value: 'excel', label: 'از فایل Excel' },
          ]} />
        }
      />
    }>
      {models && !models.ready && (
        <div role="alert" dir="rtl"
          className="mb-4 flex items-start gap-3 rounded-xl border border-danger/30 bg-danger-subtle px-4 py-3.5 text-[13px] text-danger-text shadow-xs">
          <TriangleAlert className="mt-0.5 size-5 shrink-0" />
          <div>
            <div className="font-bold">پردازش اسناد در حال حاضر در دسترس نیست</div>
            <div className="mt-0.5 text-[12.5px]">
              {models.message
                || 'سرویس‌های مدل (OCR یا زبانی) پاسخ نمی‌دهند. تا بازگشت سرویس‌ها، فایلی وارد صف پردازش نکنید.'}
              {' '}
              <span dir="ltr" className="code">
                OCR: {models.ocr.up ? 'up' : 'down'} · LLM: {models.llm.up ? 'up' : 'down'}
              </span>
            </div>
          </div>
        </div>
      )}

      {mode === 'archive' && <ArchiveIngest onDone={loadRecent} />}
      {mode === 'upload' && <UploadIngest onDone={loadRecent} />}
      {mode === 'excel' && <ExcelIngest onDone={loadRecent} />}

      <Panel title="آخرین فایل‌ها" hint="۲۰ فایل اخیر" className="mt-6">
        {loading ? (
          <div className="flex flex-col gap-2 px-5 pb-5">{[0, 1, 2].map(i => <Skeleton key={i} className="h-10" />)}</div>
        ) : recent.length === 0 ? (
          <div className="px-5 pb-6 text-[13px] text-muted-foreground">
            هنوز فایلی وارد نشده است. پس از شروع اولین ورود، فایل‌ها اینجا نمایش داده می‌شوند.
          </div>
        ) : (
          <ul className="stagger m-0 list-none divide-y divide-border border-t border-border p-0">
            {recent.map(f => {
              const state = fileState(f)
              const processing = f.status === 'pending' || f.status === 'processing'
              const setAside = f.status === 'dirty' || f.status === 'failed'
              // A processed sheet opens in the archive, on this very revision; a
              // set-aside one in the set-aside worklist. One still being read
              // is not a link yet.
              const to = setAside ? `/rejected/${f.uuid}`
                : f.status === 'ready' && f.document_uuid
                  ? `/documents/${f.document_uuid}?revision=${encodeURIComponent(f.revision_code)}`
                  : null
              const title = f.source_filename || plainNumber(f.display_number || f.full_number) || '—'
              const number = plainNumber(f.drawing_number)
              const body = (
                <>
                  <span className={cn('grid size-9 shrink-0 place-items-center rounded-lg',
                    processing ? 'bg-info-subtle text-info-text'
                      : setAside ? 'bg-danger-subtle text-danger-text' : 'bg-accent text-primary')}>
                    <FileImage className="size-4" />
                  </span>
                  <span className="min-w-0 flex-1" dir="ltr">
                    <span className="flex min-w-0 items-center gap-2">
                      <span title={title} className="block min-w-0 truncate text-start text-[13.5px] font-bold">{title}</span>
                      {f.warning_count > 0 && (
                        <span className="inline-flex shrink-0 items-center gap-1 rounded-md bg-warning-subtle px-1.5 py-px text-[11px] font-bold text-warning-text"
                          title={`${fa(f.warning_count)} هشدار باز`}>
                          <TriangleAlert className="size-3" />{fa(f.warning_count)}
                        </span>
                      )}
                    </span>
                    <span className="flex min-w-0 items-center gap-x-3 text-start text-[12px] text-muted-foreground">
                      {number && (
                        <span className="inline-flex shrink-0 items-center gap-1.5">
                          Drawing no. <DrawingNumber className="font-semibold text-secondary-foreground">{number}</DrawingNumber>
                          {f.sheet_number && <> · Sheet <DrawingNumber className="font-semibold text-secondary-foreground">{f.sheet_number}</DrawingNumber></>}
                        </span>
                      )}
                      <span className="min-w-0 truncate" dir="auto">
                        {f.description || (processing ? 'Waiting to be read' : number ? '' : 'No title')}
                      </span>
                    </span>
                  </span>
                  <span dir="rtl"><Pill dot tone={state.tone}>{state.label}</Pill></span>
                  <span className="w-16 shrink-0 text-end text-[12px] text-muted-foreground">{shortAgo(f.updated_at)}</span>
                </>
              )
              return (
                <li key={f.uuid}>
                  {to ? (
                    <Link to={to}
                      className="flex items-center gap-3.5 px-5 py-3 transition-colors hover:bg-muted/60">
                      {body}
                    </Link>
                  ) : (
                    <div className="flex items-center gap-3.5 px-5 py-3" aria-disabled>{body}</div>
                  )}
                </li>
              )
            })}
          </ul>
        )}
      </Panel>
    </Page>
  )
}

/* ── Files of the archive ─────────────────────────────────────────────────── */
const FILES_PER_PAGE = 50
/** Whether `path` is `folder` or inside it. The archive's root ('') holds everything. */
const under = (path: string, folder: string) =>
  folder === '' || path === folder || path.startsWith(`${folder}/`)

function ArchiveIngest({ onDone }: { onDone: () => void }) {
  const [path, setPath] = useState('')
  const [page, setPage] = useState(1)
  const [data, setData] = useState<BrowseResult | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [folders, setFolders] = useState<Map<string, number>>(new Map())
  const [files, setFiles] = useState<Set<string>>(new Set())
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    setLoading(true)
    ingestApi.browse(path, page, FILES_PER_PAGE)
      .then(r => { setData(r.data); setError('') })
      .catch(() => setError('مسیر در دسترس نیست — بررسی کنید که آرشیو در INGEST_ROOT مانت شده باشد'))
      .finally(() => setLoading(false))
  }, [path, page])

  const open = (next: string) => { setPath(next); setPage(1) }
  const segments = path ? path.split('/') : []
  const parent = path ? segments.slice(0, -1).join('/') : null

  // A folder picked whole covers everything under it - the files inside it
  // need not, and should not, also be listed.
  const coveredBy = (p: string) => [...folders.keys()].find(f => under(p, f))
  const wholeHere = !!coveredBy(path)

  const toggleFolder = (folder: string, count: number) => {
    const next = new Map(folders)
    if (next.has(folder)) {
      next.delete(folder)
    } else {
      // Picking a folder whole absorbs anything already picked inside it.
      for (const f of [...next.keys()]) if (under(f, folder)) next.delete(f)
      next.set(folder, count)
      setFiles(new Set([...files].filter(p => !under(p, folder))))
    }
    setFolders(next)
  }
  const toggleFile = (file: string) => setFiles(prev => {
    const next = new Set(prev)
    if (next.has(file)) next.delete(file)
    else next.add(file)
    return next
  })

  const selectedCount = files.size + [...folders.values()].reduce((s, n) => s + n, 0)
  const anything = files.size > 0 || folders.size > 0
  const clear = () => { setFolders(new Map()); setFiles(new Set()) }

  const folderState = (folder: string): 'whole' | 'partial' | null => {
    if (coveredBy(folder)) return 'whole'
    if ([...files].some(f => under(f, folder)) || [...folders.keys()].some(f => under(f, folder))) return 'partial'
    return null
  }

  const start = async () => {
    // Files picked one by one are split here: a format the pipeline cannot read
    // is dropped from the request and reported, never queued. Folders picked
    // whole are filtered the same way on the server as it walks them.
    const picked = [...files]
    const sendable = picked.filter(isProcessable)
    const excluded = picked.filter(p => !isProcessable(p))
    if (folders.size === 0 && sendable.length === 0) {
      toast.warning(`${fa(excluded.length)} فایل با قالب پردازش‌نشدنی انتخاب شده بود؛ چیزی برای پردازش نماند`)
      return
    }
    setBusy(true)
    try {
      await ingestApi.selection({ folders: [...folders.keys()], files: sendable })
      if (excluded.length > 0) {
        toast.warning(`${fa(excluded.length)} فایل با قالب پردازش‌نشدنی (مانند DWG، TXT، XLSX) کنار گذاشته شد`)
      }
      toast.success('پردازش آغاز شد — فایل‌ها در فهرست پایین قابل پیگیری‌اند')
      clear()
      onDone()
    } catch (e) {
      toast.error(errorMessage(e, 'شروع پردازش ناموفق بود'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div>
      <section className="overflow-hidden rounded-xl border border-border bg-card shadow-xs">
        <div className="flex flex-wrap items-center gap-3 border-b border-border px-5 py-3">
          <label className="flex items-center gap-2 text-[13px] font-medium">
            <Checkbox checked={wholeHere} disabled={!data || (!!path && !!coveredBy(path) && coveredBy(path) !== path)}
              onCheckedChange={() => toggleFolder(path, data?.file_count ?? 0)} />
            انتخاب همه <span className="text-muted-foreground">(با زیرپوشه‌ها)</span>
          </label>
          <nav aria-label="مسیر پوشه" dir="ltr" className="code ms-auto flex flex-wrap items-center gap-1 text-[13px]">
            {[data?.root?.split(/[\\/]/).filter(Boolean).pop() || 'archive', ...segments].map((seg, i, all) => (
              <Fragment key={i}>
                {i > 0 && <ChevronLeft className="size-3.5 rotate-180 text-muted-foreground" aria-hidden />}
                {i === all.length - 1
                  ? <span className="font-bold">{seg}</span>
                  : <button type="button" className="text-muted-foreground hover:text-primary"
                      onClick={() => open(segments.slice(0, i).join('/'))}>{seg}</button>}
              </Fragment>
            ))}
          </nav>
        </div>

        {error ? (
          <div className="flex items-center gap-2 px-5 py-8 text-[13px] text-danger-text">
            <CircleAlert className="size-4" /> {error}
          </div>
        ) : (
          <div className="list-scroll">
          <table className="w-full text-[13px]">
            <thead>
              <tr className="bg-muted/50 text-[12px] text-muted-foreground">
                <th className="px-5 py-2.5 text-start font-medium">نام</th>
                <th className="w-28 px-3 py-2.5" />
                <th className="w-32 px-3 py-2.5 text-start font-medium">حجم</th>
                <th className="w-32 px-5 py-2.5 text-start font-medium">تاریخ</th>
              </tr>
            </thead>
            <tbody>
              {loading ? [0, 1, 2, 3].map(i => (
                <tr key={i} className="border-t border-border"><td colSpan={4} className="px-5 py-3"><Skeleton className="h-4 w-[40%]" /></td></tr>
              )) : (
                <>
                  {parent !== null && (
                    <tr className="border-t border-border hover:bg-muted/50">
                      <td colSpan={4} className="p-0">
                        <button type="button" onClick={() => open(parent)} className="flex w-full items-center gap-3 px-5 py-2.5 text-start">
                          <span className="size-[18px]" />
                          <Folder className="size-4 text-muted-foreground" /> <span dir="ltr">..</span>
                        </button>
                      </td>
                    </tr>
                  )}
                  {data?.folders.map(f => {
                    const state = folderState(f.relative_path)
                    return (
                      <tr key={f.relative_path} className="border-t border-border hover:bg-muted/50">
                        <td className="px-5 py-2">
                          <div className="flex items-center gap-3">
                            <Checkbox aria-label={`انتخاب کل پوشه ${f.name}`}
                              checked={state === 'whole' ? true : state === 'partial' ? 'indeterminate' : false}
                              disabled={!!coveredBy(path)}
                              onCheckedChange={() => toggleFolder(f.relative_path, 0)} />
                            <button type="button" onClick={() => open(f.relative_path)}
                              className="flex min-w-0 items-center gap-2 text-start font-medium hover:text-primary">
                              <Folder className="size-4 shrink-0 text-primary" />
                              <span dir="ltr" className="truncate">{f.name}</span>
                            </button>
                          </div>
                        </td>
                        <td className="px-3 py-2">
                          {state === 'whole' && <Pill tone="primary">کل پوشه</Pill>}
                          {state === 'partial' && <Pill tone="neutral">بخشی</Pill>}
                        </td>
                        <td className="px-3 py-2 text-muted-foreground">
                          {f.size != null ? <>{f.size_partial && 'حداقل '}{faBytes(f.size)}</> : '—'}
                        </td>
                        <td className="px-5 py-2 text-muted-foreground">{f.modified_at ? faDate(f.modified_at) : '—'}</td>
                      </tr>
                    )
                  })}
                  {data?.files?.map(f => {
                    const checked = wholeHere || files.has(f.relative_path)
                    // The server decides this from its own INGEST_EXTENSIONS and
                    // sends it per file; fall back to the name when it is absent
                    // (older servers, test fixtures) so the panel still works.
                    const processable = f.processable ?? isProcessable(f.name)
                    return (
                      <tr key={f.relative_path} className={cn('border-t border-border',
                        checked && 'bg-accent/40', !processable && 'text-muted-foreground')}>
                        <td className="px-5 py-2">
                          <label className="flex cursor-pointer items-center gap-3">
                            <Checkbox checked={checked} disabled={wholeHere}
                              onCheckedChange={() => toggleFile(f.relative_path)} aria-label={f.name} />
                            {f.name.toLowerCase().endsWith('.pdf')
                              ? <FileText className="size-4 shrink-0 text-danger-text" />
                              : processable
                                ? <FileImage className="size-4 shrink-0 text-muted-foreground" />
                                : <FileIcon className="size-4 shrink-0 text-muted-foreground/70" />}
                            <span dir="ltr" className="truncate">{f.name}</span>
                          </label>
                        </td>
                        <td className="px-3 py-2">
                          {!processable
                            ? <Pill tone="neutral" className="border border-border bg-card">قابل پردازش نیست</Pill>
                            : f.ingested && <Pill tone="neutral" className="border border-border bg-card">وارد شده</Pill>}
                        </td>
                        <td className="px-3 py-2 text-muted-foreground">{f.size != null ? faBytes(f.size) : '—'}</td>
                        <td className="px-5 py-2 text-muted-foreground">{f.modified_at ? faDate(f.modified_at) : '—'}</td>
                      </tr>
                    )
                  })}
                  {data && data.folders.length === 0 && !data.files?.length && (
                    <tr className="border-t border-border">
                      <td colSpan={4} className="px-5 py-6 text-center text-muted-foreground">این پوشه خالی است</td>
                    </tr>
                  )}
                </>
              )}
            </tbody>
          </table>
          </div>
        )}

        {data && data.file_count > 0 && (
          <div className="border-t border-border px-5 py-3">
            <Pager total={data.file_count} page={page} perPage={FILES_PER_PAGE} onChange={setPage} alwaysShow />
          </div>
        )}

        <div className="flex flex-wrap items-center gap-3 border-t border-border bg-muted/40 px-5 py-3.5">
          <div className="flex items-center gap-2 text-[13px]">
            {anything ? (
              <>
                <span className="font-semibold">{folders.size ? 'دستکم ' : ''}{fa(selectedCount)} فایل انتخاب شده</span>
                <button type="button" aria-label="پاک کردن انتخاب" onClick={clear}
                  className="grid size-6 place-items-center rounded-md text-muted-foreground hover:text-foreground">
                  <X className="size-4" />
                </button>
              </>
            ) : <span className="text-muted-foreground">فایل یا پوشه‌ای انتخاب نشده</span>}
          </div>
          <Button size="lg" className="ms-auto" onClick={start} disabled={!anything || busy}>
            {busy && <Spinner />} شروع پردازش
          </Button>
        </div>
      </section>
    </div>
  )
}

/* ── Manual upload ────────────────────────────────────────────────────────── */
const fileKey = (f: File) => `${f.name}\u0000${f.size}`

function UploadIngest({ onDone }: { onDone: () => void }) {
  const [files, setFiles] = useState<File[]>([])
  const [progress, setProgress] = useState(0)
  const [busy, setBusy] = useState(false)

  const { getRootProps, getInputProps, isDragActive } = useDropzone({
    /* A file dropped or picked twice is listed and sent once. The server would
       discard the duplicate, but only after uploading an A0 scan a second time. */
    onDrop: accepted => setFiles(prev => {
      const seen = new Set(prev.map(fileKey))
      return [...prev, ...accepted.filter(f => {
        const k = fileKey(f)
        if (seen.has(k)) return false
        seen.add(k)
        return true
      })]
    }),
    // No maxSize, no maxFiles and no `accept` on purpose. A0 scans are large and
    // the archive arrives in bulk, and every file type is let in so the operator
    // can drop a folder as it is. A PDF is read by rasterising its first page
    // (app/services/pdf.py); a format the pipeline cannot read (dwg, txt, xlsx)
    // is shown below as excluded and left out of the send, never refused at the
    // door.
  })

  // What will actually be sent, and what was set aside because the pipeline
  // cannot read it. Both are derived from the dropped files, so the two lists
  // stay in step as files are added or removed.
  const sendable = useMemo(() => files.filter(f => isProcessable(f.name)), [files])
  const excluded = useMemo(() => files.filter(f => !isProcessable(f.name)), [files])

  const send = async () => {
    if (!sendable.length) return
    setBusy(true); setProgress(0)
    try {
      const { data } = await ingestApi.upload(sendable, undefined, setProgress)
      toast.success(`${fa(data.accepted)} سند در صف پردازش قرار گرفت` +
        (data.duplicates ? ` — ${fa(data.duplicates)} فایل تکراری نادیده گرفته شد` : ''))
      setFiles([])
      onDone()
    } catch (e) {
      // A 503 here is the §2.5 guard: the models are down, so the message says
      // processing is unavailable rather than a generic upload failure.
      toast.error(errorMessage(e, 'آپلود ناموفق بود'))
    } finally {
      setBusy(false); setProgress(0)
    }
  }

  const totalBytes = sendable.reduce((sum, f) => sum + f.size, 0)

  return (
    <section className="rounded-xl border border-border bg-card p-5 shadow-xs">
      <div {...getRootProps()} className={cn(
        'cursor-pointer rounded-xl border-2 border-dashed px-5 py-10 text-center transition-all',
        isDragActive ? 'scale-[1.005] border-primary bg-accent' : 'border-input bg-muted/30 hover:border-primary/50',
      )}>
        <input {...getInputProps()} />
        <span className="mx-auto mb-3 grid size-12 place-items-center rounded-xl bg-accent text-primary">
          <Upload className="size-5" />
        </span>
        <div className="text-[14.5px] font-bold">
          {isDragActive ? 'فایل‌ها را رها کنید' : 'فایل‌ها را اینجا رها کنید یا کلیک کنید'}
        </div>
        <div className="mt-1.5 text-[12.5px] text-muted-foreground">
          هر نوع فایلی را می‌توانید اضافه کنید
        </div>
        <div className="mt-1 text-[11.5px] text-muted-foreground">
          فقط تصویر و PDF پردازش می‌شود؛ بقیهٔ قالب‌ها (DWG، TXT، XLSX و …) کنار گذاشته می‌شوند · از هر PDF فقط صفحهٔ نخست خوانده می‌شود
        </div>
      </div>

      {excluded.length > 0 && (
        <div role="status" className="mt-4 flex items-start gap-2 rounded-lg bg-warning-subtle px-4 py-3 text-[13px] text-warning-text">
          <TriangleAlert className="mt-0.5 size-4 shrink-0" />
          <span>این فایل‌ها قابل پردازش نیستند و هنگام ارسال کنار گذاشته می‌شوند: <span dir="ltr">{excluded.map(f => f.name).join('، ')}</span></span>
        </div>
      )}

      {sendable.length > 0 && (
        <>
          <div className="mt-4 flex items-center justify-between text-[12.5px] text-muted-foreground">
            <span>{fa(sendable.length)} فایل انتخاب شده — {faBytes(totalBytes)}</span>
            <Button size="sm" variant="ghost" onClick={() => setFiles([])} disabled={busy}>پاک کردن</Button>
          </div>
          <ul className="m-0 mt-2 max-h-72 list-none overflow-y-auto rounded-lg border border-border p-0">
            {sendable.map((f) => (
              <li key={fileKey(f)} className="flex items-center gap-3 border-b border-border px-4 py-2.5 text-[13px] last:border-b-0">
                {f.name.toLowerCase().endsWith('.pdf')
                  ? <FileText className="size-4 shrink-0 text-danger-text" />
                  : <FileImage className="size-4 shrink-0 text-muted-foreground" />}
                <span dir="ltr" className="code min-w-0 flex-1 truncate text-start">{f.name}</span>
                <span className="shrink-0 text-[12px] text-muted-foreground">{faBytes(f.size)}</span>
                <button type="button" aria-label={`حذف ${f.name}`} disabled={busy}
                  onClick={() => setFiles(prev => prev.filter(x => fileKey(x) !== fileKey(f)))}
                  className="grid size-6 place-items-center rounded-md text-muted-foreground hover:text-foreground">
                  <X className="size-4" />
                </button>
              </li>
            ))}
          </ul>
          {busy && (
            <div className="mt-3">
              <div className="h-1.5 overflow-hidden rounded-full bg-secondary" dir="ltr">
                <div className="h-full rounded-full bg-primary transition-[width]" style={{ width: `${progress}%` }} />
              </div>
              <div className="mt-1.5 text-[12px] text-muted-foreground">در حال ارسال — {fa(progress)}٪</div>
            </div>
          )}
        </>
      )}

      <div className="mt-4 flex flex-wrap items-center gap-3">
        <Button size="lg" onClick={send} disabled={busy || !sendable.length}>
          {busy && <Spinner />} ارسال و شروع پردازش
        </Button>
        {sendable.length === 0 && excluded.length > 0 && (
          <Button size="lg" variant="ghost" onClick={() => setFiles([])} disabled={busy}>پاک کردن</Button>
        )}
        <span className="text-[12px] text-muted-foreground">فایل تکراری (همان محتوا) پیش از پردازش کنار گذاشته می‌شود.</span>
      </div>
    </section>
  )
}

/* ── From an Excel list ───────────────────────────────────────────────────── */
function ExcelIngest({ onDone }: { onDone: () => void }) {
  const [file, setFile] = useState<File | null>(null)
  const [sheets, setSheets] = useState<ExcelSheet[]>([])
  const [sheet, setSheet] = useState('')
  const [column, setColumn] = useState('')
  // '' = the path column is read as written. Otherwise each bare file name is
  // read inside the folder this column names on the same row.
  const [folderColumn, setFolderColumn] = useState('')
  const [header, setHeader] = useState(true)
  // '' = read every row. Otherwise only the rows whose priority is in `levels`.
  const [priorityColumn, setPriorityColumn] = useState('')
  const [levels, setLevels] = useState<number[]>([1])
  const [preview, setPreview] = useState<ExcelPreview | null>(null)
  const priority = useMemo<ExcelPriority>(
    () => ({ column: priorityColumn, levels }), [priorityColumn, levels])
  const [inspecting, setInspecting] = useState(false)
  const [previewing, setPreviewing] = useState(false)
  const [busy, setBusy] = useState(false)

  const choose = async (picked: File) => {
    setFile(picked); setPreview(null); setInspecting(true)
    try {
      const { data } = await ingestApi.excelInspect(picked)
      setSheets(data.sheets)
      const first = data.sheets.find(s => s.path_column) ?? data.sheets[0]
      setSheet(first?.name ?? '')
      setColumn(first?.path_column ?? first?.columns[0]?.letter ?? '')
      setPriorityColumn(first?.priority_column ?? '')
      setFolderColumn(first?.folder_column ?? '')
      setLevels([1])
    } catch (e) {
      toast.error(errorMessage(e, 'خواندن فایل Excel ناموفق بود'))
      setFile(null)
    } finally {
      setInspecting(false)
    }
  }

  const { getRootProps, getInputProps, isDragActive, open } = useDropzone({
    multiple: false,
    noClick: !!file,
    accept: { 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': ['.xlsx'] },
    onDrop: ([picked]) => { if (picked) choose(picked) },
    onDropRejected: () => toast.error('فقط فایل .xlsx پذیرفته می‌شود'),
  })

  useEffect(() => {
    if (!file || !sheet || !column) return
    let current = true
    setPreviewing(true)
    ingestApi.excelPreview(file, sheet, column, header, priority, folderColumn || undefined)
      .then(r => { if (current) setPreview(r.data) })
      .catch(e => { if (current) { setPreview(null); toast.error(errorMessage(e, 'بررسی مسیرها ناموفق بود')) } })
      .finally(() => { if (current) setPreviewing(false) })
    return () => { current = false }
  }, [file, sheet, column, header, folderColumn, priority.column, priority.levels.join(',')])

  const current = sheets.find(s => s.name === sheet)
  const step = !file ? 1 : 2
  const columnIndex = current?.columns.findIndex(c => c.letter === column) ?? -1
  const folderIndex = folderColumn ? (current?.columns.findIndex(c => c.letter === folderColumn) ?? -1) : -1
  const priorityIndex = priorityColumn ? (current?.columns.findIndex(c => c.letter === priorityColumn) ?? -1) : -1
  // The column selective mode starts on: the one headed priority, else the first
  // that is not the path column.
  const selectiveColumn = current?.priority_column
    ?? current?.columns.find(c => c.letter !== column)?.letter ?? ''
  // A priority column with nothing chosen would read nothing: say so and block it.
  const noLevels = !!priorityColumn && levels.length === 0

  const downloadMissing = () => {
    if (!preview) return
    const csv = ['row,path', ...preview.missing_paths.map(m => `${m.row},"${m.path.replace(/"/g, '""')}"`)].join('\n')
    const url = URL.createObjectURL(new Blob(['﻿' + csv], { type: 'text/csv' }))
    const a = document.createElement('a')
    a.href = url; a.download = 'not-found.csv'; a.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  const start = async () => {
    if (!file) return
    setBusy(true)
    try {
      await ingestApi.excelStart(file, sheet, column, header, undefined, priority, folderColumn || undefined)
      toast.success(`پردازش ${fa(preview?.found ?? 0)} فایل آغاز شد`)
      setFile(null); setSheets([]); setPreview(null)
      onDone()
    } catch (e) {
      toast.error(errorMessage(e, 'شروع پردازش ناموفق بود'))
    } finally {
      setBusy(false)
    }
  }

  const rows = useMemo(() => preview?.rows ?? [], [preview])

  return (
    <div className="flex flex-col gap-5">
      <ol className="m-0 grid list-none gap-3 p-0 md:grid-cols-3">
        {[
          { title: 'بارگذاری فایل', hint: file ? file.name : 'یک فایل .xlsx' },
          { title: 'انتخاب ستون مسیر', hint: 'کدام ستون، مسیر فایل‌هاست' },
          { title: 'بررسی و شروع', hint: 'مسیرهای پیدانشده کنار گذاشته می‌شوند' },
        ].map((s, i) => {
          const n = i + 1
          const done = n < step
          const active = n === step
          return (
            <li key={n} className={cn('flex items-center gap-3 rounded-xl border bg-card px-4 py-3',
              active ? 'border-primary ring-3 ring-primary/10' : 'border-border', n > step && 'opacity-60')}>
              <span className={cn('grid size-8 shrink-0 place-items-center rounded-full text-[13px] font-bold',
                done ? 'bg-success-subtle text-success-text' : active ? 'bg-primary text-white' : 'bg-secondary text-muted-foreground')}>
                {done ? <Check className="size-4" /> : fa(n)}
              </span>
              <span className="min-w-0">
                <span className="block text-[13.5px] font-bold">{s.title}</span>
                <span className="block truncate text-[11.5px] text-muted-foreground" dir="auto">{s.hint}</span>
              </span>
            </li>
          )
        })}
      </ol>

      <section {...getRootProps()} className="overflow-hidden rounded-xl border border-border bg-card shadow-xs">
        <input {...getInputProps()} />
        {!file ? (
          <div className={cn('m-5 cursor-pointer rounded-xl border-2 border-dashed px-5 py-10 text-center',
            isDragActive ? 'border-primary bg-accent' : 'border-input bg-muted/30')}>
            <span className="mx-auto mb-3 grid size-12 place-items-center rounded-xl bg-success-subtle text-success-text">
              <FileSpreadsheet className="size-5" />
            </span>
            <div className="text-[14.5px] font-bold">فایل Excel را اینجا رها کنید یا کلیک کنید</div>
            <div className="mt-1.5 text-[12.5px] text-muted-foreground">یک ستون از آن باید مسیر فایل هر برگه در آرشیو باشد</div>
          </div>
        ) : (
          <>
            <div className="flex flex-wrap items-center gap-3 border-b border-border px-5 py-4">
              <span className="grid size-10 place-items-center rounded-lg bg-success-subtle text-success-text">
                <FileSpreadsheet className="size-5" />
              </span>
              <div className="min-w-0 flex-1">
                <div dir="ltr" className="truncate text-start text-[14px] font-bold">{file.name}</div>
                <div className="text-[12px] text-muted-foreground">
                  {fa(sheets.length)} برگه · {fa(sheets.reduce((s, x) => s + x.rows, 0))} ردیف · {faBytes(file.size)}
                </div>
              </div>
              <Button variant="outline" onClick={open}>تعویض فایل</Button>
            </div>

            {inspecting ? <div className="p-5"><Skeleton className="h-40" /></div> : (
              <div className="p-5">
                <div className="grid items-end gap-4 md:grid-cols-[1fr_1fr_1fr_auto]">
                  <label className="flex flex-col gap-1.5 text-[12.5px] font-medium">
                    برگه (Sheet)
                    <NativeSelect value={sheet} onChange={e => {
                      setSheet(e.target.value)
                      const s = sheets.find(x => x.name === e.target.value)
                      setColumn(s?.path_column ?? s?.columns[0]?.letter ?? '')
                      setPriorityColumn(s?.priority_column ?? '')
                      setFolderColumn(s?.folder_column ?? '')
                    }} className="w-full">
                      {sheets.map(s => <NativeSelectOption key={s.name} value={s.name}>{s.name} ({fa(s.rows)} ردیف)</NativeSelectOption>)}
                    </NativeSelect>
                  </label>
                  <label className="flex flex-col gap-1.5 text-[12.5px] font-medium">
                    ستون مسیر فایل
                    <NativeSelect value={column} onChange={e => setColumn(e.target.value)} className="w-full">
                      {current?.columns.map(c => (
                        <NativeSelectOption key={c.letter} value={c.letter}>{c.letter}{c.header ? ` — ${c.header}` : ''}</NativeSelectOption>
                      ))}
                    </NativeSelect>
                  </label>
                  <label className="flex flex-col gap-1.5 text-[12.5px] font-medium">
                    ستون پوشه (اختیاری)
                    <NativeSelect value={folderColumn} onChange={e => setFolderColumn(e.target.value)}
                      className="w-full" aria-label="ستون پوشه">
                      <NativeSelectOption value="">بدون ستون پوشه — مسیر کامل در ستون مسیر</NativeSelectOption>
                      {current?.columns.filter(c => c.letter !== column).map(c => (
                        <NativeSelectOption key={c.letter} value={c.letter}>{c.letter}{c.header ? ` — ${c.header}` : ''}</NativeSelectOption>
                      ))}
                    </NativeSelect>
                  </label>
                  <label className="flex h-10 items-center gap-2 text-[13px]">
                    <Checkbox checked={header} onCheckedChange={v => setHeader(v === true)} />
                    ردیف اول عنوان ستون‌هاست
                  </label>
                </div>

                <div className="mt-4 flex flex-wrap items-end gap-x-6 gap-y-3 rounded-lg border border-border bg-muted/30 px-4 py-3">
                  <div className="flex flex-col gap-1.5 text-[12.5px] font-medium">
                    ردیف‌هایی که خوانده شوند
                    <Segmented<'all' | 'selective'> ariaLabel="حالت انتخاب ردیف‌ها"
                      value={priorityColumn ? 'selective' : 'all'}
                      onChange={m => setPriorityColumn(m === 'all' ? '' : selectiveColumn)}
                      options={[
                        { value: 'all', label: 'همه‌ی ردیف‌ها' },
                        { value: 'selective', label: 'انتخاب بر اساس اولویت' },
                      ]} />
                  </div>
                  {priorityColumn && (
                    <label className="flex flex-col gap-1.5 text-[12.5px] font-medium">
                      ستون اولویت
                      <NativeSelect value={priorityColumn} onChange={e => setPriorityColumn(e.target.value)}
                        className="w-56 max-w-full">
                        {current?.columns.filter(c => c.letter !== column).map(c => (
                          <NativeSelectOption key={c.letter} value={c.letter}>{c.letter}{c.header ? ` — ${c.header}` : ''}</NativeSelectOption>
                        ))}
                      </NativeSelect>
                    </label>
                  )}
                  {priorityColumn && (
                    <fieldset className="m-0 flex min-w-0 flex-col gap-1.5 border-0 p-0">
                      <legend className="mb-1.5 p-0 text-[12.5px] font-medium">فقط ردیف‌هایی با این اولویت خوانده شوند</legend>
                      <div className="flex flex-wrap gap-2">
                        {[1, 2, 3].map(n => {
                          const on = levels.includes(n)
                          const count = preview?.priority_counts?.[String(n) as '1' | '2' | '3']
                          return (
                            <label key={n} className={cn(
                              'flex h-10 cursor-pointer items-center gap-2 rounded-lg border bg-card px-3 text-[13px]',
                              on ? 'border-primary bg-accent font-bold text-primary' : 'border-input')}>
                              <Checkbox checked={on} aria-label={`اولویت ${fa(n)}`}
                                onCheckedChange={v => setLevels(cur => v === true
                                  ? [...cur, n].filter((x, i, a) => a.indexOf(x) === i) : cur.filter(x => x !== n))} />
                              اولویت {fa(n)}
                              {count !== undefined && <span className="text-[11.5px] font-normal text-muted-foreground">({fa(count)})</span>}
                            </label>
                          )
                        })}
                      </div>
                    </fieldset>
                  )}
                  {priorityColumn && levels.length === 0 && (
                    <span className="pb-2.5 text-[12.5px] text-danger-text">حداقل یک اولویت را انتخاب کنید، یا حالت «همه‌ی ردیف‌ها» را بزنید.</span>
                  )}
                  {priorityColumn && !!preview?.priority_counts?.none && (
                    <span className="pb-2.5 text-[12px] text-muted-foreground">
                      {fa(preview.priority_counts.none)} ردیف اولویت نامعتبر یا خالی دارد و خوانده نمی‌شود.
                    </span>
                  )}
                </div>

                <div className="mt-4 overflow-x-auto rounded-lg border border-border" dir="ltr">
                  {previewing && !preview ? <Skeleton className="h-48 rounded-none" /> : (
                    <table className="w-full text-[12.5px]">
                      <thead>
                        <tr className="bg-muted/50 text-[12px] text-muted-foreground">
                          <th className="w-12 px-3 py-2.5 text-start font-medium">#</th>
                          {(preview?.columns ?? []).map((c, i) => (
                            <th key={c.letter} className={cn('px-3 py-2.5 text-start font-medium',
                              (i === columnIndex || i === priorityIndex || i === folderIndex) && 'bg-accent text-primary')}>
                              {c.letter}{c.header ? ` — ${c.header}` : ''}{(i === columnIndex || i === priorityIndex || i === folderIndex) && ' ✓'}
                            </th>
                          ))}
                          <th className="w-32 px-3 py-2.5 text-start font-medium">In the archive</th>
                        </tr>
                      </thead>
                      <tbody>
                        {rows.map(r => (
                          <tr key={r.row} className={cn('border-t border-border', (r.skipped || r.unsupported) && 'opacity-50')}>
                            <td className="px-3 py-2.5 text-muted-foreground">{r.row}</td>
                            {(preview?.columns ?? []).map((c, i) => (
                              <td key={c.letter} className={cn('max-w-[260px] truncate px-3 py-2.5',
                                i === columnIndex && 'bg-accent/40 font-medium')}>{r.cells[i] ?? ''}</td>
                            ))}
                            <td className="px-3 py-2.5">
                              {r.skipped
                                ? <Pill tone="neutral">skipped</Pill>
                                : r.unsupported
                                  ? <Pill tone="neutral">unsupported</Pill>
                                  : <Pill tone={r.found ? 'success' : 'danger'}>{r.found ? 'found' : 'not found'}</Pill>}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </div>
              </div>
            )}

            <div className="flex flex-wrap items-center gap-3 border-t border-border bg-muted/40 px-5 py-3.5">
              <span className="text-[13px]">
                {preview ? (
                  <>
                    <b>{fa(preview.found)}</b> مسیر پیدا شد · <b className="text-danger-text">{fa(preview.missing)}</b> پیدا نشد
                    {preview.unsupported > 0 && <> · <b>{fa(preview.unsupported)}</b> قالب پردازش‌نشدنی کنار گذاشته شد</>}
                    {preview.skipped > 0 && <> · <b>{fa(preview.skipped)}</b> ردیف با اولویت دیگر کنار گذاشته شد</>}
                    {preview.missing > 0 && (
                      <button type="button" onClick={downloadMissing} className="ms-1 text-primary hover:underline">(دانلود فهرست)</button>
                    )}
                  </>
                ) : previewing ? 'در حال بررسی مسیرها…' : ''}
              </span>
              <Button size="lg" className="ms-auto" onClick={start} disabled={busy || noLevels || !preview?.found}>
                {busy && <Spinner />} شروع پردازش {fa(preview?.found ?? 0)} فایل
              </Button>
            </div>
          </>
        )}
      </section>
    </div>
  )
}
