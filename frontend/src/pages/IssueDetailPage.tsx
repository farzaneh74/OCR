import { useCallback, useEffect, useState } from 'react'
import { useLocation, useNavigate, useParams } from 'react-router-dom'
import { ArrowRight, CircleAlert, FileText, RotateCcw } from 'lucide-react'
import { toast } from 'sonner'
import { documentsApi, systemApi } from '../services/api'
import { useIsAdmin } from '@/lib/roles'
import { Button } from '@/components/ui/button'
import {
  Empty, EmptyContent, EmptyHeader, EmptyMedia, EmptyTitle, EmptyDescription,
} from '@/components/ui/empty'
import { Skeleton } from '@/components/ui/skeleton'
import { Spinner } from '@/components/ui/spinner'
import { Pill, type Tone } from '@/components/pill'
import { DrawingNumber } from '@/components/drawing-number'
import DrawingViewer from '../components/DrawingViewer'
import { faAgo, plainNumber } from '@/lib/format'
import { REASONS, reasonLabel } from '@/lib/labels'
import { warningTitle } from '@/lib/warnings'
import { useBackToList } from '../hooks/useReturnToItem'
import type { IssueItem } from '../types'

/* ═══════════════════════════════════════════════════════════════════════════
   One sheet needing attention, on its own page — the pipeline's log as the
   database holds it, not the extracted-parameters editor.

   The scan fills the page in a viewer that pans, zooms and rotates, with every
   warning the pipeline recorded beside it (and, for a failed run, the reason
   and the error text). The same shape as the کنار گذاشته شده detail, for the
   other three attention cards.
   ═══════════════════════════════════════════════════════════════════════════ */

const CATEGORY: Record<IssueItem['category'], { label: string; tone: Tone }> = {
  needs_review: { label: 'نیازمند بررسی', tone: 'info' },
  has_warning: { label: 'هشداردار', tone: 'warning' },
  processing_error: { label: 'خطا در پردازش', tone: 'danger' },
}

export default function IssueDetailPage() {
  const { uuid = '' } = useParams()
  const navigate = useNavigate()
  const isAdmin = useIsAdmin()
  const location = useLocation()
  const passed = (location.state as { item?: IssueItem } | null)?.item
  const [item, setItem] = useState<IssueItem | null>(passed ?? null)
  const [loading, setLoading] = useState(!passed)
  const [busy, setBusy] = useState(false)
  // Back to the list on the page it was opened from, not its first page.
  const { back, leave } = useBackToList('/issues')

  useEffect(() => {
    if (passed && passed.uuid === uuid) { setItem(passed); return }
    // A direct link carries no item; find it by re-reading the worklist.
    setLoading(true)
    systemApi.issues({ page: 1, page_size: 500 })
      .then(r => setItem(r.data.items.find(i => i.uuid === uuid) ?? null))
      .catch(() => setItem(null))
      .finally(() => setLoading(false))
  }, [uuid, passed])

  const retry = useCallback(async () => {
    if (!item) return
    setBusy(true)
    try {
      await documentsApi.retryRevision(item.uuid)
      toast.success('سند دوباره در صف پردازش قرار گرفت')
      leave()
    } catch {
      toast.error('ارسال مجدد ناموفق بود')
    } finally {
      setBusy(false)
    }
  }, [item, leave])

  if (loading) {
    return (
      <div className="flex h-full flex-col">
        <div className="flex h-16 items-center gap-3 border-b border-border bg-card px-6">
          <Skeleton className="size-8 rounded-md" /><Skeleton className="h-4 w-56" />
        </div>
        <Skeleton className="m-6 flex-1 rounded-xl" />
      </div>
    )
  }

  if (!item) {
    return (
      <Empty className="h-full">
        <EmptyHeader>
          <EmptyMedia variant="icon"><CircleAlert /></EmptyMedia>
          <EmptyTitle>این سند یافت نشد</EmptyTitle>
          <EmptyDescription>ممکن است پردازش دوباره‌اش موفق بوده و دیگر در این فهرست نباشد.</EmptyDescription>
        </EmptyHeader>
        <EmptyContent>
          <Button variant="outline" onClick={back}>بازگشت به فهرست</Button>
        </EmptyContent>
      </Empty>
    )
  }

  const cat = CATEGORY[item.category]
  const isError = item.category === 'processing_error'
  const errorText = item.dirty_detail || item.error_message

  return (
    <div className="flex h-full min-h-0 flex-col">
      <header className="flex shrink-0 flex-wrap items-center gap-x-4 gap-y-2 border-b border-border bg-card px-6 py-3">
        <Button variant="ghost" size="icon" aria-label="بازگشت" onClick={back}>
          <ArrowRight />
        </Button>
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span dir="ltr" title={item.source_filename ?? undefined} className="code truncate text-[17px] font-bold">
              {item.source_filename || plainNumber(item.display_number || item.document_number) || '—'}
            </span>
            <Pill tone={cat.tone}>{cat.label}</Pill>
          </div>
          <div className="truncate text-[12px] text-muted-foreground">
            شماره نقشه{' '}
            <DrawingNumber className="font-semibold text-foreground">
              {plainNumber(item.document_number || item.display_number) || '—'}
            </DrawingNumber>
          </div>
        </div>
        <div className="ms-auto flex items-center gap-2">
          {item.document_uuid && (
            <Button variant="outline" size="lg" onClick={() => navigate(`/documents/${item.document_uuid}`)}>
              <FileText /> مشاهده سند
            </Button>
          )}
          {isError && isAdmin && (
            <Button size="lg" onClick={retry} disabled={busy}>
              {busy ? <Spinner /> : <RotateCcw />} پردازش مجدد
            </Button>
          )}
        </div>
      </header>

      <div className="min-h-0 flex-1 overflow-hidden bg-background">
        <div className="mx-auto grid h-full max-w-[1400px] grid-rows-[auto_minmax(0,1fr)] gap-4 px-6 py-5 lg:grid-rows-1 lg:grid-cols-[minmax(0,1fr)_360px]">
          {/* The scan, in a viewer that pans, zooms and rotates. */}
          <div className="min-h-[320px] overflow-hidden rounded-xl border border-border bg-card shadow-xs">
            {item.image_url
              ? <DrawingViewer src={item.image_url} alt={item.source_filename || ''} />
              : <div className="grid h-full place-items-center text-[13px] text-muted-foreground">تصویری ذخیره نشده است</div>}
          </div>

          {/* The pipeline's log, as the database holds it. */}
          <aside className="flex flex-col gap-4 overflow-y-auto">
            {isError && (
              <section className="rounded-xl border border-danger/25 bg-card p-4 shadow-xs">
                <div className="mb-2 flex items-center gap-2 text-[13px] font-bold text-danger-text">
                  <CircleAlert className="size-4" /> دلیل خطا
                </div>
                <div className="text-[13px] font-semibold">{reasonLabel(item.dirty_reason)}</div>
                {item.dirty_reason && REASONS[item.dirty_reason] && (
                  <p className="m-0 mt-1.5 text-[12.5px] text-muted-foreground">{REASONS[item.dirty_reason].hint}</p>
                )}
                {errorText && (
                  <p dir="ltr" className="m-0 mt-2.5 rounded-lg bg-muted/60 p-2.5 text-start font-mono text-[11px] break-words text-muted-foreground">
                    {errorText}
                  </p>
                )}
              </section>
            )}

            <section className="rounded-xl border border-border bg-card p-4 shadow-xs">
              <div className="mb-2.5 flex items-center gap-2 text-[13px] font-bold">
                گزارش پردازش
              </div>
              {item.warnings.length === 0 ? (
                <p className="m-0 text-[12.5px] text-muted-foreground">
                  {isError ? 'هشداری ثبت نشده است؛ متن خطا در بالا آمده است.' : 'هشداری ثبت نشده است.'}
                </p>
              ) : (
                <ol className="m-0 flex list-none flex-col gap-2.5 p-0">
                  {item.warnings.map(w => (
                    <li key={w.id} className="flex flex-col gap-1 border-s-2 border-border ps-2.5">
                      <div className="flex items-center gap-2">
                        <Pill tone={w.severity === 'info' ? 'info' : 'warning'}>
                          {w.severity === 'info' ? 'اطلاع' : 'هشدار'}
                        </Pill>
                        <span className="text-[11px] text-muted-foreground">{w.code}</span>
                      </div>
                      <p dir="ltr" className="m-0 text-start text-[12.5px] leading-5">{warningTitle(w)}</p>
                    </li>
                  ))}
                </ol>
              )}
            </section>

            <section className="rounded-xl border border-border bg-card p-4 text-[12.5px] shadow-xs">
              <dl className="m-0 grid grid-cols-[auto_1fr] gap-x-4 gap-y-2">
                <dt className="text-muted-foreground">وضعیت</dt>
                <dd dir="ltr" className="m-0 text-start font-medium">{item.status}</dd>
                <dt className="text-muted-foreground">آخرین پردازش</dt>
                <dd className="m-0 font-medium">{faAgo(item.processed_at || item.created_at)}</dd>
              </dl>
            </section>
          </aside>
        </div>
      </div>
    </div>
  )
}
