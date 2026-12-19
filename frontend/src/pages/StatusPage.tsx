import { useCallback, useEffect, useState } from 'react'
import { CircleCheck, RefreshCw, TriangleAlert } from 'lucide-react'
import { toast } from 'sonner'
import { systemApi } from '../services/api'
import { fa, faAgo, faDuration } from '@/lib/format'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { Spinner } from '@/components/ui/spinner'
import { Page, PageHeader } from '@/components/page'
import { Pill } from '@/components/pill'
import { StatTile } from '@/components/stat-tile'
import { SERVICE_STATE } from '@/lib/labels'
import { cn } from '@/lib/utils'
import type { ServiceStatus, ServicesSummary, UptimeBucket } from '../types'

/* ═══════════════════════════════════════════════════════════════════════════
   وضعیت سرویس‌ها — is every service the archive depends on up, and has it been?

   The API checks each one once a minute (app/services/health.py); this page
   reads the result: the state now, one bar per day for 30 days and per hour
   for 24 - so "the OCR model dropped out at 3am" is visible the next morning.

   Status colours are the fixed status palette, never series colours, and each
   one travels with a word: the pill says the state, the legend names what each
   colour means, and every bar is read out in words on hover or focus.
   ═══════════════════════════════════════════════════════════════════════════ */

const REFRESH_MS = 30_000

const STATUS = {
  good: 'var(--success)',
  warning: 'var(--warning)',
  serious: 'var(--orange)',
  critical: 'var(--danger)',
} as const

const GROUPS = [
  { key: 'models', title: 'مدل‌های هوش مصنوعی' },
  { key: 'app', title: 'برنامه و پردازش' },
  { key: 'data', title: 'داده و صف' },
] as const

export const percent = (n: number) =>
  `${n.toLocaleString('fa-IR', { maximumFractionDigits: 2 })}٪`

const faDay = (iso: string) =>
  new Date(iso).toLocaleDateString('fa-IR', { month: 'long', day: 'numeric' })
const faClock = (iso: string) =>
  new Date(iso).toLocaleTimeString('fa-IR', { hour: '2-digit', minute: '2-digit' })

/** A bucket's colour: all up, mostly up, mostly down, all down - or no data. */
export function bucketColour(b: UptimeBucket): string {
  if (!b.checks) return 'var(--border)'
  const share = b.up / b.checks
  if (share === 1) return STATUS.good
  if (share >= 0.9) return STATUS.warning
  if (share > 0) return STATUS.serious
  return STATUS.critical
}

function bucketWords(b: UptimeBucket, when: string): string {
  if (!b.checks) return `${when}: بدون بررسی`
  return `${when}: ${percent(Math.round((10000 * b.up) / b.checks) / 100)} در دسترس (${fa(b.checks)} بررسی)`
}

export default function StatusPage() {
  const [summary, setSummary] = useState<ServicesSummary | null>(null)
  const [failed, setFailed] = useState(false)
  const [checking, setChecking] = useState(false)

  const load = useCallback(() => {
    systemApi.services()
      .then(r => { setSummary(r.data); setFailed(false) })
      .catch(() => setFailed(true))
  }, [])

  useEffect(() => {
    load()
    const timer = setInterval(load, REFRESH_MS)
    return () => clearInterval(timer)
  }, [load])

  const checkNow = async () => {
    setChecking(true)
    try {
      const r = await systemApi.checkServices()
      setSummary(r.data)
      setFailed(false)
    } catch {
      toast.error('بررسی سرویس‌ها ناموفق بود')
    } finally {
      setChecking(false)
    }
  }

  const services = summary?.services ?? []
  const down = services.filter(s => s.status === 'down')
  const up = services.filter(s => s.status === 'up').length

  return (
    <Page maxWidth="max-w-[1180px]" header={
      <PageHeader
        crumbs={[{ label: 'پایش' }]}
        title="وضعیت سرویس‌ها"
        subtitle={summary?.checked_at
          ? `آخرین بررسی: ${faClock(summary.checked_at)} · هر ${fa(Math.round(summary.interval_seconds / 60))} دقیقه`
          : 'مدل‌ها و پایگاه‌های داده‌ای که سامانه به آن‌ها وابسته است'}
        actions={
          <Button variant="outline" size="lg" onClick={checkNow} disabled={checking}>
            {checking ? <Spinner /> : <RefreshCw />} بررسی اکنون
          </Button>
        }
      />
    }>
      {failed && !summary && (
        <div role="alert" className="mb-5 flex items-center gap-2 rounded-xl bg-danger-subtle px-4 py-3 text-[13px] text-danger-text">
          <TriangleAlert className="size-4" /> دریافت وضعیت سرویس‌ها ناموفق بود
        </div>
      )}
      {!summary && !failed && <Skeleton className="h-24 w-full" />}

      {summary && (
        <div className="grid gap-4 md:grid-cols-[minmax(0,1.6fr)_1fr_1fr_1fr]">
          {down.length > 0 ? (
            <div role="alert" className="flex items-center gap-4 rounded-xl border border-danger/30 bg-danger-subtle px-5 py-4 text-danger-text">
              <span className="grid size-10 shrink-0 place-items-center rounded-lg bg-card text-[20px] font-bold">!</span>
              <div>
                <div className="text-[15px] font-bold">{fa(down.length)} سرویس در دسترس نیست</div>
                <div className="mt-0.5 text-[12.5px]">
                  {down.map(s => s.label).join('، ')}
                  {down[0]?.since && ` — از ${faAgo(down[0].since)}`}
                </div>
              </div>
            </div>
          ) : (
            <div className="flex items-center gap-4 rounded-xl border border-success/30 bg-success-subtle px-5 py-4 text-success-text">
              <CircleCheck className="size-8 shrink-0" />
              <div>
                <div className="text-[15px] font-bold">
                  {services.every(s => s.status === 'up') ? 'همه‌ی سرویس‌ها در دسترس‌اند' : 'هیچ سرویسی از دسترس خارج نیست'}
                </div>
                {services.some(s => s.status === 'unknown') && (
                  <div className="mt-0.5 text-[12.5px]">وضعیت برخی سرویس‌ها هنوز بررسی نشده است.</div>
                )}
              </div>
            </div>
          )}
          <StatTile label="در دسترس" value={`${fa(up)} از ${fa(services.length)}`} />
          <StatTile label={`دسترس‌پذیری ${fa(summary.history_days)} روز`}
            value={summary.availability == null ? '—' : percent(summary.availability)} />
          <StatTile label="آخرین قطعی"
            value={summary.last_outage_at
              ? faDuration((Date.now() - new Date(summary.last_outage_at).getTime()) / 1000)
              : '—'}
            hint={summary.last_outage_at ? 'پیش' : 'در این بازه نبوده'} />
        </div>
      )}

      {summary && GROUPS.map(group => {
        const list = services.filter(s => s.group === group.key)
        if (!list.length) return null
        return (
          <section key={group.key} aria-labelledby={`group-${group.key}`} className="mt-7">
            <div className="mb-3 flex items-baseline gap-2">
              <h2 id={`group-${group.key}`} className="m-0 text-[15px] font-bold">{group.title}</h2>
              <span className="text-[12px] text-muted-foreground">{fa(list.length)} سرویس</span>
            </div>
            <div className="grid gap-4 md:grid-cols-2">
              {list.map(s => <ServiceCard key={s.key} service={s} days={summary.history_days} />)}
            </div>
          </section>
        )
      })}

      {summary && <Legend />}
    </Page>
  )
}

/** The line under a service's name while it is up. A worker service is one
    card however many replicas it runs: how many answered is what matters. The
    API checks itself, so it has no latency worth showing. */
export function describe(s: ServiceStatus): string | null {
  const replicas = s.detail?.match(/^(\d+) replicas?$/)
  if (replicas) return `${fa(Number(replicas[1]))} replica فعال`
  if (s.detail) return s.detail
  if (s.key === 'api' || s.latency_ms == null) return null
  return `پاسخ در ${fa(s.latency_ms)} میلی‌ثانیه`
}

function ServiceCard({ service: s, days }: { service: ServiceStatus; days: number }) {
  const state = SERVICE_STATE[s.status]
  return (
    <article aria-label={s.label}
      className={cn('flex flex-col gap-4 rounded-xl border bg-card p-5 shadow-xs',
        s.status === 'down' ? 'border-danger/50' : 'border-border')}>
      <div className="flex items-start gap-2">
        <div className="min-w-0 flex-1">
          <h3 className="m-0 text-[15px] font-bold">{s.label}</h3>
          <p className="mt-1 mb-0 text-[12px] text-muted-foreground">
            {[s.status === 'up' && describe(s), s.since && s.status !== 'unknown' && `از ${faAgo(s.since)}`]
              .filter(Boolean).join(' · ') || ' '}
          </p>
        </div>
        <Pill dot tone={state.tone} className={cn('rounded-full px-2.5 py-1',
          s.status === 'up' ? 'bg-success-subtle' : s.status === 'down' ? 'bg-danger-subtle' : 'bg-secondary')}>
          {state.label}
        </Pill>
      </div>

      {s.status === 'down' && (
        <div>
          <div className="mb-1.5 text-[12.5px] font-medium text-danger-text">اتصال به سرویس برقرار نشد</div>
          {s.last_error && (
            <pre dir="ltr" className="m-0 overflow-x-auto rounded-lg bg-danger-subtle px-3 py-2 text-start font-mono text-[11.5px] whitespace-pre-wrap break-all text-danger-text">
              {s.last_error}
            </pre>
          )}
        </div>
      )}

      <UptimeStrip title={`${fa(days)} روز گذشته`} uptime={s.uptime_30d} buckets={s.days} when={b => faDay(b.start)} />
      <UptimeStrip title="۲۴ ساعت گذشته" uptime={s.uptime_24h} buckets={s.hours} when={b => `ساعت ${faClock(b.start)}`} />
    </article>
  )
}

/* One bar per bucket. Hover or focus reads a bar out in the line underneath -
   one readout rather than a tooltip per bar. */
function UptimeStrip({ title, uptime, buckets, when }: {
  title: string
  uptime: number | null
  buckets: UptimeBucket[]
  when: (b: UptimeBucket) => string
}) {
  const [hovered, setHovered] = useState<number | null>(null)
  const readout = hovered != null && buckets[hovered] ? bucketWords(buckets[hovered], when(buckets[hovered])) : null
  return (
    <div>
      <div className="mb-1.5 flex items-baseline justify-between text-[12px]">
        <span className="text-muted-foreground">{title}</span>
        <span className="font-semibold">{uptime == null ? '—' : `${percent(uptime)} در دسترس`}</span>
      </div>
      <ol className="m-0 flex h-7 list-none gap-[3px] p-0" aria-label={title} onMouseLeave={() => setHovered(null)}>
        {buckets.map((b, i) => (
          <li
            key={b.start}
            tabIndex={0}
            aria-label={bucketWords(b, when(b))}
            onMouseEnter={() => setHovered(i)}
            onFocus={() => setHovered(i)}
            onBlur={() => setHovered(null)}
            className="min-w-0 flex-1 rounded-[3px] outline-offset-1 hover:opacity-80 focus-visible:outline-2 focus-visible:outline-ring"
            style={{ background: bucketColour(b) }}
          />
        ))}
      </ol>
      <div className="mt-1 h-4 text-[11px] text-muted-foreground" aria-live="polite">{readout}</div>
    </div>
  )
}

function Legend() {
  const items = [
    { colour: STATUS.good, label: 'همه‌ی بررسی‌ها موفق' },
    { colour: STATUS.warning, label: '۹۰٪ یا بیشتر' },
    { colour: STATUS.serious, label: 'کمتر از ۹۰٪' },
    { colour: STATUS.critical, label: 'همه ناموفق' },
    { colour: 'var(--border)', label: 'بدون بررسی (سامانه خاموش بوده)' },
  ]
  return (
    <ul className="m-0 mt-7 flex list-none flex-wrap gap-x-5 gap-y-2 rounded-xl border border-border bg-card px-5 py-3.5 text-[12px] text-muted-foreground"
      aria-label="راهنمای رنگ‌ها">
      {items.map(i => (
        <li key={i.label} className="flex items-center gap-1.5">
          <span className="size-3 rounded-[3px]" style={{ background: i.colour }} />
          {i.label}
        </li>
      ))}
    </ul>
  )
}
