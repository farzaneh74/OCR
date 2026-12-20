import { useCallback, useEffect, useState } from 'react'
import { useLocation, useParams } from 'react-router-dom'
import { ArrowRight, CircleAlert, RotateCcw } from 'lucide-react'
import { toast } from 'sonner'
import { documentsApi, systemApi } from '../services/api'
import { useIsAdmin } from '@/lib/roles'
import { Button } from '@/components/ui/button'
import {
  Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle,
} from '@/components/ui/empty'
import { Skeleton } from '@/components/ui/skeleton'
import { Spinner } from '@/components/ui/spinner'
import { Pill } from '@/components/pill'
import { DrawingNumber } from '@/components/drawing-number'
import DrawingViewer from '../components/DrawingViewer'
import { fa, faAgo, plainNumber } from '@/lib/format'
import { REASONS, reasonLabel } from '@/lib/labels'
import { useBackToList } from '../hooks/useReturnToItem'
import type { RejectedItem } from '../types'

/* ═══════════════════════════════════════════════════════════════════════════
   One set-aside sheet, on its own page.

   The scan fills the page in a viewer that pans, zooms and rotates — the usual
   reason a sheet is here is that it needs a closer look — with the reason and
   the pipeline's message beside it, and a one-click re-run.

   The item travels in the navigation from the worklist; opened by a bookmarked
   or shared link it is found again by re-reading the worklist.
   ═══════════════════════════════════════════════════════════════════════════ */

export default function RejectedDetailPage() {
  const { uuid = '' } = useParams()
  const isAdmin = useIsAdmin()
  const location = useLocation()
  const passed = (location.state as { item?: RejectedItem } | null)?.item
  const [item, setItem] = useState<RejectedItem | null>(passed ?? null)
  const [loading, setLoading] = useState(!passed)
  const [busy, setBusy] = useState(false)
  // Back to the list on the page it was opened from, not its first page.
  const { back, leave } = useBackToList('/rejected')

  useEffect(() => {
    if (passed && passed.uuid === uuid) { setItem(passed); return }
    // A direct link carries no item; find it by re-reading the worklist.
    setLoading(true)
    systemApi.rejected(1, 500)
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
          <EmptyDescription>ممکن است پردازش دوباره‌اش موفق بوده و دیگر کنار گذاشته نشده باشد.</EmptyDescription>
        </EmptyHeader>
        <EmptyContent>
          <Button variant="outline" onClick={back}>بازگشت به فهرست</Button>
        </EmptyContent>
      </Empty>
    )
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <header className="flex shrink-0 flex-wrap items-center gap-x-4 gap-y-2 border-b border-border bg-card px-6 py-3">
        <Button variant="ghost" size="icon" aria-label="بازگشت" onClick={back}>
          <ArrowRight />
        </Button>
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span dir="ltr" title={item.source_filename ?? undefined} className="code truncate text-[17px] font-bold">
              {item.source_filename || plainNumber(item.display_number) || '—'}
            </span>
            <Pill tone="danger">{reasonLabel(item.dirty_reason)}</Pill>
          </div>
          {item.source_filename && plainNumber(item.display_number) && (
            <div className="text-[12px] text-muted-foreground">
              شماره نقشه <DrawingNumber className="font-semibold text-foreground">{plainNumber(item.display_number)}</DrawingNumber>
            </div>
          )}
          <div className="text-[12px] text-muted-foreground">
            {fa(item.attempts ?? 1)} تلاش{item.last_try_at ? ` · آخرین تلاش ${faAgo(item.last_try_at)}` : ''}
          </div>
        </div>
        {isAdmin && (
          <Button size="lg" className="ms-auto" onClick={retry} disabled={busy}>
            {busy ? <Spinner /> : <RotateCcw />} پردازش مجدد
          </Button>
        )}
      </header>

      <div className="min-h-0 flex-1 overflow-hidden bg-background">
        <div className="mx-auto grid h-full max-w-[1400px] grid-rows-[auto_minmax(0,1fr)] gap-4 px-6 py-5 lg:grid-rows-1 lg:grid-cols-[minmax(0,1fr)_320px]">
          {/* The scan, in a viewer that pans, zooms and rotates. */}
          <div className="min-h-[320px] overflow-hidden rounded-xl border border-border bg-card shadow-xs">
            {item.image_url
              ? <DrawingViewer src={item.image_url} alt={item.source_filename || ''} />
              : <div className="grid h-full place-items-center text-[13px] text-muted-foreground">تصویری ذخیره نشده است</div>}
          </div>

          {/* Why it was set aside. */}
          <aside className="flex flex-col gap-4 overflow-y-auto">
            <section className="rounded-xl border border-danger/25 bg-card p-4 shadow-xs">
              <div className="mb-2 flex items-center gap-2 text-[13px] font-bold text-danger-text">
                <CircleAlert className="size-4" /> دلیل کنارگذاشتن
              </div>
              <div className="text-[13px] font-semibold">{reasonLabel(item.dirty_reason)}</div>
              {item.dirty_reason && REASONS[item.dirty_reason] && (
                <p className="m-0 mt-1.5 text-[12.5px] text-muted-foreground">{REASONS[item.dirty_reason].hint}</p>
              )}
              {(item.dirty_detail || item.error_message) && (
                <p dir="ltr" className="m-0 mt-2.5 rounded-lg bg-muted/60 p-2.5 text-start font-mono text-[11px] break-words text-muted-foreground">
                  {item.dirty_detail || item.error_message}
                </p>
              )}
            </section>

            <section className="rounded-xl border border-border bg-card p-4 text-[12.5px] shadow-xs">
              <dl className="m-0 grid grid-cols-[auto_1fr] gap-x-4 gap-y-2">
                <dt className="text-muted-foreground">نام فایل</dt>
                <dd dir="ltr" className="m-0 truncate text-start font-medium" title={item.source_path || ''}>
                  {item.source_filename || '—'}
                </dd>
                <dt className="text-muted-foreground">بارگذاری توسط</dt>
                <dd dir="auto" className="m-0 truncate font-medium">{item.uploaded_by || '—'}</dd>
                <dt className="text-muted-foreground">تلاش‌ها</dt>
                <dd className="m-0 font-medium tabular-nums">{fa(item.attempts ?? 1)}</dd>
                {item.last_try_at && (
                  <>
                    <dt className="text-muted-foreground">آخرین تلاش</dt>
                    <dd className="m-0 font-medium">{faAgo(item.last_try_at)}</dd>
                  </>
                )}
              </dl>
            </section>
          </aside>
        </div>
      </div>
    </div>
  )
}
