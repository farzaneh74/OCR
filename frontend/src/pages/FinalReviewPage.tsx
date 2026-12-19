import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { BadgeCheck, FileText, Search, X } from 'lucide-react'
import { toast } from 'sonner'
import { documentsApi } from '../services/api'
import {
  Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle,
} from '@/components/ui/empty'
import { Skeleton } from '@/components/ui/skeleton'
import { PageHeader } from '@/components/page'
import { Pager } from '@/components/pager'
import { DrawingNumber } from '@/components/drawing-number'
import { Pill } from '@/components/pill'
import { FORMATS, formatLabel, isPdf } from '@/lib/labels'
import { fa, faAgo } from '@/lib/format'
import { cn } from '@/lib/utils'
import type { FinalReviewDocument, RevisionSummary } from '../types'

/* ═══════════════════════════════════════════════════════════════════════════
   اسناد بازنگری نهایی — the drawings that are done.

   A drawing lands here once its latest sheet is filed and it is neither waiting
   on a key-field review (نیازمند بررسی) nor set aside (کنار گذاشته شده). Each
   card shows the whole version history of a drawing number, newest first, with
   the latest revision — the one the database already records as the document's
   latest, i.e. its final revision — picked out in green. Everything lives in the
   URL, so a search is a shareable link.
   ═══════════════════════════════════════════════════════════════════════════ */

const PAGE_SIZE = 50

/** The first issue carries the empty revision code; name it so a chip is never
    blank. */
const revLabel = (code: string) => code || 'صدور اول'

export default function FinalReviewPage() {
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const query = params.get('q') || ''
  const page = Number(params.get('page') || 1)

  const [items, setItems] = useState<FinalReviewDocument[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [search, setSearch] = useState(query)

  /* One writer for the URL, so any change resets to the first page unless it is
     itself a page change. */
  const patch = useCallback((next: Record<string, string | undefined>) => {
    const sp = new URLSearchParams()
    const merged: Record<string, string | undefined> = { q: query || undefined, page: '1', ...next }
    Object.entries(merged).forEach(([k, v]) => { if (v) sp.set(k, v) })
    setParams(sp)
  }, [query, setParams])

  const load = useCallback(() => {
    setLoading(true)
    documentsApi.finalReview(page, PAGE_SIZE, query)
      .then(r => { setItems(r.data.items); setTotal(r.data.total) })
      .catch(() => toast.error('دریافت فهرست ناموفق بود'))
      .finally(() => setLoading(false))
  }, [page, query])

  useEffect(() => { load() }, [load])
  useEffect(() => { setSearch(query) }, [query])

  /* Search as you type, by drawing number or title: a short pause after the last
     keystroke runs the query. Enter submits at once. */
  useEffect(() => {
    const trimmed = search.trim()
    if (trimmed === query) return
    const timer = setTimeout(() => patch({ q: trimmed || undefined }), 300)
    return () => clearTimeout(timer)
  }, [search, query, patch])

  return (
    <div className="flex h-full min-h-0 flex-col">
      <PageHeader
        title="اسناد بازنگری نهایی"
        subtitle="نقشه‌هایی که نه نیازمند بررسی‌اند و نه کنار گذاشته شده؛ آخرین بازنگریِ هر نقشه به‌عنوان بازنگری نهایی ثبت شده است"
      />

      <div className="scrollport min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-[1100px] px-7 pt-6 pb-14">
          {/* ── Search by drawing number or title ─────────────────────────── */}
          <div className="rounded-xl border border-border bg-card p-4 shadow-xs">
            <div className="relative">
              <Search aria-hidden className="pointer-events-none absolute start-3.5 top-1/2 size-[18px] -translate-y-1/2 text-muted-foreground" />
              <input
                value={search}
                onChange={e => setSearch(e.target.value)}
                onKeyDown={e => { if (e.key === 'Enter') patch({ q: search.trim() || undefined }) }}
                placeholder="جست‌وجو بر اساس شماره نقشه یا شرح…"
                aria-label="جست‌وجو"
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

          <section className="mt-5">
            {loading ? (
              <div className="flex flex-col gap-3">
                {Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="h-24 rounded-xl" />)}
              </div>
            ) : items.length === 0 ? (
              <Empty className="py-16">
                <EmptyHeader>
                  <EmptyMedia variant="icon">{query ? <Search /> : <BadgeCheck />}</EmptyMedia>
                  <EmptyTitle>{query ? 'نقشه‌ای با این مشخصات یافت نشد' : 'هنوز نقشه‌ای برای بازنگری نهایی نیست'}</EmptyTitle>
                  <EmptyDescription>
                    {query ? 'عبارت دیگری را امتحان کنید.' : 'نقشه‌هایی که خوانده و بایگانی شده‌اند اینجا نمایش داده می‌شوند.'}
                  </EmptyDescription>
                </EmptyHeader>
              </Empty>
            ) : (
              <ul className="stagger m-0 flex list-none flex-col gap-3 p-0">
                {items.map(doc => (
                  <li key={doc.uuid}>
                    <div className="rounded-xl border border-border bg-card p-4 shadow-xs transition hover:border-[var(--border-hover)]">
                      <div className="flex items-start gap-3">
                        <span className="grid size-10 shrink-0 place-items-center rounded-lg bg-accent text-primary">
                          <FileText className="size-5" />
                        </span>
                        <div className="min-w-0 flex-1">
                          <Link to={`/documents/${doc.uuid}`} className="hover:text-primary">
                            <DrawingNumber className="block text-[15px] font-bold">
                              {doc.display_number || doc.full_number}
                            </DrawingNumber>
                          </Link>
                          <div className="truncate text-[12.5px] text-muted-foreground" dir="auto">
                            {doc.description || 'بدون عنوان'}
                          </div>
                        </div>
                        <div className="flex shrink-0 items-center gap-2">
                          {isPdf(doc.source_format) && (
                            <Pill tone={FORMATS.pdf.tone} dir="ltr">{formatLabel(doc.source_format)}</Pill>
                          )}
                          <span className="whitespace-nowrap text-[12px] text-muted-foreground">
                            {fa(doc.revision_count)} بازنگری
                          </span>
                        </div>
                      </div>

                      {/* The version history, newest first; the latest — the
                          recorded final revision — in green. */}
                      <div className="mt-3 flex flex-wrap gap-2" dir="ltr">
                        {doc.revisions.map(rev => (
                          <RevisionBadge key={rev.uuid} rev={rev}
                            onOpen={() => navigate(
                              `/documents/${doc.uuid}?revision=${encodeURIComponent(rev.revision_code)}`)} />
                        ))}
                      </div>
                    </div>
                  </li>
                ))}
              </ul>
            )}
            {!loading && items.length > 0 && (
              <div className="mt-4">
                <Pager total={total} page={page} perPage={PAGE_SIZE}
                  onChange={p => patch({ page: String(p) })} alwaysShow />
              </div>
            )}
          </section>
        </div>
      </div>
    </div>
  )
}

/** One revision in a drawing's history. The latest is the final revision: green,
    bold, and marked «نهایی». */
function RevisionBadge({ rev, onOpen }: { rev: RevisionSummary; onOpen: () => void }) {
  return (
    <button type="button" onClick={onOpen} title={rev.source_filename || ''}
      className={cn('inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-[12px] transition',
        rev.is_latest
          ? 'border-success/40 bg-success-subtle font-bold text-success-text'
          : 'border-border bg-muted/40 text-secondary-foreground hover:border-[var(--border-hover)]')}>
      <span className="font-mono">{revLabel(rev.revision_code)}</span>
      {rev.is_latest && (
        <>
          <BadgeCheck className="size-3.5" aria-hidden />
          <span>نهایی</span>
        </>
      )}
      {isPdf(rev.source_format) && (
        <span className="rounded bg-danger-subtle px-1 text-[10px] font-bold text-danger-text">PDF</span>
      )}
      <span className="text-[11px] opacity-70">{faAgo(rev.created_at)}</span>
    </button>
  )
}
