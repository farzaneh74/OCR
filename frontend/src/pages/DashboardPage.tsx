import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import {
  ArrowLeft, Archive, BadgeCheck, Bell, FileText, FolderClosed,
  ServerCrash, TriangleAlert,
} from 'lucide-react'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Skeleton } from '@/components/ui/skeleton'
import { Segmented, UserAvatar } from '@/components/controls'
import { Donut, Legend, LineChart } from '@/components/charts'
import { Panel } from '@/components/page'
import { Pill } from '@/components/pill'
import { StatTile, Delta } from '@/components/stat-tile'
import { DrawingNumber } from '@/components/drawing-number'
import { describeActivity } from '@/lib/activity'
import { fa, faAgo, faDuration, plainNumber, shortAgo } from '@/lib/format'
import { sheetState } from '@/lib/labels'
import { useIsAdmin } from '@/lib/roles'
import { cn } from '@/lib/utils'
import { documentsApi, systemApi } from '../services/api'
import type { DashboardData, DocumentListItem } from '../types'

/* ═══════════════════════════════════════════════════════════════════════════
   میز کار — the first page everyone sees.

   Four numbers with a week of history each, the processing trend, where the
   sheets stand and how long the queue will take, the latest documents, what
   needs a person, and what people have been doing. It refreshes itself while
   an import runs.
   ═══════════════════════════════════════════════════════════════════════════ */

const RANGES = [
  { value: '7', label: '۷ روز' },
  { value: '14', label: '۱۴ روز' },
  { value: '30', label: '۳۰ روز' },
] as const

/** A change as a percentage of what it was, or null when there is no base. */
const change = (now: number, before: number) =>
  before > 0 ? Math.round(((now - before) / before) * 100) : null

export default function DashboardPage() {
  const isAdmin = useIsAdmin()
  const [days, setDays] = useState<'7' | '14' | '30'>('14')
  const [data, setData] = useState<DashboardData | null>(null)
  const [recent, setRecent] = useState<DocumentListItem[]>([])
  const [loading, setLoading] = useState(true)
  // A failed load used to be swallowed, and the page then drew its zero state.
  // During an API outage that is the one thing guaranteed not to be true.
  const [failed, setFailed] = useState(false)

  const load = useCallback(() => {
    Promise.all([
      systemApi.dashboard(Number(days)),
      documentsApi.list({ page: 1, page_size: 8, sort: 'updated_at', order: 'desc' }),
    ])
      .then(([d, list]) => { setData(d.data); setRecent(list.data.items); setFailed(false) })
      .catch(() => setFailed(true))
      .finally(() => setLoading(false))
  }, [days])

  useEffect(() => {
    load()
    const timer = setInterval(load, 15_000)
    return () => clearInterval(timer)
  }, [load])

  const k = data?.kpis
  const totalChange = k ? change(k.documents_total, k.documents_week_ago) : null
  const reviewDelta = k ? k.needs_review_today - k.needs_review_yesterday : 0
  const status = data?.status
  const complete = status && status.total ? Math.round((status.ready / status.total) * 100) : 0
  // «نیازمند بررسی» and «هشداردارها» are ready sheets flagged for attention, so
  // split them out of the ready slice rather than counting them twice.
  const reviewCount = k?.needs_review ?? 0
  const warnCount = k?.has_warning ?? 0
  const cleanReady = status ? Math.max(0, status.ready - reviewCount - warnCount) : 0
  /* The trend leads with what came in: a day of uploads the pipeline set aside
     is not a day of nothing. Filed, held for review and set aside follow. */
  const uploaded = data ? (data.trend.uploaded ?? data.trend.processed) : []
  const average = data
    ? Math.round(uploaded.reduce((s, v) => s + v, 0) / Math.max(1, uploaded.length))
    : 0
  const peak = data && uploaded.some(v => v > 0) ? uploaded.indexOf(Math.max(...uploaded)) : undefined
  // A bare "2026-12-07" parses as UTC midnight; noon keeps it on its own date
  // in any timezone the browser is set to.
  const labels = data?.days.map(d => new Date(`${d}T12:00:00`).toLocaleDateString('fa-IR', { month: 'short', day: 'numeric' }))

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="scrollport min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-[1240px] px-7 pt-6 pb-14">
          {failed && (
            <Alert variant="destructive" className="fade-in mb-5">
              <AlertDescription>
                دریافت وضعیت سامانه ناموفق بود. اعداد زیر ممکن است قدیمی باشند؛ صفحه خودکار دوباره تلاش می‌کند.
              </AlertDescription>
            </Alert>
          )}

          {/* ── The six cards (warnings.xlsx taxonomy) — read-only totals ─── */}
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-6">
            <StatTile icon={FolderClosed} tone="primary" label="کل اسناد" loading={loading}
              value={fa(k?.documents_total ?? 0)} spark={data?.sparks.documents_total}
              hint={totalChange != null
                ? <><Delta value={totalChange}>{fa(Math.abs(totalChange))}٪</Delta>{' '}
                    <span className="text-muted-foreground">نسبت به هفته‌ی قبل</span></>
                : 'همه‌ی اسناد بارگذاری‌شده'} />
            <StatTile icon={TriangleAlert} tone="warning" label="نیازمند بررسی" loading={loading}
              value={fa(k?.needs_review ?? 0)} spark={data?.sparks.needs_review} sparkColor="var(--warning)"
              hint={reviewDelta !== 0
                ? <><Delta value={reviewDelta} good="down">{fa(Math.abs(reviewDelta))}</Delta>{' '}
                    <span className="text-muted-foreground">سند از دیروز</span></>
                : 'یک فیلد کلیدی خوانده نشد'} />
            <StatTile icon={Bell} tone="orange" label="هشداردارها" loading={loading}
              value={fa(k?.has_warning ?? 0)} sparkColor="var(--orange)"
              hint="هشدار روی فیلدهای غیرکلیدی" />
            <StatTile icon={Archive} tone="danger" label="کنار گذاشته شده" loading={loading}
              value={fa(k?.set_aside ?? 0)}
              hint="قابل ثبت در آرشیو نبود" />
            <StatTile icon={ServerCrash} tone="neutral" label="خطا در پردازش" loading={loading}
              value={fa(k?.processing_error ?? 0)}
              hint="خطای سرور یا خط پردازش" />
            <StatTile icon={BadgeCheck} tone="success" label="اسناد بازنگری نهایی" loading={loading}
              value={fa(k?.final_review ?? 0)}
              hint="ثبت‌شده و بدون نیاز به بررسی" />
          </div>

          {/* ── Trend and where the sheets stand ─────────────────────────── */}
          <div className="mt-5 grid gap-5 lg:grid-cols-[minmax(0,1fr)_380px]">
            <Panel title="روند پردازش" hint={`${fa(Number(days))} روز گذشته`}
              action={<Segmented size="sm" value={days} onChange={setDays} options={[...RANGES]} ariaLabel="بازه" />}
              bodyClassName="px-5 pb-4">
              {loading || !data ? <Skeleton className="h-[220px] w-full" /> : (
                <LineChart height={220} labels={labels} marker={peak} ariaLabel="روند پردازش"
                  format={v => fa(Math.round(v))}
                  series={[
                    { label: 'بارگذاری‌شده', values: uploaded, color: 'var(--primary)', fill: true },
                    { label: 'ثبت در آرشیو', values: data.trend.processed, color: 'var(--success)' },
                    { label: 'نیازمند بررسی', values: data.trend.needs_review, color: 'var(--orange)', dashed: true },
                    { label: 'کنارگذاشته / خطا', values: data.trend.rejected, color: 'var(--danger)', dashed: true },
                  ]} />
              )}
              <div className="mt-3 flex flex-wrap items-center gap-3">
                <Legend items={[
                  { label: 'بارگذاری‌شده', color: 'var(--primary)' },
                  { label: 'ثبت در آرشیو', color: 'var(--success)' },
                  { label: 'نیازمند بررسی', color: 'var(--orange)', dashed: true },
                  { label: 'کنارگذاشته / خطا', color: 'var(--danger)', dashed: true },
                ]} />
                <span className="ms-auto text-[12px] text-muted-foreground">
                  میانگین بارگذاری روزانه: <b className="text-foreground">{fa(average)} برگه</b>
                </span>
              </div>
            </Panel>

            <Panel title="وضعیت برگه‌ها" bodyClassName="px-5 pb-5">
              {loading || !status ? <Skeleton className="h-[220px] w-full" /> : (
                <>
                  <div className="flex items-center gap-5">
                    <Donut size={124} thickness={14} ariaLabel={`${fa(complete)}٪ تکمیل`} segments={[
                      { label: 'پردازش‌شده', value: cleanReady, color: 'var(--success)' },
                      { label: 'نیازمند بررسی', value: reviewCount, color: 'var(--warning)' },
                      { label: 'هشداردارها', value: warnCount, color: 'var(--orange)' },
                      { label: 'در انتظار', value: status.pending, color: 'var(--input)' },
                      { label: 'در حال پردازش', value: status.processing, color: 'var(--primary)' },
                      { label: 'کنار گذاشته شده', value: status.set_aside, color: 'var(--danger)' },
                      { label: 'خطا در پردازش', value: status.processing_error, color: 'var(--purple)' },
                    ]}>
                      <div>
                        <div className="text-[22px] font-bold">{fa(complete)}٪</div>
                        <div className="text-[11px] text-muted-foreground">تکمیل</div>
                      </div>
                    </Donut>
                    <ul className="m-0 flex flex-1 list-none flex-col gap-2.5 p-0 text-[12.5px]">
                      {([
                        ['پردازش‌شده', cleanReady, 'bg-success'],
                        ['نیازمند بررسی', reviewCount, 'bg-warning'],
                        ['هشداردارها', warnCount, 'bg-orange'],
                        ['در انتظار', status.pending, 'bg-input'],
                        ['در حال پردازش', status.processing, 'bg-primary'],
                        ['کنار گذاشته شده', status.set_aside, 'bg-danger'],
                        ['خطا در پردازش', status.processing_error, 'bg-purple'],
                      ] as const).map(([label, value, dot]) => (
                        <li key={label} className="flex items-center gap-2">
                          <span className={cn('size-2.5 rounded-[3px]', dot)} aria-hidden />
                          <span className="flex-1 text-secondary-foreground">{label}</span>
                          <span className="font-semibold tabular-nums">{fa(value)}</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                  {data && <QueueBox queue={data.queue} />}
                </>
              )}
            </Panel>
          </div>

          {/* ── Latest documents, and what needs a person ────────────────── */}
          <div className="mt-5 grid gap-5 lg:grid-cols-[minmax(0,1fr)_380px]">
            <Panel title="آخرین اسناد"
              action={<Link to="/browse" className="inline-flex items-center gap-1 text-[12.5px] font-medium text-primary hover:underline">
                همه‌ی اسناد <ArrowLeft className="size-3.5" /></Link>}>
              {loading ? (
                <div className="flex flex-col gap-3 px-5 pb-5">
                  {[0, 1, 2, 3].map(i => <Skeleton key={i} className="h-10 w-full" />)}
                </div>
              ) : recent.length === 0 ? (
                <div className="px-5 pb-8 pt-2 text-center text-[13px] text-muted-foreground">
                  هنوز سندی وارد سامانه نشده است.
                  {isAdmin && <> <Link to="/ingest" className="text-primary hover:underline">شروع ورود اسناد</Link></>}
                </div>
              ) : (
                <ul className="stagger m-0 list-none divide-y divide-border border-t border-border p-0" dir="ltr">
                  {recent.map(d => {
                    const state = sheetState(d)
                    /* Titled by the file the sheet was uploaded as, with the
                       drawing number the OCR read and its sheet beneath - the
                       way the archive lists it. */
                    const extracted = plainNumber(d.drawing_number_core || d.full_number)
                    const title = d.source_filename || extracted
                    return (
                      <li key={d.uuid}>
                        <Link to={`/documents/${d.uuid}`}
                          className="flex items-center gap-3.5 px-5 py-3 transition-colors hover:bg-muted/60">
                          <span className="grid size-9 shrink-0 place-items-center rounded-lg bg-accent text-primary">
                            <FileText className="size-4" />
                          </span>
                          <span className="min-w-0 flex-1">
                            <span title={title} className="block truncate text-start text-[13.5px] font-bold">{title}</span>
                            {d.source_filename && (
                              <span className="flex flex-wrap items-center gap-x-1.5 text-[12px] text-muted-foreground">
                                Drawing no. <DrawingNumber className="font-semibold text-secondary-foreground">{extracted}</DrawingNumber>
                                {d.sheet_number && <> · Sheet <DrawingNumber className="font-semibold text-secondary-foreground">{d.sheet_number}</DrawingNumber></>}
                              </span>
                            )}
                            <span className="block truncate text-[12px] text-muted-foreground" dir="auto">
                              {d.description || 'No title'}
                            </span>
                            {d.item_numbers && d.item_numbers.length > 0 && (
                              <span className="mt-0.5 block truncate text-[11px] text-muted-foreground" dir="auto">
                                آیتم‌ها: {d.item_numbers.join('، ')}
                              </span>
                            )}
                          </span>
                          <span dir="rtl"><Pill tone={state.tone}>{state.label}</Pill></span>
                          <span className="w-14 shrink-0 text-end text-[12px] text-muted-foreground">{shortAgo(d.updated_at)}</span>
                        </Link>
                      </li>
                    )
                  })}
                </ul>
              )}
            </Panel>

            <div className="flex flex-col gap-5">
              <Panel title="نیازمند توجه" bodyClassName="flex flex-col gap-2.5 px-5 pb-5">
                <AttentionCard tone="warning" count={k?.needs_review ?? 0} label="سند نیازمند بررسی"
                  to="/browse?attention=needs_review" />
                <AttentionCard tone="orange" count={k?.has_warning ?? 0} label="سند هشداردار"
                  to="/browse?attention=has_warning" />
                <AttentionCard tone="danger" count={k?.set_aside ?? 0} label="برگه کنارگذاشته‌شده"
                  to="/rejected?category=set_aside" />
                <AttentionCard tone="neutral" count={k?.processing_error ?? 0} label="خطا در پردازش"
                  to="/rejected?category=processing_error" />
              </Panel>

              <Panel title="فعالیت اخیر" bodyClassName="px-5 pb-4">
                {loading ? <Skeleton className="h-32 w-full" /> : !data?.activity.length ? (
                  <div className="pb-3 text-[12.5px] text-muted-foreground">هنوز فعالیتی ثبت نشده است.</div>
                ) : (
                  <ul className="m-0 flex list-none flex-col gap-4 p-0">
                    {data.activity.map((entry, i) => {
                      const line = describeActivity(entry)
                      return (
                        <li key={i} className="flex gap-3">
                          <UserAvatar name={line.who} size={32} />
                          <div className="min-w-0 flex-1 text-[12.5px] leading-6">
                            <span className="font-semibold">{line.who}</span>{' '}
                            <span className="text-secondary-foreground">{line.text}</span>{' '}
                            {line.target && (entry.document_uuid
                              ? <Link to={`/documents/${entry.document_uuid}`} className="hover:text-primary">
                                  <DrawingNumber className="font-semibold">{line.target}</DrawingNumber>
                                </Link>
                              : <DrawingNumber className="font-semibold">{line.target}</DrawingNumber>)}
                            <div className="text-[11.5px] text-muted-foreground">{faAgo(entry.created_at)}</div>
                          </div>
                        </li>
                      )
                    })}
                  </ul>
                )}
              </Panel>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}

/** The queue under the donut: how many sheets are waiting and when they will be
    through. Says so only when no processor is answering at all. */
function QueueBox({ queue }: { queue: DashboardData['queue'] }) {
  return (
    <div className="mt-5 rounded-xl bg-accent/50 px-4 py-3.5">
      <div className="flex flex-wrap items-center gap-2 text-[12.5px]">
        <span className={cn('size-2 rounded-full', queue.queued ? 'pulse-dot bg-primary' : 'bg-input')} />
        <span className="font-semibold">{fa(queue.queued)} برگه در صف</span>
        {queue.queued > 0 && queue.eta_seconds != null && (
          <span className="ms-auto text-[11.5px] text-muted-foreground">
            پایان حدود {faDuration(queue.eta_seconds)} دیگر
          </span>
        )}
      </div>
      {!queue.workers && !queue.capacity && (
        <div className="mt-2 text-[11.5px] text-muted-foreground">هیچ پردازشگری پاسخ نداد</div>
      )}
    </div>
  )
}

const ATTENTION_TONE = {
  warning: 'border-warning/30 bg-warning-subtle text-warning-text',
  orange: 'border-orange/30 bg-orange-subtle text-orange-text',
  danger: 'border-danger/25 bg-danger-subtle text-danger-text',
  neutral: 'border-border bg-muted/60 text-secondary-foreground',
} as const

function AttentionCard({ tone, count, label, to }: {
  tone: keyof typeof ATTENTION_TONE; count: number; label: string; to?: string
}) {
  const body = (
    <>
      <span className="text-[20px] font-bold tabular-nums">{fa(count)}</span>
      <span className="flex-1 text-[13px]">{label}</span>
      {to && <ArrowLeft className="size-4" />}
    </>
  )
  const cls = cn('flex items-center gap-3 rounded-xl border px-4 py-3.5',
    ATTENTION_TONE[tone], to && 'transition hover:shadow-sm')
  return to ? <Link to={to} className={cls}>{body}</Link> : <div className={cls}>{body}</div>
}
