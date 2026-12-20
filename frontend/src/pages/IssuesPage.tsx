import { useCallback, useEffect, useState } from 'react'
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import {
  CheckIcon, FileImage, Layers, OctagonAlert, Search, ShieldAlert, TriangleAlert,
} from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import { toast } from 'sonner'
import { systemApi } from '../services/api'
import { Page, PageHeader, Panel } from '@/components/page'
import { Pager } from '@/components/pager'
import { StatTile } from '@/components/stat-tile'
import { Pill } from '@/components/pill'
import { DrawingNumber } from '@/components/drawing-number'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import {
  Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle,
} from '@/components/ui/empty'
import { faAgo, plainNumber } from '@/lib/format'
import { REASONS, reasonLabel } from '@/lib/labels'
import { warningLabel, warningTitle } from '@/lib/warnings'
import { useReturnToItem } from '../hooks/useReturnToItem'
import type { IssueItem } from '../types'

/* ═══════════════════════════════════════════════════════════════════════════
   وضعیت و هشدارها — every sheet carrying a pipeline log, reported by the log
   itself rather than the broad cards. Each distinct log — an open warning code
   (filename_mismatch, item_number_off_format, …) or a processing-error reason —
   is its own filterable category with a count. Each row still shows the scan's
   log in words and opens the sheet's full pipeline log.

   The filter, the search and the page live in the URL, so coming back from a
   sheet lands on the same page of the report, with that sheet's row in view.
   ═══════════════════════════════════════════════════════════════════════════ */

const PAGE_SIZE = 50

type Category = IssueItem['category']

type CatMeta = { label: string; tone: 'warning' | 'danger' | 'info'; Icon: LucideIcon }

const CATEGORY: Record<Category, CatMeta> = {
  needs_review: { label: 'نیازمند بررسی', tone: 'info', Icon: ShieldAlert },
  has_warning: { label: 'هشداردار', tone: 'warning', Icon: TriangleAlert },
  processing_error: { label: 'خطا در پردازش', tone: 'danger', Icon: OctagonAlert },
}

/* Never let an unknown or missing category (e.g. an older API that doesn't yet
   send one) crash the whole page — fall back to the neutral warning look. */
const catMeta = (c: Category | string | null | undefined): CatMeta =>
  (c && CATEGORY[c as Category]) || CATEGORY.has_warning

/* A log code's name: a processing-error reason has a Persian label, a warning
   code an English short label; the synthetic code is the error bucket. */
const logLabel = (code: string): string =>
  code === 'processing_error' ? 'خطا در پردازش'
    : REASONS[code]?.label ?? warningLabel(code)

export default function IssuesPage() {
  const navigate = useNavigate()
  const location = useLocation()
  const [params, setParams] = useSearchParams()
  const code = params.get('code') || undefined
  const search = params.get('q') || ''
  const page = Number(params.get('page') || 1)

  const [items, setItems] = useState<IssueItem[]>([])
  const [total, setTotal] = useState(0)
  const [allCount, setAllCount] = useState(0)
  const [facet, setFacet] = useState<{ code: string; count: number; category: Category }[]>([])
  const [q, setQ] = useState(search)
  const [loading, setLoading] = useState(true)

  /* One writer for the URL: any change goes back to the first page unless it is
     itself a page change. */
  const patch = useCallback((next: Record<string, string | undefined>) => {
    const sp = new URLSearchParams()
    const merged: Record<string, string | undefined> = { code, q: search || undefined, page: '1', ...next }
    Object.entries(merged).forEach(([k, v]) => { if (v) sp.set(k, v) })
    setParams(sp)
  }, [code, search, setParams])

  useEffect(() => { setQ(search) }, [search])

  /* Search as you type: a short pause after the last keystroke runs it. */
  useEffect(() => {
    const trimmed = q.trim()
    if (trimmed === search) return
    const timer = setTimeout(() => patch({ q: trimmed || undefined }), 350)
    return () => clearTimeout(timer)
  }, [q, search, patch])

  const load = useCallback(() => {
    setLoading(true)
    systemApi.issues({ page, page_size: PAGE_SIZE, code, q: search || undefined })
      .then(r => {
        const d = r.data
        setItems(d.items ?? []); setTotal(d.total ?? 0)
        setAllCount(d.all_count ?? 0); setFacet(d.codes ?? [])
      })
      .catch(() => toast.error('دریافت فهرست ناموفق بود'))
      .finally(() => setLoading(false))
  }, [page, code, search])

  useEffect(() => { load() }, [load])

  const pick = (c: string | undefined) => patch({ code: c })

  /* The row opens the sheet's pipeline log — the scan beside everything the
     pipeline recorded in the database — not the extracted-parameters page. The
     item travels in the navigation so the page has it at once, and the report's
     own address with it, so the page's back button returns here. */
  const remember = useReturnToItem('issues', !loading && items.length > 0)
  const openItem = (item: IssueItem) => {
    remember(item.uuid)
    navigate(`/issues/${item.uuid}`, { state: { item, from: location.pathname + location.search } })
  }

  /* The pipeline's log for a row: each open warning in words, and for a failed
     run the error text or the reason. */
  const logLines = (item: IssueItem): string[] => {
    const lines = item.warnings.map(w => warningTitle(w))
    if (item.category === 'processing_error') {
      const err = item.error_message || item.dirty_detail || reasonLabel(item.dirty_reason)
      if (err) lines.unshift(err)
    }
    return lines.length ? lines : ['—']
  }

  return (
    <Page
      header={
        <PageHeader
          title="وضعیت و هشدارهای اسناد"
          subtitle="گزارش اسناد بر اساس نوع هشدار یا خطای ثبت‌شده در پردازش؛ هر نوع لاگ یک دستهٔ جداگانه است"
        />
      }
      maxWidth="max-w-[1400px]"
    >
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4" role="group" aria-label="نوع لاگ">
        <StatTile
          icon={Layers} tone="primary" label="همهٔ اسناد دارای لاگ" value={allCount}
          loading={loading} active={!code} onClick={() => pick(undefined)}
        />
        {facet.map(({ code: c, count, category }) => {
          const m = catMeta(category)
          return (
            <StatTile
              key={c} icon={m.Icon} tone={m.tone}
              label={logLabel(c)} value={count} hint={m.label}
              loading={loading} active={code === c} onClick={() => pick(c)}
            />
          )
        })}
      </div>

      <div className="mt-5 flex items-center justify-start">
        <div className="relative">
          <Search className="pointer-events-none absolute inset-y-0 end-3 my-auto size-4 text-muted-foreground" />
          <Input value={q} onChange={e => setQ(e.target.value)}
            placeholder="جست‌وجوی نام فایل" aria-label="جست‌وجوی اسناد"
            className="h-9 w-56 max-w-full pe-9 text-[13px]" />
        </div>
      </div>

      <Panel className="mt-3">
        {loading ? (
          <div className="flex flex-col gap-3 p-5">
            {Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="h-12" />)}
          </div>
        ) : items.length === 0 ? (
          <Empty className="py-16">
            <EmptyHeader>
              <EmptyMedia variant="icon"><CheckIcon /></EmptyMedia>
              <EmptyTitle>موردی برای نمایش نیست</EmptyTitle>
              <EmptyDescription>
                {search || code ? 'با این فیلترها سندی یافت نشد.' : 'هیچ سندی هشدار یا خطای بازی ندارد.'}
              </EmptyDescription>
            </EmptyHeader>
          </Empty>
        ) : (
          <div className="list-scroll" dir="ltr">
            <table className="w-full text-[13px]">
              <thead>
                <tr className="bg-muted/50 text-[12px] text-muted-foreground">
                  <th className="px-3 py-2.5 text-start font-medium">Sheet</th>
                  <th className="w-32 px-3 py-2.5 text-start font-medium">Category</th>
                  <th className="px-3 py-2.5 text-start font-medium">System log</th>
                  <th className="w-24 px-3 py-2.5 text-start font-medium">When</th>
                </tr>
              </thead>
              <tbody className="stagger">
                {items.map(item => (
                  <tr key={item.uuid} data-row data-return-id={item.uuid} onClick={() => openItem(item)}
                    className="cursor-pointer border-t border-border border-s-[3px] border-s-transparent transition-colors hover:border-s-primary hover:bg-accent/40 align-top">
                    <td className="px-3 py-3">
                      <div className="flex items-center gap-3">
                        <span className="grid h-10 w-12 shrink-0 place-items-center rounded-md border border-border bg-muted/40 text-muted-foreground">
                          <FileImage className="size-4" />
                        </span>
                        <span className="min-w-0">
                          <DrawingNumber className="block max-w-[220px] truncate font-bold"
                            title={plainNumber(item.document_number) || item.source_filename || ''}>
                            {plainNumber(item.display_number || item.document_number) || item.source_filename || '—'}
                          </DrawingNumber>
                          <span className="block max-w-[220px] truncate text-[11.5px] text-muted-foreground">
                            {item.source_filename || '—'}
                          </span>
                        </span>
                      </div>
                    </td>
                    <td className="px-3 py-3">
                      <span dir="rtl"><Pill tone={catMeta(item.category).tone}>{catMeta(item.category).label}</Pill></span>
                    </td>
                    <td className="max-w-0 px-3 py-3" dir="rtl">
                      <ul className="m-0 flex list-none flex-col gap-1 p-0">
                        {logLines(item).map((line, i) => (
                          <li key={i} className="truncate text-[12px] text-secondary-foreground" title={line}>
                            {line}
                          </li>
                        ))}
                      </ul>
                    </td>
                    <td className="px-3 py-3 text-[12px] text-muted-foreground">
                      <span dir="rtl">{faAgo(item.processed_at || item.created_at)}</span>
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
      </Panel>
    </Page>
  )
}
