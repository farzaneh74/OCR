import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { useIsAdmin } from '@/lib/roles'
import {
  Bell, ChevronLeft, ChevronsUpDown, ChevronDown, ChevronUp, Filter, Folder,
  Layers, Search, Trash2, TriangleAlert, X,
} from 'lucide-react'
import { toast } from 'sonner'
import { documentsApi } from '../services/api'
import TreeSidebar, { LEVEL_NAMES, type TreeSelection } from '../components/TreeSidebar'
import { DrawingNumber } from '@/components/drawing-number'
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle,
} from '@/components/ui/empty'
import { Spinner } from '@/components/ui/spinner'
import { Kbd } from '@/components/ui/kbd'
import { NativeSelect, NativeSelectOption } from '@/components/ui/native-select'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { Skeleton } from '@/components/ui/skeleton'
import {
  Table, TableBody, TableCell, TableHead, TableHeader, TableRow,
} from '@/components/ui/table'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { PageHeader } from '@/components/page'
import { Pill } from '@/components/pill'
import { FILE_FORMATS, extensionLabel, extensionTone } from '@/lib/labels'
import { fa, latinDate, num, plainNumber } from '@/lib/format'
import { cn } from '@/lib/utils'
import { Pager } from '@/components/pager'
import { useReturnToItem } from '../hooks/useReturnToItem'
import type { DocumentFacets, DocumentListItem } from '../types'

/* ═══════════════════════════════════════════════════════════════════════════
   آرشیو اسناد — every drawing that was read, by the plant's structure.

   The bar across the top is the search and the same four attention filters the
   dashboard's «نیازمند توجه» cards use. The tree is the plant, the table the
   drawings in the chosen branch. Each table column carries its own filter, the
   way a spreadsheet does. Everything lives in the URL, so a filtered view is a
   link that can be shared.

   The list reads left to right like every list of documents — drawing numbers
   and English titles line up on the left. Each row is titled by the file the
   sheet was uploaded as, with the drawing number the OCR read from it beneath.
   Arrow keys walk it, Enter opens a row; coming back lands on the same page
   with the row that was opened in view.
   ═══════════════════════════════════════════════════════════════════════════ */

const PAGE_SIZE = 50

const SORTS = [
  { value: 'updated_at:desc', label: 'آخرین تغییر' },
  { value: 'full_number:asc', label: 'شماره نقشه' },
  { value: 'created_at:desc', label: 'تاریخ ورود' },
]

/* The attention categories the archive filters by. «کنار گذاشته شده» and «خطا
   در پردازش» live on the dedicated «کنارگذاشته‌شده» page, not here, so only the
   two that belong to filed documents remain. One at a time, matching the
   server's single `attention` value. */
const ATTENTION = [
  { key: 'needs_review', label: 'نیازمند بررسی', icon: TriangleAlert, active: 'border-warning/60 bg-warning-subtle text-warning-text' },
  { key: 'has_warning', label: 'هشداردارها', icon: Bell, active: 'border-orange/60 bg-orange-subtle text-orange-text' },
] as const

type Attention = (typeof ATTENTION)[number]['key']

/* One source of truth for the column geometry: the header, the skeleton and
   the rows have to line up. */
const COL = {
  select:     'w-9 ps-4',
  number:     'w-full min-w-[200px] ps-4',
  sheet:      'w-[64px] text-center',
  revision:   'w-[68px] text-center',
  specs:      'w-[64px]',
  format:     'w-[84px]',
  contractor: 'w-[124px]',
  uploader:   'w-[124px]',
  updated:    'w-[88px] pe-4 text-end',
} as const

export default function BrowsePage() {
  const navigate = useNavigate()
  const isAdmin = useIsAdmin()
  const [params, setParams] = useSearchParams()

  const path = params.getAll('path')
  const query = params.get('q') || ''
  const page = Number(params.get('page') || 1)
  const sort = params.get('sort') || 'updated_at'
  const order = params.get('order') || (sort === 'full_number' ? 'asc' : 'desc')
  const attention = (params.get('attention') || '') as Attention | ''
  const sizes = params.getAll('size')
  const contractors = params.getAll('contractor')
  const revisions = params.getAll('revision')
  const sheets = params.getAll('sheet')
  const uploaders = params.getAll('uploader')
  const formats = params.getAll('format')

  const [docs, setDocs] = useState<DocumentListItem[]>([])
  const [total, setTotal] = useState(0)
  const [facets, setFacets] = useState<DocumentFacets | null>(null)
  const [loading, setLoading] = useState(true)
  const [search, setSearch] = useState(query)
  const [cursor, setCursor] = useState(-1)
  // Permanent deletion (admin only): which rows are ticked, what a confirm
  // dialog is about to remove, and whether a removal is in flight.
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [pendingDelete, setPendingDelete] = useState<DocumentListItem[] | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [refresh, setRefresh] = useState(0)

  const listRef = useRef<HTMLDivElement>(null)
  // The row opened last, brought back into view when the list is shown again.
  const remember = useReturnToItem('browse', !loading && docs.length > 0)
  const openDoc = useCallback((d: DocumentListItem) => {
    remember(d.uuid)
    navigate(`/documents/${d.uuid}`)
  }, [remember, navigate])
  const searchRef = useRef<HTMLInputElement>(null)
  // Which request is the current one; an answer for an older query is dropped
  // rather than painted over the list the operator is now looking at.
  const requestSeq = useRef(0)
  const pathKey = path.join('/')
  const selection: TreeSelection = useMemo(() => ({ path }), [pathKey])
  const filterKey = [attention, sizes.join(','), contractors.join(','), revisions.join(','),
    sheets.join(','), uploaders.join(','), formats.join(',')].join('|')

  const patch = useCallback((next: Record<string, string | string[] | undefined>) => {
    const sp = new URLSearchParams()
    const merged: Record<string, string | string[] | undefined> = {
      path, q: query || undefined, page: '1', sort, order,
      attention: attention || undefined,
      size: sizes, contractor: contractors, revision: revisions, sheet: sheets,
      uploader: uploaders, format: formats, ...next,
    }
    Object.entries(merged).forEach(([k, v]) => {
      if (v === undefined || v === '') return
      if (Array.isArray(v)) v.forEach(item => sp.append(k, item))
      else sp.set(k, v)
    })
    setParams(sp)
  }, [pathKey, query, sort, order, filterKey, setParams])

  useEffect(() => {
    const seq = ++requestSeq.current
    setLoading(true)
    setCursor(-1)
    setSelected(new Set())
    documentsApi.list({
      path, q: query || undefined, page, page_size: PAGE_SIZE, sort, order,
      attention: attention || undefined,
      size: sizes.length ? sizes : undefined,
      contractor: contractors.length ? contractors : undefined,
      revision: revisions.length ? revisions : undefined,
      sheet: sheets.length ? sheets : undefined,
      uploader: uploaders.length ? uploaders : undefined,
      format: formats.length ? formats : undefined,
    })
      .then(r => {
        if (seq !== requestSeq.current) return
        setDocs(r.data.items); setTotal(r.data.total)
      })
      .catch(() => { if (seq === requestSeq.current) toast.error('دریافت فهرست اسناد ناموفق بود') })
      .finally(() => { if (seq === requestSeq.current) setLoading(false) })
  }, [pathKey, query, page, sort, order, filterKey, refresh])

  // The counts behind the filters, for the branch and the search.
  useEffect(() => {
    documentsApi.facets({ path, q: query || undefined })
      .then(r => setFacets(r.data))
      .catch(() => setFacets(null))
  }, [pathKey, query])

  /* A page past the end — the list shrank under a filter, or a link is old —
     goes to the last page that has rows instead of an empty branch. */
  useEffect(() => {
    if (!loading && docs.length === 0 && total > 0 && page > 1) {
      patch({ page: String(Math.max(1, Math.ceil(total / PAGE_SIZE))) })
    }
  }, [loading, docs.length, total, page])

  useEffect(() => { setSearch(query) }, [query])

  /* Search as you type: a short pause after the last keystroke runs the query,
     so the list narrows without waiting for Enter. Enter still submits at once. */
  useEffect(() => {
    const trimmed = search.trim()
    if (trimmed === query) return
    const timer = setTimeout(() => patch({ q: trimmed || undefined }), 300)
    return () => clearTimeout(timer)
  }, [search, query, patch])

  /* Ctrl+K (or ⌘K) puts the cursor in the search box. Arrow keys walk the
     list and Enter opens - faster than the mouse when checking a run of
     sheets. Enter on a focused control belongs to that control. */
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault()
        searchRef.current?.focus()
        return
      }
      const target = e.target as HTMLElement | null
      const tag = target?.tagName
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target?.isContentEditable) return
      if (e.key === 'Enter' && target?.closest?.('button, a, [role="button"], [role="menuitem"]')) return
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault()
        setCursor(c => {
          const next = e.key === 'ArrowDown'
            ? Math.min(docs.length - 1, c + 1)
            : Math.max(0, c - 1)
          listRef.current?.querySelectorAll('[data-row]')[next]
            ?.scrollIntoView({ block: 'nearest' })
          return next
        })
      } else if (e.key === 'Enter' && cursor >= 0 && docs[cursor]) {
        openDoc(docs[cursor])
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [docs, cursor, openDoc])

  const toggleSort = (column: string) => {
    if (sort === column) patch({ order: order === 'asc' ? 'desc' : 'asc', page: String(page) })
    else patch({ sort: column, order: column === 'full_number' ? 'asc' : 'desc' })
  }

  const attentionCount = (key: Attention) => facets?.[key] ?? 0

  const levelCrumbs = path.map((code, i) => ({ code, level: ['group', 'unit', 'section', 'dept', 'subdept'][i] }))
  const anyColumnFilter = sizes.length > 0 || contractors.length > 0 || revisions.length > 0
    || sheets.length > 0 || uploaders.length > 0 || formats.length > 0

  /* Selection + permanent deletion. Ticking rows works like the rejected page;
     each delete removes the document everywhere — its images in MinIO, its
     database rows, and its graph and search entries (see the API). */
  const allChecked = docs.length > 0 && docs.every(d => selected.has(d.uuid))
  const someChecked = docs.some(d => selected.has(d.uuid))
  const chosen = docs.filter(d => selected.has(d.uuid))
  const toggleOne = (uuid: string) => setSelected(prev => {
    const next = new Set(prev)
    if (next.has(uuid)) next.delete(uuid)
    else next.add(uuid)
    return next
  })

  const deleteDocs = async (targets: DocumentListItem[]) => {
    if (!targets.length) return
    setDeleting(true)
    const results = await Promise.allSettled(targets.map(t => documentsApi.remove(t.uuid)))
    const failed = results.filter(r => r.status === 'rejected').length
    if (failed) toast.error(`حذف ${fa(failed)} سند ناموفق بود`)
    else toast.success(targets.length === 1
      ? 'سند و همه‌ی داده‌های آن حذف شد'
      : `${fa(targets.length)} سند و همه‌ی داده‌های آن‌ها حذف شدند`)
    setDeleting(false)
    setPendingDelete(null)
    setSelected(new Set())
    // The page may have emptied; step back a page when it did, else reload.
    if (targets.length >= docs.length && page > 1) patch({ page: String(page - 1) })
    else setRefresh(n => n + 1)
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <PageHeader title="آرشیو اسناد" />

      <AlertDialog open={pendingDelete !== null}
        onOpenChange={open => { if (!open && !deleting) setPendingDelete(null) }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>حذف دائمی سند</AlertDialogTitle>
            <AlertDialogDescription>
              {pendingDelete?.length === 1
                ? 'این سند و همه‌ی داده‌های مرتبط با آن (تصاویر در انبار، رکوردهای پایگاه‌داده و نمایه‌ها) برای همیشه حذف می‌شود.'
                : `${fa(pendingDelete?.length ?? 0)} سند و همه‌ی داده‌های مرتبط با آن‌ها برای همیشه حذف می‌شوند.`}
              {' '}این عمل بازگشت‌پذیر نیست.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleting}>انصراف</AlertDialogCancel>
            <Button variant="destructive" disabled={deleting}
              onClick={() => pendingDelete && deleteDocs(pendingDelete)}>
              {deleting && <Spinner />} حذف دائمی
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <div className="scrollport min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto flex max-w-[1400px] flex-col gap-4 px-7 pt-6 pb-14">

          {/* ── Search and the four attention filters ─────────────────────── */}
          <div className="rounded-xl border border-border bg-card p-4 shadow-xs">
            <div className="relative">
              <Search aria-hidden className="pointer-events-none absolute start-3.5 top-1/2 size-[18px] -translate-y-1/2 text-muted-foreground" />
              <input
                ref={searchRef}
                value={search}
                onChange={e => setSearch(e.target.value)}
                onKeyDown={e => { if (e.key === 'Enter') patch({ q: search.trim() || undefined }) }}
                placeholder="شماره نقشه، عنوان، شماره قطعه، پیمانکار یا یک ردیف از جدول قطعات…"
                aria-label="جست‌وجو در آرشیو"
                dir="rtl"
                className="h-12 w-full rounded-lg border border-input bg-card ps-11 pe-24 text-[14px] outline-none placeholder:text-muted-foreground hover:border-[var(--border-hover)] focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/20"
              />
              <div className="absolute end-3 top-1/2 flex -translate-y-1/2 items-center gap-1.5">
                {!!search && (
                  <button type="button" aria-label="پاک کردن"
                    onClick={() => { setSearch(''); patch({ q: undefined }) }}
                    className="grid size-6 place-items-center rounded-md text-muted-foreground hover:text-foreground">
                    <X className="size-4" />
                  </button>
                )}
                <Kbd dir="ltr">Ctrl K</Kbd>
              </div>
            </div>

            <div className="mt-3.5 flex flex-wrap items-center gap-2">
              <span className="text-[12.5px] text-muted-foreground">نیازمند توجه:</span>
              {ATTENTION.map(f => {
                const on = attention === f.key
                const Icon = f.icon
                return (
                  <button key={f.key} type="button" aria-pressed={on}
                    onClick={() => patch({ attention: on ? undefined : f.key })}
                    className={cn(
                      'inline-flex h-8 shrink-0 items-center gap-1.5 rounded-full border px-3 text-[12.5px] font-medium whitespace-nowrap transition-colors',
                      on ? f.active
                        : 'border-border bg-card text-secondary-foreground hover:border-[var(--border-hover)] hover:text-foreground',
                    )}>
                    {on ? <X className="size-3.5" /> : <Icon className="size-3.5" />}
                    {f.label}
                    <span className={cn('rounded-full px-1.5 text-[11px] tabular-nums',
                      on ? 'bg-black/5' : 'bg-secondary')}>{fa(attentionCount(f.key))}</span>
                  </button>
                )
              })}
              <div className="ms-auto flex items-center gap-2">
                <span className="text-[12.5px] text-muted-foreground">مرتب‌سازی:</span>
                <NativeSelect size="sm" value={`${sort}:${order}`} aria-label="مرتب‌سازی"
                  onChange={e => { const [s, o] = e.target.value.split(':'); patch({ sort: s, order: o }) }}>
                  {SORTS.map(o => <NativeSelectOption key={o.value} value={o.value}>{o.label}</NativeSelectOption>)}
                  {!SORTS.some(o => o.value === `${sort}:${order}`) && (
                    <NativeSelectOption value={`${sort}:${order}`}>
                      {sort === 'full_number' ? 'شماره نقشه' : 'آخرین تغییر'} ({order === 'asc' ? 'صعودی' : 'نزولی'})
                    </NativeSelectOption>
                  )}
                </NativeSelect>
              </div>
            </div>
          </div>

          {/* ── Tree and drawings ─────────────────────────────────────────── */}
          <div className="grid items-start gap-4 lg:grid-cols-[340px_minmax(0,1fr)]">
            <TreeSidebar selection={selection} onSelect={s => patch({ path: s.path, page: '1' })}
              className="lg:sticky lg:top-0 lg:max-h-[calc(100svh-120px)]" />

            <section className="overflow-hidden rounded-xl border border-border bg-card shadow-xs">
              <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-border px-5 py-3.5">
                <nav aria-label="شاخه" className="flex min-w-0 flex-wrap items-center gap-1 text-[13px]">
                  {path.length === 0
                    ? <span className="font-bold">همه‌ی اسناد</span>
                    : <button type="button" className="text-muted-foreground hover:text-primary"
                        onClick={() => patch({ path: [] })}>همه‌ی اسناد</button>}
                  {levelCrumbs.map((crumb, i) => (
                    <Fragment key={i}>
                      <ChevronLeft className="size-3.5 text-muted-foreground/60" aria-hidden />
                      {i === levelCrumbs.length - 1 ? (
                        <span className="font-bold">{LEVEL_NAMES[crumb.level]} <span dir="ltr" className="code">{crumb.code}</span></span>
                      ) : (
                        <button type="button" className="text-muted-foreground hover:text-primary"
                          onClick={() => patch({ path: path.slice(0, i + 1) })}>
                          {LEVEL_NAMES[crumb.level]} <span dir="ltr" className="code">{crumb.code}</span>
                        </button>
                      )}
                    </Fragment>
                  ))}
                </nav>
                <div className="ms-auto flex items-center gap-3">
                  {isAdmin && chosen.length > 0 && (
                    <Button variant="destructive" size="sm" onClick={() => setPendingDelete(chosen)}>
                      <Trash2 /> حذف {fa(chosen.length)} مورد
                    </Button>
                  )}
                  <span className="flex items-center gap-2 text-[12px] text-muted-foreground">
                    {loading ? 'در حال بارگذاری…'
                      : `${fa(total)} نقشه${query ? ` · مطابق «${query}»` : ''}`}
                    {anyColumnFilter && !loading && (
                      <button type="button" onClick={() => patch({ size: [], contractor: [], revision: [], sheet: [], uploader: [], format: [] })}
                        className="inline-flex items-center gap-1 text-primary hover:underline">
                        <X className="size-3.5" /> پاک‌کردن فیلتر ستون‌ها
                      </button>
                    )}
                  </span>
                </div>
              </div>

              {/* The table is its own scroll area, a little shorter than the
                  window: its horizontal scrollbar is always on screen at the
                  bottom of the card rather than after the last row, and the
                  column headers (with their filters) stay in view while the
                  rows scroll under them. */}
              <div ref={listRef} dir="ltr"
                className="list-scroll-host">
                {loading ? (
                  <Table>
                    <ColumnHeader sort={sort} order={order} onSort={toggleSort}
                      facets={facets} sizes={sizes} contractors={contractors} revisions={revisions}
                      sheets={sheets} uploaders={uploaders} formats={formats} patch={patch}
                      isAdmin={isAdmin} allChecked={allChecked} someChecked={someChecked}
                      onToggleAll={() => setSelected(allChecked ? new Set() : new Set(docs.map(d => d.uuid)))} />
                    <TableBody>
                      {Array.from({ length: 8 }, (_, i) => (
                        <TableRow key={i} className="hover:bg-transparent">
                          {isAdmin && <TableCell className={COL.select}><Skeleton className="size-4" /></TableCell>}
                          <TableCell className={COL.number}>
                            <Skeleton className="h-3.5 w-[160px]" /><Skeleton className="mt-2 h-3 w-[60%]" />
                          </TableCell>
                          <TableCell className={COL.sheet}><Skeleton className="mx-auto h-3.5 w-8" /></TableCell>
                          <TableCell className={COL.revision}><Skeleton className="mx-auto h-5 w-9" /></TableCell>
                          <TableCell className={COL.specs}><Skeleton className="h-3.5 w-[60px]" /></TableCell>
                          <TableCell className={COL.format}><Skeleton className="h-5 w-12 rounded-full" /></TableCell>
                          <TableCell className={COL.contractor}><Skeleton className="h-3.5 w-[90px]" /></TableCell>
                          <TableCell className={COL.uploader}><Skeleton className="h-3.5 w-[90px]" /></TableCell>
                          <TableCell className={COL.updated}><Skeleton className="ms-auto h-3.5 w-16" /></TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                ) : docs.length === 0 ? (
                  <Empty dir="rtl" className="fade-in py-16">
                    <EmptyHeader>
                      <EmptyMedia variant="icon">{query ? <Search /> : <Folder />}</EmptyMedia>
                      <EmptyTitle>
                        {query ? 'سندی با این عبارت یافت نشد' : 'در این شاخه سندی با این فیلترها نیست'}
                      </EmptyTitle>
                      <EmptyDescription>
                        {query
                          ? 'عبارت کوتاه‌تری امتحان کنید، یا از جستجوی درخت استفاده کنید تا شاخه‌های دارای نتیجه باز شوند.'
                          : 'شاخه‌ای دیگر از درخت را انتخاب کنید یا فیلترها را بردارید.'}
                      </EmptyDescription>
                    </EmptyHeader>
                    <EmptyContent>
                      {query
                        ? <Button variant="outline" onClick={() => { setSearch(''); patch({ q: undefined }) }}>پاک کردن جستجو</Button>
                        : isAdmin && path.length === 0 && !attention && !anyColumnFilter
                          ? <Button onClick={() => navigate('/ingest')}>ورود اسناد</Button>
                          : null}
                    </EmptyContent>
                  </Empty>
                ) : (
                  <Table>
                    <ColumnHeader sort={sort} order={order} onSort={toggleSort}
                      facets={facets} sizes={sizes} contractors={contractors} revisions={revisions}
                      sheets={sheets} uploaders={uploaders} formats={formats} patch={patch}
                      isAdmin={isAdmin} allChecked={allChecked} someChecked={someChecked}
                      onToggleAll={() => setSelected(allChecked ? new Set() : new Set(docs.map(d => d.uuid)))} />
                    <TableBody className="stagger">
                      {docs.map((d, i) => {
                        /* The file name is the row's title; the number the OCR
                           read from the title block sits under it. A sheet with
                           no recorded file name is titled by its number. */
                        const extracted = plainNumber(d.drawing_number_core || d.full_number)
                        const title = d.source_filename || extracted
                        return (
                        <TableRow
                          key={d.uuid}
                          data-row
                          data-return-id={d.uuid}
                          tabIndex={0}
                          onClick={() => openDoc(d)}
                          onMouseEnter={() => setCursor(i)}
                          onFocus={() => setCursor(i)}
                          className={cn(
                            'cursor-pointer border-s-[3px] border-s-transparent',
                            cursor === i && 'border-s-primary bg-accent/50 hover:bg-accent/50',
                          )}
                        >
                          {isAdmin && (
                            <TableCell className={COL.select} onClick={e => e.stopPropagation()}>
                              <Checkbox aria-label={title}
                                checked={selected.has(d.uuid)} onCheckedChange={() => toggleOne(d.uuid)} />
                            </TableCell>
                          )}
                          <TableCell className={cn(COL.number, 'py-3')}>
                            <div className="flex min-w-0 items-center gap-2">
                              <span dir="ltr" title={title}
                                className="block min-w-0 max-w-[460px] truncate text-start text-[14px] font-bold">
                                {title}
                              </span>
                              {d.warning_count > 0 && (
                                <Tooltip>
                                  <TooltipTrigger asChild>
                                    <span className="inline-flex items-center gap-1 rounded-md bg-warning-subtle px-1.5 py-px text-[11.5px] font-bold text-warning-text">
                                      <TriangleAlert className="size-3" />{num(d.warning_count)}
                                    </span>
                                  </TooltipTrigger>
                                  <TooltipContent dir="ltr">
                                    {num(d.warning_count)} open warning{d.warning_count === 1 ? '' : 's'}
                                  </TooltipContent>
                                </Tooltip>
                              )}
                              {d.is_edited && (
                                <span className="rounded-md bg-purple-subtle px-1.5 py-px text-[11px] font-semibold text-purple-text">
                                  {d.edited_by ? `edited by ${d.edited_by}` : 'edited'}
                                </span>
                              )}
                            </div>
                            {d.source_filename && (
                              <div className="mt-0.5 flex items-center gap-1.5 text-[12px]">
                                <span className="text-muted-foreground">Drawing no.</span>
                                <DrawingNumber className="font-semibold text-secondary-foreground">{extracted}</DrawingNumber>
                              </div>
                            )}
                            <div dir="auto" className="mt-0.5 max-w-[520px] truncate text-start text-[12px] text-muted-foreground">
                              {d.description || 'No title'}
                            </div>
                          </TableCell>
                          <TableCell className={COL.sheet}>
                            {d.sheet_number
                              ? <DrawingNumber className="text-[12.5px] font-semibold">{d.sheet_number}</DrawingNumber>
                              : <span className="text-muted-foreground">—</span>}
                          </TableCell>
                          <TableCell className={COL.revision}>
                            <span className="inline-flex min-w-8 items-center justify-center rounded-md bg-secondary px-2 py-0.5 text-[12px] font-bold">
                              {d.latest_revision_code || '—'}
                            </span>
                            {d.revision_count > 1 && (
                              <span title={`${num(d.revision_count)} revisions`} className="ms-1 text-[11px] text-muted-foreground">
                                <Layers className="inline size-3" /> {num(d.revision_count)}
                              </span>
                            )}
                          </TableCell>
                          <TableCell className={cn(COL.specs, 'text-secondary-foreground')}>
                            {d.size || '—'}
                          </TableCell>
                          <TableCell className={COL.format}>
                            <Pill tone={extensionTone(d.source_filename, d.source_format)} dir="ltr">
                              {extensionLabel(d.source_filename, d.source_format)}
                            </Pill>
                          </TableCell>
                          <TableCell className={cn(COL.contractor, 'text-secondary-foreground')}>
                            <span className="block max-w-[112px] truncate">{d.contractor ? d.contractor.toUpperCase() : '—'}</span>
                          </TableCell>
                          <TableCell className={cn(COL.uploader, 'text-[12px] text-secondary-foreground')}>
                            {d.uploaded_by
                              ? <span dir="auto" className="block max-w-[112px] truncate">{d.uploaded_by}</span>
                              : <span className="text-muted-foreground">—</span>}
                          </TableCell>
                          <TableCell className={cn(COL.updated, 'text-[12px] text-muted-foreground')}>
                            {latinDate(d.updated_at)}
                          </TableCell>
                        </TableRow>
                        )
                      })}
                    </TableBody>
                  </Table>
                )}
              </div>

              {!loading && docs.length > 0 && (
                <div dir="rtl" className="border-t border-border px-5 py-3">
                  <Pager total={total} page={page} perPage={PAGE_SIZE} alwaysShow
                    onChange={p => patch({ page: String(p) })} />
                </div>
              )}
            </section>
          </div>
        </div>
      </div>
    </div>
  )
}

type PatchFn = (next: Record<string, string | string[] | undefined>) => void

/* The header: a sort-aware label on top, and under it a per-column filter the
   way a spreadsheet gives each column its own. Sorting and filtering both live
   in the URL, so each control is a plain button. */
function ColumnHeader({ sort, order, onSort, facets, sizes, contractors, revisions, sheets, uploaders, formats, patch,
  isAdmin, allChecked, someChecked, onToggleAll }: {
  sort: string; order: string; onSort: (c: string) => void
  facets: DocumentFacets | null
  sizes: string[]; contractors: string[]; revisions: string[]; sheets: string[]; uploaders: string[]; formats: string[]; patch: PatchFn
  isAdmin: boolean; allChecked: boolean; someChecked: boolean; onToggleAll: () => void
}) {
  return (
    <TableHeader>
      <TableRow className="bg-muted/50 hover:bg-muted/50 [&>th]:h-auto [&>th]:py-2.5">
        {isAdmin && (
          <TableHead className={COL.select}>
            <Checkbox aria-label="انتخاب همه"
              checked={allChecked ? true : someChecked ? 'indeterminate' : false}
              onCheckedChange={onToggleAll} />
          </TableHead>
        )}
        <TableHead className={COL.number}>
          <div className="flex items-center gap-2">
            <SortButton label="File · Drawing no." column="full_number" active={sort} order={order} onClick={onSort} />
          </div>
        </TableHead>
        <TableHead className={COL.sheet}>
          <ColumnFilter label="Sheet" align="center"
            options={(facets?.sheets ?? []).map(s => ({ value: s.value, label: s.value, count: s.count }))}
            selected={sheets} onChange={next => patch({ sheet: next })} />
        </TableHead>
        <TableHead className={COL.revision}>
          <ColumnFilter label="Rev." align="center"
            options={(facets?.revisions ?? []).map(r => ({ value: r.value, label: r.value || '—', count: r.count }))}
            selected={revisions} onChange={next => patch({ revision: next })} />
        </TableHead>
        <TableHead className={COL.specs}>
          <ColumnFilter label="Size"
            options={(facets?.sizes ?? []).map(s => ({ value: s.value, label: s.value, count: s.count }))}
            selected={sizes} onChange={next => patch({ size: next })} />
        </TableHead>
        <TableHead className={COL.format}>
          <ColumnFilter label="Format"
            options={FILE_FORMATS.map(ext => ({
              value: ext, label: ext,
              count: facets ? (facets.formats.find(f => f.value === ext)?.count ?? 0) : undefined,
            }))}
            selected={formats} onChange={next => patch({ format: next })} />
        </TableHead>
        <TableHead className={COL.contractor}>
          <ColumnFilter label="Contractor"
            options={(facets?.contractors ?? []).map(c => ({ value: c.value, label: c.value.toUpperCase(), count: c.count }))}
            selected={contractors} onChange={next => patch({ contractor: next })} />
        </TableHead>
        <TableHead className={COL.uploader}>
          <ColumnFilter label="Uploaded by"
            options={(facets?.uploaders ?? []).map(u => ({ value: u.value, label: u.label, count: u.count }))}
            selected={uploaders} onChange={next => patch({ uploader: next })} />
        </TableHead>
        <TableHead className={COL.updated}>
          <div className="flex items-center justify-end">
            <SortButton label="Changed" column="updated_at" active={sort} order={order} onClick={onSort} align="end" />
          </div>
        </TableHead>
      </TableRow>
    </TableHeader>
  )
}

function SortButton({ label, column, active, order, onClick, align }: {
  label: string; column: string; active: string; order: string
  onClick: (c: string) => void; align?: 'start' | 'end'
}) {
  const on = active === column
  const Chevron = on ? (order === 'asc' ? ChevronUp : ChevronDown) : ChevronsUpDown
  return (
    <button
      type="button"
      onClick={() => onClick(column)}
      aria-label={`Sort by ${label}`}
      className={cn(
        'inline-flex items-center gap-1 text-[12px] transition-colors',
        align === 'end' ? 'justify-end' : 'justify-start',
        on ? 'font-bold text-foreground' : 'font-medium text-muted-foreground',
      )}
    >
      {label}
      <Chevron className={cn('size-3.5', on ? 'opacity-100' : 'opacity-40')} aria-hidden />
    </button>
  )
}

/* A spreadsheet-style column filter: the column's name with a funnel that turns
   solid and carries a count once something is chosen; the popover is the list of
   values in that column with their counts. */
function ColumnFilter({ label, options, selected, onChange, align }: {
  label: string
  options: { value: string; label: string; count?: number }[]
  selected: string[]
  onChange: (next: string[]) => void
  align?: 'center'
}) {
  const on = selected.length > 0
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button type="button" aria-haspopup="dialog" aria-label={`Filter by ${label}`}
          className={cn(
            'inline-flex items-center gap-1.5 rounded-md px-1.5 py-1 text-[12px] transition-colors',
            align === 'center' && 'mx-auto',
            on ? 'font-bold text-primary' : 'font-medium text-muted-foreground hover:text-foreground',
          )}>
          {label}
          <Filter className={cn('size-3.5', on ? 'fill-primary/20 opacity-100' : 'opacity-40')} aria-hidden />
          {on && <span className="rounded-full bg-primary/10 px-1.5 text-[11px] tabular-nums">{fa(selected.length)}</span>}
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" dir="ltr" className="w-56 p-1.5">
        {options.length === 0 && <div className="px-2 py-3 text-center text-[12px] text-muted-foreground">no values</div>}
        <div className="max-h-72 overflow-y-auto">
          {options.map(o => {
            const checked = selected.includes(o.value)
            return (
              <label key={o.value} className="flex cursor-pointer items-center gap-2.5 rounded-md px-2 py-1.5 text-[13px] hover:bg-muted">
                <Checkbox checked={checked} onCheckedChange={() =>
                  onChange(checked ? selected.filter(v => v !== o.value) : [...selected, o.value])} />
                <span className="min-w-0 flex-1 truncate">{o.label}</span>
                {o.count !== undefined && <span className="text-[11px] text-muted-foreground tabular-nums">{fa(o.count)}</span>}
              </label>
            )
          })}
        </div>
        {on && (
          <button type="button" onClick={() => onChange([])}
            className="mt-1 w-full rounded-md px-2 py-1.5 text-start text-[12px] text-primary hover:bg-muted">
            clear
          </button>
        )}
      </PopoverContent>
    </Popover>
  )
}
