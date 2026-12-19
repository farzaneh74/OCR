import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { ArrowLeft, Cpu, Globe, Info, Server } from 'lucide-react'
import { Skeleton } from '@/components/ui/skeleton'
import { Legend, LineChart, Meter, Sparkline } from '@/components/charts'
import { Segmented } from '@/components/controls'
import { PageHeader, SectionTitle } from '@/components/page'
import { Dot, Pill, type Tone } from '@/components/pill'
import { fa, faDuration, msLabel } from '@/lib/format'
import { SERVICE_STATE } from '@/lib/labels'
import { cn } from '@/lib/utils'
import { monitoringApi } from '../services/api'
import type { Gpu, ModelCard, MonitoringAlert, MonitoringOverview, ServerCard, WorkerCard } from '../types'
import { pct } from './RunsPage'

/* ═══════════════════════════════════════════════════════════════════════════
   پایش — the servers, their GPUs, the models and the workers, at a glance.

   The machines' own numbers come from Prometheus (node exporter, DCGM,
   cAdvisor, vLLM /metrics). Without it the page still says what the API knows
   by itself - each model's state from the health checks and what the pipeline
   saw of it - and says Prometheus is not configured.
   ═══════════════════════════════════════════════════════════════════════════ */

export type MonRange = '15m' | '1h' | '6h' | '24h' | '7d' | '30d'
export const MON_RANGE_LABEL: Record<MonRange, string> = {
  '15m': '۱۵ دقیقه', '1h': '۱ ساعت', '6h': '۶ ساعت', '24h': '۲۴ ساعت', '7d': '۷ روز', '30d': '۳۰ روز',
}

export const HEALTH: Record<ServerCard['health'], { label: string; tone: Tone }> = {
  ok: { label: 'سالم', tone: 'success' },
  warning: { label: 'هشدار', tone: 'warning' },
  critical: { label: 'بحرانی', tone: 'danger' },
  unknown: { label: 'نامعلوم', tone: 'neutral' },
}

const GB = 1024 ** 3
export const gb = (bytes: number | null | undefined) => bytes == null ? '—' : (bytes / GB).toFixed(bytes / GB >= 100 ? 0 : 1)
const hot = (v: number | null | undefined, limit = 80) => v != null && v >= limit

export function alertText(a: MonitoringAlert): string {
  switch (a.kind) {
    case 'gpu_temp': return `دمای GPU${a.gpu} روی ${a.server} به ${fa(Math.round(a.value ?? 0))}°C رسید · آستانه ${fa(a.threshold ?? 80)}°C`
    case 'disk': return `دیسک ${a.server} ${fa(Math.round(a.value ?? 0))}٪ پر است · آستانه ${fa(a.threshold ?? 90)}٪`
    case 'server_down': return `سرور ${a.server} پاسخ نمی‌دهد`
    case 'model_down': return `${a.label ?? a.model} در دسترس نیست`
  }
}

export function NotConfigured() {
  return (
    <div className="flex items-start gap-3 rounded-xl border border-info/30 bg-info-subtle px-4 py-3.5 text-[13px] text-info-text">
      <Info className="mt-0.5 size-4 shrink-0" />
      <div>
        <b>Prometheus پیکربندی نشده است.</b> عددهای سرورها، GPUها، کانتینرها و مدل‌ها از Prometheus خوانده می‌شوند
        (node exporter، DCGM exporter، cAdvisor و ‎/metrics‎ مدل‌ها). نشانی آن را در <code dir="ltr">PROMETHEUS_URL</code> بگذارید.
        تا آن زمان، وضعیت مدل‌ها از بررسی سلامت و آمار workerها از تاریخچه‌ی اجراها نشان داده می‌شود.
      </div>
    </div>
  )
}

export default function MonitoringPage() {
  const [range, setRange] = useState<'1h' | '6h' | '24h' | '7d'>('1h')
  const [data, setData] = useState<MonitoringOverview | null>(null)
  const [failed, setFailed] = useState(false)

  const load = useCallback(() => {
    monitoringApi.overview(range)
      .then(r => { setData(r.data); setFailed(false) })
      .catch(() => setFailed(true))
  }, [range])

  useEffect(() => {
    load()
    const timer = setInterval(load, 15_000)
    return () => clearInterval(timer)
  }, [load])

  return (
    <div className="flex h-full min-h-0 flex-col">
      <PageHeader
        title="پایش"
        subtitle="سرورها، مدل‌ها، workerها و هر اجرای ثبت‌شده · به‌روز هر ۱۵ ثانیه"
        actions={<Segmented value={range} onChange={setRange} ariaLabel="بازه"
          options={(['1h', '6h', '24h', '7d'] as const).map(v => ({ value: v, label: MON_RANGE_LABEL[v] }))} />}
      />
      <div className="scrollport min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto flex max-w-[1400px] flex-col gap-7 px-7 pt-6 pb-14">
          {failed && !data && (
            <div role="alert" className="rounded-xl bg-danger-subtle px-4 py-3 text-[13px] text-danger-text">دریافت داده‌های پایش ناموفق بود</div>
          )}
          {!data && !failed && <Skeleton className="h-64" />}

          {data && (
            <>
              {data.alerts.map((a, i) => (
                <div key={i} role="alert" className={cn('flex flex-wrap items-center gap-3 rounded-xl border px-4 py-3 text-[13px]',
                  a.level === 'critical' ? 'border-danger/30 bg-danger-subtle text-danger-text' : 'border-warning/40 bg-warning-subtle text-warning-text')}>
                  <span className={cn('rounded-full px-2.5 py-0.5 text-[11.5px] font-bold text-white',
                    a.level === 'critical' ? 'bg-danger' : 'bg-warning')}>
                    {a.level === 'critical' ? 'بحرانی' : 'هشدار'}
                  </span>
                  <span className="flex-1">{alertText(a)}</span>
                  {a.server && (
                    <Link to={`/monitoring/servers/${encodeURIComponent(a.server)}`} className="inline-flex items-center gap-1 font-medium hover:underline">
                      جزئیات <ArrowLeft className="size-3.5" />
                    </Link>
                  )}
                  {a.model && (
                    <Link to="/status" className="inline-flex items-center gap-1 font-medium hover:underline">
                      وضعیت سرویس‌ها <ArrowLeft className="size-3.5" />
                    </Link>
                  )}
                </div>
              ))}

              {!data.configured && <NotConfigured />}
              {data.configured && data.error && (
                <div role="alert" className="rounded-xl bg-danger-subtle px-4 py-3 text-[13px] text-danger-text">
                  Prometheus پاسخ نداد: <span dir="ltr">{data.error}</span>
                </div>
              )}

              {data.configured && (
                <section>
                  <SectionTitle hint="node exporter · GPU از DCGM exporter">سرورها</SectionTitle>
                  {data.servers.length === 0 ? (
                    <div className="rounded-xl border border-border bg-card px-5 py-8 text-center text-[13px] text-muted-foreground">
                      Prometheus هیچ سروری با node exporter گزارش نکرد.
                    </div>
                  ) : (
                    <div className="grid gap-4 xl:grid-cols-2">
                      {data.servers.map(s => <ServerTile key={s.name} server={s} />)}
                    </div>
                  )}
                </section>
              )}

              <section>
                <SectionTitle hint="‎/metrics‎ هر سرویس و فراخوانی‌های ثبت‌شده در اجراها">مدل‌ها</SectionTitle>
                <div className="grid gap-4 lg:grid-cols-2">
                  {data.models.map(m => <ModelTile key={m.key} model={m} configured={data.configured} />)}
                </div>
              </section>

              <section>
                <SectionTitle>workerها</SectionTitle>
                <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
                  {data.workers.map(w => <WorkerTile key={w.key} worker={w} />)}
                </div>
              </section>
            </>
          )}
        </div>
      </div>
    </div>
  )
}

function ServerTile({ server: s }: { server: ServerCard }) {
  const health = HEALTH[s.health]
  const Icon = s.gpus.length ? Cpu : s.role.includes('nginx') || s.role.includes('پنل') ? Globe : Server
  const metric = (label: string, value: React.ReactNode, series: (number | null)[], warn: boolean) => (
    <div className="min-w-0">
      <div className="text-[11.5px] text-muted-foreground">{label}</div>
      <div className={cn('mt-0.5 text-[20px] font-bold tabular-nums', warn && 'text-orange-text')} dir="ltr">{value}</div>
      <Sparkline values={series} color={warn ? 'var(--orange)' : 'var(--primary)'} className="mt-1 h-8 w-full" />
    </div>
  )
  return (
    <Link to={`/monitoring/servers/${encodeURIComponent(s.name)}`}
      className={cn('block rounded-xl border bg-card p-5 shadow-xs transition hover:shadow-md',
        s.health === 'warning' ? 'border-warning/60' : s.health === 'critical' ? 'border-danger/50' : 'border-border')}>
      <div className="flex items-start gap-3">
        <span className={cn('grid size-10 shrink-0 place-items-center rounded-lg',
          s.gpus.length ? 'bg-purple-subtle text-purple-text' : 'bg-accent text-primary')}>
          <Icon className="size-5" />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-baseline gap-2">
            <span dir="ltr" className="text-[16px] font-bold">{s.name}</span>
            <span dir="ltr" className="text-[12px] text-muted-foreground">{s.address}</span>
          </div>
          <div className="text-[12px] text-muted-foreground">
            {s.role}{s.role && s.uptime_s != null ? ' · ' : ''}{s.uptime_s != null && `روشن از ${faDuration(s.uptime_s)}`}
          </div>
        </div>
        <Pill dot tone={health.tone} className="rounded-full bg-secondary px-2.5 py-0.5">{health.label}</Pill>
      </div>

      <div className="mt-4 grid grid-cols-4 gap-4">
        {metric('CPU', s.cpu.percent != null ? `${Math.round(s.cpu.percent)}%` : '—', s.cpu.series, hot(s.cpu.percent))}
        {metric('RAM', `${gb(s.memory.used)} / ${gb(s.memory.total)} GB`, s.memory.series, hot(s.memory.percent))}
        {metric('دیسک', s.disk.percent != null ? `${Math.round(s.disk.percent)}%` : '—', s.disk.series, hot(s.disk.percent))}
        {metric('شبکه', s.network.mbps != null ? `${Math.round(s.network.mbps)} Mb/s` : '—', s.network.series, false)}
      </div>

      <dl className="m-0 mt-4 grid grid-cols-3 gap-x-5 border-t border-border pt-3 text-[12px]">
        <Facts title="پردازنده" rows={[
          ['مصرف', s.cpu.percent != null ? `${Math.round(s.cpu.percent)}%` : '—'],
          ['دما', s.cpu.temp_c != null ? `${Math.round(s.cpu.temp_c)}°C` : '—'],
          ['بار (۱/۵/۱۵)', s.cpu.load.map(v => v == null ? '—' : v.toFixed(1)).join(' · ')],
        ]} />
        <Facts title="حافظه و دیسک" rows={[
          ['RAM', `${gb(s.memory.used)} / ${gb(s.memory.total)} GB`],
          ['swap', `${gb(s.memory.swap_used)} / ${gb(s.memory.swap_total)} GB`],
          ['آزاد', s.disk.mounts[0] ? `${gb(s.disk.mounts[0].free)} GB · ${s.disk.mounts[0].mount}` : '—'],
        ]} />
        <Facts title="شبکه" rows={[
          ['لینک', s.network.link_bps ? `${fa(Math.round(s.network.link_bps / 1e9))} Gb/s` : '—'],
          ['دریافت / ارسال', s.network.rx_mbps != null ? `${Math.round(s.network.rx_mbps)} / ${Math.round(s.network.tx_mbps ?? 0)} Mb/s` : '—'],
          ['خطای بسته', s.network.errors != null ? String(Math.round(s.network.errors)) : '—'],
        ]} />
      </dl>

      {s.gpus.length > 0 && <GpuTable gpus={s.gpus} />}
    </Link>
  )
}

function Facts({ title, rows }: { title: string; rows: [string, string][] }) {
  return (
    <div className="min-w-0">
      <div className="mb-1.5 text-[11.5px] text-muted-foreground">{title}</div>
      {rows.map(([k, v]) => (
        <div key={k} className="flex items-center gap-2 border-b border-border/60 py-1 last:border-0">
          <dt className="text-muted-foreground">{k}</dt>
          <dd dir="ltr" className="m-0 ms-auto truncate font-semibold">{v}</dd>
        </div>
      ))}
    </div>
  )
}

export function GpuTable({ gpus }: { gpus: Gpu[] }) {
  const model = gpus[0]?.model
  return (
    <div className="mt-4 rounded-lg bg-purple-subtle/40 p-3">
      <div className="mb-2 flex items-center gap-2 text-[11.5px] text-muted-foreground">
        <span className="font-bold text-purple-text">GPU · DCGM exporter</span>
        {model && <span dir="ltr" className="ms-auto">{model} × {gpus.length}{gpus[0]?.driver ? ` · driver ${gpus[0].driver}` : ''}</span>}
      </div>
      <table dir="ltr" className="w-full text-[12px]">
        <thead>
          <tr className="text-muted-foreground">
            {['GPU', 'Utilization', 'Memory', 'Temp', 'Power', 'SM clock', 'ECC / XID'].map(h => (
              <th key={h} className="px-1.5 py-1 text-start font-medium">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {gpus.map(g => (
            <tr key={String(g.index)} className="border-t border-border/60">
              <td className="px-1.5 py-1.5 font-bold">GPU{g.index}</td>
              <td className="px-1.5 py-1.5">
                <div className="flex items-center gap-2">
                  <Meter value={g.util ?? null} color={hot(g.util, 90) ? 'var(--danger)' : hot(g.util) ? 'var(--orange)' : 'var(--primary)'} className="w-16" />
                  {g.util != null ? `${Math.round(g.util)}%` : '—'}
                </div>
              </td>
              <td className="px-1.5 py-1.5">{g.mem_used != null ? `${(g.mem_used / 1024).toFixed(0)} / ${((g.mem_total ?? 0) / 1024).toFixed(0)} GB` : '—'}</td>
              <td className={cn('px-1.5 py-1.5 font-semibold', hot(g.temp) && 'text-danger-text')}>{g.temp != null ? `${Math.round(g.temp)}°C` : '—'}</td>
              <td className="px-1.5 py-1.5">{g.power != null ? `${Math.round(g.power)} W` : '—'}</td>
              <td className="px-1.5 py-1.5">{g.sm_clock != null ? `${Math.round(g.sm_clock)} MHz` : '—'}</td>
              <td className="px-1.5 py-1.5">{g.ecc ?? 0} / {g.xid ?? 0}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function ModelTile({ model: m, configured }: { model: ModelCard; configured: boolean }) {
  const state = SERVICE_STATE[m.status]
  const stats: [string, string][] = configured ? [
    ['درخواست/دقیقه', m.requests_per_min != null ? fa(Math.round(m.requests_per_min)) : '—'],
    ['TTFT p95', m.ttft_p95_ms != null ? `${fa(Math.round(m.ttft_p95_ms))} مث` : '—'],
    ['توکن/ثانیه', m.tokens_per_s != null ? fa(Math.round(m.tokens_per_s)) : '—'],
    ['KV cache', m.kv_cache != null ? `${fa(Math.round(m.kv_cache))}٪` : '—'],
  ] : [
    ['فراخوانی در اجراها', m.app_calls ? fa(m.app_calls.calls) : '—'],
    ['ناموفق', m.app_calls ? fa(m.app_calls.failed) : '—'],
    ['میانه', m.app_calls?.p50_ms != null ? msLabel(m.app_calls.p50_ms) : '—'],
    ['p95', m.app_calls?.p95_ms != null ? msLabel(m.app_calls.p95_ms) : '—'],
  ]
  return (
    <Link to={`/monitoring/models/${m.key}`} className="block rounded-xl border border-border bg-card p-5 shadow-xs transition hover:shadow-md">
      <div className="flex items-center gap-2">
        <span className="text-[15px] font-bold">{m.label}</span>
        {m.kind === 'vllm' && <span className="rounded-md bg-secondary px-1.5 py-0.5 text-[11px] text-muted-foreground">vLLM</span>}
        <Pill dot tone={state.tone} className="ms-auto">{state.label}</Pill>
      </div>
      <div className="mt-4 grid grid-cols-4 gap-3">
        {stats.map(([k, v]) => (
          <div key={k}>
            <div className="text-[11.5px] text-muted-foreground">{k}</div>
            <div className="mt-0.5 text-[16px] font-bold">{v}</div>
          </div>
        ))}
      </div>
      {configured && m.latency && (m.latency.p50.length > 0 || m.latency.p95.length > 0) ? (
        <div className="mt-4">
          <LineChart height={90} gridLines={2} format={v => `${Math.round(v)} ms`} series={[
            { label: 'p50', values: m.latency.p50, color: 'var(--primary)', fill: true },
            { label: 'p95', values: m.latency.p95, color: 'var(--orange)', dashed: true },
          ]} />
          <div className="mt-2 flex items-center text-[11.5px] text-muted-foreground">
            <span dir="ltr">{[m.host, m.gpu].filter(Boolean).join(' · ')}</span>
            <Legend className="ms-auto" items={[
              { label: 'زمان پاسخ p50', color: 'var(--primary)' },
              { label: 'p95', color: 'var(--orange)', dashed: true },
            ]} />
          </div>
        </div>
      ) : (
        <div className="mt-3 text-[11.5px] text-muted-foreground">
          {m.latency_ms != null && `پاسخ بررسی سلامت در ${fa(m.latency_ms)} میلی‌ثانیه`}
        </div>
      )}
    </Link>
  )
}

function WorkerTile({ worker: w }: { worker: WorkerCard }) {
  const state = SERVICE_STATE[w.status]
  const body = (
    <>
      <div className="flex items-center gap-2">
        <span className="text-[14px] font-bold">{w.label}</span>
        {w.detail && <span className="ms-auto rounded-full bg-accent px-2 py-0.5 text-[11px] text-primary" dir="ltr">{w.detail}</span>}
        {!w.detail && <span className="ms-auto inline-flex items-center gap-1.5 text-[11.5px] text-muted-foreground"><Dot tone={state.tone} /> {state.label}</span>}
      </div>
      <div className="mt-3 grid grid-cols-3 gap-2 text-[12px]">
        <div><div className="text-muted-foreground">اجرا</div><div className="mt-0.5 text-[15px] font-bold">{w.runs != null ? fa(w.runs) : '—'}</div></div>
        <div><div className="text-muted-foreground">موفق</div><div className="mt-0.5 text-[15px] font-bold text-success-text">{pct(w.success_rate, 0)}</div></div>
        <div><div className="text-muted-foreground">p95</div><div className="mt-0.5 text-[15px] font-bold">{faDuration(w.p95_s)}</div></div>
      </div>
      {w.series && w.series.length > 1 && <Sparkline values={w.series} className="mt-3 h-8 w-full" />}
    </>
  )
  const cls = 'block rounded-xl border border-border bg-card p-4 shadow-xs'
  return w.key === 'worker'
    ? <Link to="/runs/workers/pipeline" className={cn(cls, 'transition hover:shadow-md')}>{body}</Link>
    : <div className={cls}>{body}</div>
}

