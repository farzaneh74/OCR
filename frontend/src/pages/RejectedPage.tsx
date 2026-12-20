import { useCallback, useEffect, useState } from 'react'
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import {
  Archive, CheckIcon, FileImage, FileText, Info, Inbox, ListFilter, Search, ServerCrash, Trash2,
  TriangleAlert, X,
} from 'lucide-react'
import { toast } from 'sonner'
import { documentsApi, systemApi } from '../services/api'
import { useIsAdmin } from '@/lib/roles'
import {
  AlertDialog, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import {
  Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle,
} from '@/components/ui/empty'
import { Skeleton } from '@/components/ui/skeleton'
import { Spinner } from '@/components/ui/spinner'
import { Chip } from '@/components/controls'
import { PageHeader } from '@/components/page'
import { Pager } from '@/components/pager'
import { Pill } from '@/components/pill'
import { StatTile } from '@/components/stat-tile'
import { DrawingNumber } from '@/components/drawing-number'
import { fa, faAgo, plainNumber } from '@/lib/format'
import { FORMATS, REASONS, REASON_GROUPS, formatLabel, isPdf, reasonLabel } from '@/lib/labels'
import { cn } from '@/lib/utils'
import { useReturnToItem } from '../hooks/useReturnToItem'
import type { RejectedItem } from '../types'

/* ═══════════════════════════════════════════════════════════════════════════
   کنارگذاشته‌شده — sheets the system set aside rather than guess at.

   Built like the archive: a worklist whose rows open a per-file page with the
   scan (zoom and rotate) and the reason beside it. A re-run is one click away —
   for one sheet, the ones ticked, or the whole page. The two tiles say where
   the problem is; the filter panel narrows the list to one reason, and the
   search box finds a sheet by its uploaded file name. Admins can also delete a
   sheet for good — image, records and all.

   The dashboard's «برگه کنارگذاشته‌شده» and «خطا در پردازش» cards link here with
   `?category=…`, so the bucket a person clicked is already applied on arrival.
   Everything lives in the URL, so a filtered view is a link that can be shared.
   ═══════════════════════════════════════════════════════════════════════════ */

const PAGE_SIZE = 50

/* Where a sheet came in from, in the left-to-right list. */
const SOURCE_EN: Record<string, string> = { upload: 'upload', folder: 'archive', excel: 'Excel' }

const CATEGORY_LABEL: Record<Category, string> = {
  title_block: 'مشکل کادر عنوان',
  unreadable: 'شماره یا فیلد ناخوانا',
  set_aside: 'کنار گذاشته شده',
  processing_error: 'خطا در پردازش',
}

/* The categories, in the order the chips show them: the two groups of reasons
   the summary cards count, then the two buckets the dashboard uses. */
type Category = 'title_block' | 'unreadable' | 'set_aside' | 'processing_error'
const CATEGORIES: Category[] = ['title_block', 'unreadable', 'set_aside', 'processing_error']

/* «عدم وجود نقشه مهندسی (PDF)» is offered beside the two buckets: it is one
   reason, filtered as `?reason=`, but operators look for it as a category. */
const PDF_NO_DRAWING = 'pdf_no_drawing'

export default function RejectedPage() {
  const navigate = useNavigate()
  const location = useLocation()
  const isAdmin = useIsAdmin()
  const [params, setParams] = useSearchParams()

  const category = params.get('category') || undefined
  const reason = params.get('reason') || undefined
  const query = params.get('q') || ''
  const page = Number(params.get('page') || 1)

  const [items, setItems] = useState<RejectedItem[]>([])
  const [total, setTotal] = useState(0)
  /* The unfiltered count, for «همه». `total` is the count for the current
     filter. */
  const [allTotal, setAllTotal] = useState(0)
  const [byReason, setByReason] = useState<Record<string, number>>({})
  /* The two bucket counts, global (not narrowed by the current filter), so the
     always-present category chips can show the same split the dashboard does. */
  const [categories, setCategories] = useState<{ set_aside?: number; processing_error?: number }>({})
  const [loading, setLoading] = useState(true)
  const [search, setSearch] = useState(query)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [retrying, setRetrying] = useState<Set<string>>(new Set())
  const [pendingDelete, setPendingDelete] = useState<RejectedItem[] | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [refresh, setRefresh] = useState(0)

  /* One place that writes the URL, so a change always resets to the first page
     unless it is itself a page change. */
  const patch = useCallback((next: Record<string, string | undefined>) => {
    const sp = new URLSearchParams()
    const merged: Record<string, string | undefined> = {
      category, reason, q: query || undefined, page: '1', ...next,
    }
    Object.entries(merged).forEach(([k, v]) => { if (v) sp.set(k, v) })
    setParams(sp)
  }, [category, reason, query, setParams])

  const load = useCallback(() => {
    setLoading(true)
    setSelected(new Set())
    systemApi.rejected(page, PAGE_SIZE, {
      reason, category: category as Category | undefined, q: query,
    })
      .then(r => {
        setItems(r.data.items); setTotal(r.data.total); setByReason(r.data.by_reason)
        if (r.data.categories) setCategories(r.data.categories)
        if (!reason && !category && !query) setAllTotal(r.data.total)
      })
      .catch(() => toast.error('دریافت فهرست ناموفق بود'))
      .finally(() => setLoading(false))
  }, [page, reason, category, query, refresh])

  useEffect(() => { load() }, [load])

  useEffect(() => { setSearch(query) }, [query])

  /* Search as you type, by uploaded file name: a short pause after the last
     keystroke runs the query. Enter submits at once. */
  useEffect(() => {
    const trimmed = search.trim()
    if (trimmed === query) return
    const timer = setTimeout(() => patch({ q: trimmed || undefined }), 300)
    return () => clearTimeout(timer)
  }, [search, query, patch])

  const sum = (keys: readonly string[]) => keys.reduce((s, k) => s + (byReason[k] ?? 0), 0)

  /* One filter at a time: a category, or the one reason offered beside them. */
  const categoryCount = (key: Category) =>
    key === 'title_block' ? sum(REASON_GROUPS.title_block)
      : key === 'unreadable' ? sum(REASON_GROUPS.unreadable)
        : categories[key]
  const showAll = () => patch({ category: undefined, reason: undefined })
  const showCategory = (key: Category) =>
    patch({ category: category === key ? undefined : key, reason: undefined })

  /* Several sheets at once; failures are counted, not dropped. */
  const retryMany = async (targets: RejectedItem[]) => {
    if (!targets.length) return
    setRetrying(new Set(targets.map(t => t.uuid)))
    const results = await Promise.allSettled(targets.map(t => documentsApi.retryRevision(t.uuid)))
    const failed = results.filter(r => r.status === 'rejected').length
    if (failed) toast.error(`ارسال مجدد ${fa(failed)} سند ناموفق بود`)
    else toast.success(targets.length === 1
      ? 'سند دوباره در صف پردازش قرار گرفت'
      : `${fa(targets.length)} سند دوباره در صف پردازش قرار گرفتند`)
    setRetrying(new Set())
    setSelected(new Set())
    if (targets.length >= items.length && page > 1) patch({ page: String(page - 1) })
    else setRefresh(n => n + 1)
  }

  /* Permanent deletion: the image in MinIO, the database rows, the review and
     edit logs' link to it — all removed (see the API's delete_revision). */
  const deleteMany = async (targets: RejectedItem[]) => {
    if (!targets.length) return
    setDeleting(true)
    const results = await Promise.allSettled(targets.map(t => documentsApi.removeRevision(t.uuid)))
    const failed = results.filter(r => r.status === 'rejected').length
    if (failed) toast.error(`حذف ${fa(failed)} سند ناموفق بود`)
    else toast.success(targets.length === 1
      ? 'سند و فایل آن حذف شد'
      : `${fa(targets.length)} سند و فایل‌های آن‌ها حذف شدند`)
    setDeleting(false)
    setPendingDelete(null)
    setSelected(new Set())
    if (targets.length >= items.length && page > 1) patch({ page: String(page - 1) })
    else setRefresh(n => n + 1)
  }

  const allChecked = items.length > 0 && items.every(i => selected.has(i.uuid))
  const someChecked = items.some(i => selected.has(i.uuid))
  const chosen = items.filter(i => selected.has(i.uuid))

  /* The per-file page: the item travels in the navigation so the page has it at
     once; a direct link re-fetches the list and finds it. The list's own address
     goes with it, so the page's back button returns to this page of the list,
     where the row is brought back into view. */
  const remember = useReturnToItem('rejected', !loading && items.length > 0)
  const openItem = (item: RejectedItem) => {
    remember(item.uuid)
    navigate(`/rejected/${item.uuid}`, { state: { item, from: location.pathname + location.search } })
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <PageHeader
        title="اسناد کنارگذاشته‌شده"
        subtitle="اسنادی که سامانه ترجیح داده به‌جای حدس‌زدن، کنار بگذارد"
        actions={items.length > 0 && isAdmin && (
          <>
            {chosen.length > 0 && (
              <Button variant="destructive" size="lg" onClick={() => setPendingDelete(chosen)}>
                <Trash2 /> حذف انتخاب‌شده‌ها ({fa(chosen.length)})
              </Button>
            )}
            <Button variant="outline" size="lg" onClick={() => retryMany(items)}>پردازش مجدد این صفحه</Button>
            <Button size="lg" disabled={!chosen.length} onClick={() => retryMany(chosen)}>
              پردازش مجدد انتخاب‌شده‌ها ({fa(chosen.length)})
            </Button>
          </>
        )}
      />

      <AlertDialog open={pendingDelete !== null}
        onOpenChange={open => { if (!open && !deleting) setPendingDelete(null) }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>حذف دائمی سند</AlertDialogTitle>
            <AlertDialogDescription>
              {pendingDelete?.length === 1
                ? 'این سند و فایل تصویری آن در انبار و همه‌ی رکوردهای مرتبط برای همیشه حذف می‌شود.'
                : `${fa(pendingDelete?.length ?? 0)} سند و فایل‌های تصویری آن‌ها برای همیشه حذف می‌شوند.`}
              {' '}این عمل بازگشت‌پذیر نیست.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleting}>انصراف</AlertDialogCancel>
            <Button variant="destructive" disabled={deleting}
              onClick={() => pendingDelete && deleteMany(pendingDelete)}>
              {deleting && <Spinner />} حذف دائمی
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <div className="scrollport min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-[1400px] px-7 pt-6 pb-14">
          <div data-testid="rejected-summary" className="grid gap-4 sm:grid-cols-3 xl:grid-cols-5">
            <StatTile icon={TriangleAlert} tone="danger" label="همه" value={fa(allTotal)} />
            <StatTile icon={Inbox} tone="warning" label="مشکل کادر عنوان" value={fa(sum(REASON_GROUPS.title_block))}
              hint="پیدانشده، متناقض، ناخوانا" />
            <StatTile icon={ListFilter} tone="primary" label="شماره یا فیلد ناخوانا" value={fa(sum(REASON_GROUPS.unreadable))}
              hint="بازنگری، شماره قطعه، شرح، شماره نقشه" />
            <StatTile icon={Archive} tone="danger" label="کنار گذاشته شده‌ها" value={fa(categories.set_aside ?? 0)} />
            <StatTile icon={ServerCrash} tone="neutral" label="خطا در پردازش" value={fa(categories.processing_error ?? 0)} />
          </div>

          {/* ── Search by uploaded file name ──────────────────────────────── */}
          <div className="mt-5 rounded-xl border border-border bg-card p-4 shadow-xs">
            <div className="relative">
              <Search aria-hidden className="pointer-events-none absolute start-3.5 top-1/2 size-[18px] -translate-y-1/2 text-muted-foreground" />
              <input
                value={search}
                onChange={e => setSearch(e.target.value)}
                onKeyDown={e => { if (e.key === 'Enter') patch({ q: search.trim() || undefined }) }}
                placeholder="جست‌وجو بر اساس نام فایل بارگذاری‌شده…"
                aria-label="جست‌وجو بر اساس نام فایل"
                dir="rtl"
                className="h-11 w-full rounded-lg border border-input bg-card ps-11 pe-11 text-[14px] outline-none placeholder:text-muted-foreground hover:border-[var(--border-hover)] focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/20"
              />
              {!!search && (
                <button type="button" aria-label="پاک کردن"
                  onClick={() => { setSearch(''); patch({ q: undefined }) }}
                  className="absolute end-3 top-1/2 grid size-6 -translate-y-1/2 place-items-center rounded-md text-muted-foreground hover:text-foreground">
                  <X className="size-4" />
                </button>
              )}
            </div>
          </div>

          {/* ── Category filter: «همه», the two buckets, and «عدم وجود نقشه
              مهندسی (PDF)» - always shown, a zero count included ─────────── */}
          <div className="mt-4 flex flex-wrap items-center gap-2 rounded-xl border border-border bg-card px-4 py-3 shadow-xs"
            role="group" aria-label="دسته">
            <span className="text-[12.5px] text-muted-foreground">دسته:</span>
            <Chip active={!category && !reason} count={allTotal} onClick={showAll}>همه</Chip>
            {CATEGORIES.map(key => (
              <Chip key={key} active={category === key} count={categoryCount(key)}
                onClick={() => showCategory(key)}>{CATEGORY_LABEL[key]}</Chip>
            ))}
            <Chip active={reason === PDF_NO_DRAWING} count={byReason[PDF_NO_DRAWING] ?? 0}
              onClick={() => patch({ reason: reason === PDF_NO_DRAWING ? undefined : PDF_NO_DRAWING, category: undefined })}>
              {reasonLabel(PDF_NO_DRAWING)}
            </Chip>
          </div>


          {reason && REASONS[reason] && (
            <div className="mt-4 flex items-start gap-2.5 rounded-xl border border-info/25 bg-info-subtle px-4 py-3 text-[13px] text-info-text">
              <Info className="mt-0.5 size-4 shrink-0" />
              {REASONS[reason].hint}
            </div>
          )}

          <section className="mt-5 overflow-hidden rounded-xl border border-border bg-card shadow-xs">
            {loading ? (
              <div className="flex flex-col gap-3 p-5">{Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="h-12" />)}</div>
            ) : items.length === 0 ? (
              <Empty className="py-16">
                <EmptyHeader>
                  <EmptyMedia variant="icon">{query ? <Search /> : <CheckIcon />}</EmptyMedia>
                  <EmptyTitle>{query ? 'فایلی با این نام یافت نشد' : 'هیچ سندی کنار گذاشته نشده است'}</EmptyTitle>
                  <EmptyDescription>
                    {query ? 'نام فایل دیگری را امتحان کنید.' : 'هر سندی که وارد سامانه شده، خوانده و بایگانی شده است.'}
                  </EmptyDescription>
                </EmptyHeader>
              </Empty>
            ) : (
              <div className="list-scroll" dir="ltr">
                <table className="w-full text-[13px]">
                  <thead>
                    <tr className="bg-muted/50 text-[12px] text-muted-foreground">
                      {isAdmin && (
                        <th className="w-12 px-4 py-2.5">
                          <Checkbox aria-label="انتخاب همه"
                            checked={allChecked ? true : someChecked ? 'indeterminate' : false}
                            onCheckedChange={() => setSelected(allChecked ? new Set() : new Set(items.map(i => i.uuid)))} />
                        </th>
                      )}
                      <th className="px-3 py-2.5 text-start font-medium">Sheet</th>
                      <th className="px-3 py-2.5 text-start font-medium">Reason</th>
                      <th className="w-36 px-3 py-2.5 text-start font-medium">Uploaded by</th>
                      <th className="w-20 px-3 py-2.5 text-start font-medium">Attempts</th>
                      <th className="w-24 px-3 py-2.5 text-start font-medium">Last try</th>
                      <th className="w-48 px-4 py-2.5"><span className="sr-only">Actions</span></th>
                    </tr>
                  </thead>
                  <tbody className="stagger">
                    {items.map(item => (
                      <tr key={item.uuid} data-row data-return-id={item.uuid} onClick={() => openItem(item)}
                        className="cursor-pointer border-t border-border border-s-[3px] border-s-transparent transition-colors hover:border-s-primary hover:bg-accent/40">
                        {isAdmin && (
                          <td className="px-4 py-3" onClick={e => e.stopPropagation()}>
                            <Checkbox aria-label={item.source_filename || item.uuid} checked={selected.has(item.uuid)}
                              onCheckedChange={() => setSelected(prev => {
                                const next = new Set(prev)
                                if (next.has(item.uuid)) next.delete(item.uuid)
                                else next.add(item.uuid)
                                return next
                              })} />
                          </td>
                        )}
                        <td className="px-3 py-3">
                          <div className="flex items-center gap-3">
                            <span className={cn(
                              'grid h-10 w-12 shrink-0 place-items-center rounded-md border',
                              isPdf(item.source_format)
                                ? 'border-danger/30 bg-danger-subtle text-danger-text'
                                : 'border-border bg-muted/40 text-muted-foreground',
                            )}>
                              {isPdf(item.source_format) ? <FileText className="size-4" /> : <FileImage className="size-4" />}
                            </span>
                            <span className="min-w-0">
                              <span className="flex items-center gap-2">
                                <DrawingNumber className="block max-w-[240px] truncate font-bold"
                                  title={item.source_path || item.source_filename || ''}>
                                  {plainNumber(item.display_number) || item.source_filename || '—'}
                                </DrawingNumber>
                                <Pill tone={FORMATS[item.source_format ?? 'image']?.tone ?? 'neutral'}>
                                  {formatLabel(item.source_format)}
                                </Pill>
                              </span>
                              <span className="block max-w-[240px] truncate text-[11.5px] text-muted-foreground">
                                {item.display_number && item.source_filename ? `${item.source_filename} · ` : ''}
                                {SOURCE_EN[item.source?.kind ?? 'upload'] ?? 'upload'}
                                {item.source?.label ? ` · ${item.source.label}` : ''}
                              </span>
                            </span>
                          </div>
                        </td>
                        <td className="max-w-0 px-3 py-3">
                          <span dir="rtl"><Pill tone="danger">{reasonLabel(item.dirty_reason)}</Pill></span>
                          <div className="mt-1 truncate text-[11.5px] text-muted-foreground" dir="auto"
                            title={item.dirty_detail || item.error_message || ''}>
                            {item.dirty_detail || item.error_message || (item.dirty_reason ? REASONS[item.dirty_reason]?.english : '') || '—'}
                          </div>
                        </td>
                        <td className="px-3 py-3 text-[12px] text-secondary-foreground">
                          {item.uploaded_by
                            ? <span dir="auto" className="block max-w-[140px] truncate">{item.uploaded_by}</span>
                            : <span className="text-muted-foreground">—</span>}
                        </td>
                        <td className="px-3 py-3 tabular-nums">{item.attempts ?? 1}</td>
                        <td className="px-3 py-3 text-[12px] text-muted-foreground">
                          {item.last_try_at ? <span dir="rtl">{faAgo(item.last_try_at)}</span> : '—'}
                        </td>
                        <td className="px-4 py-3" onClick={e => e.stopPropagation()}>
                          <div className="flex items-center justify-end gap-2" dir="rtl">
                            {isAdmin && (
                              <Button size="sm" variant="outline" disabled={retrying.has(item.uuid)}
                                onClick={() => retryMany([item])}>
                                {retrying.has(item.uuid) && <Spinner />} پردازش مجدد
                              </Button>
                            )}
                            {isAdmin && (
                              <Button size="icon-sm" variant="ghost" aria-label="حذف سند"
                                className="text-muted-foreground hover:text-destructive"
                                onClick={() => setPendingDelete([item])}>
                                <Trash2 />
                              </Button>
                            )}
                            <button type="button" onClick={() => openItem(item)}
                              className="text-[12.5px] text-muted-foreground hover:text-primary">باز کردن</button>
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {!loading && items.length > 0 && (
              <div className="border-t border-border px-5 py-3">
                <Pager total={total} page={page} perPage={PAGE_SIZE} onChange={p => patch({ page: String(p) })} alwaysShow />
              </div>
            )}
          </section>
        </div>
      </div>
    </div>
  )
}
