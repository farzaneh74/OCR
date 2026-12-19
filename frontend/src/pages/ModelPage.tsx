import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { Skeleton } from '@/components/ui/skeleton'
import { Gauge, Heatmap, Legend, LineChart } from '@/components/charts'
import { Segmented } from '@/components/controls'
import { PageHeader, Panel, SectionTitle } from '@/components/page'
import { Dot, Pill } from '@/components/pill'
import { StatTile } from '@/components/stat-tile'
import { compact, fa, msLabel } from '@/lib/format'
import { SERVICE_STATE } from '@/lib/labels'
import { cn } from '@/lib/utils'
import { monitoringApi } from '../services/api'
import type { LatencyStats, ModelDetail } from '../types'
import { MON_RANGE_LABEL, NotConfigured } from './MonitoringPage'

/* ═══════════════════════════════════════════════════════════════════════════
   One model server in depth: latency as a user feels it, throughput and
   capacity, and the shape of the load - from vLLM's /metrics through
   Prometheus, beside what the pipeline itself saw of the model.
   ═══════════════════════════════════════════════════════════════════════════ */

type Range = '15m' | '1h' | '24h' | '7d'

export default function ModelPage() {
  const { key = '' } = useParams()
  const navigate = useNavigate()
  const [range, setRange] = useState<Range>('1h')
  const [data, setData] = useState<ModelDetail | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    setFailed(false)
    monitoringApi.model(key, range).then(r => setData(r.data)).catch(() => setFailed(true))
  }, [key, range])

  const state = data ? SERVICE_STATE[data.status] : null
  const totals = data?.totals
  const avgTokens = totals?.requests ? ((totals.generated_tokens ?? 0) + (totals.prompt_tokens ?? 0)) / totals.requests : null

  return (
    <div className="flex h-full min-h-0 flex-col">
      <PageHeader
        crumbs={[{ label: 'پایش', to: '/monitoring' }, { label: 'مدل‌ها' }]}
        title={data?.label ?? key}
        badge={data && (
          <>
            {[data.kind === 'vllm' ? 'vLLM' : null, data.host, data.gpu].filter(Boolean).length > 0 && (
              <span dir="ltr" className="rounded-md bg-secondary px-2 py-0.5 text-[11.5px] text-muted-foreground">
                {[data.kind === 'vllm' ? 'vLLM' : null, data.host, data.gpu].filter(Boolean).join(' · ')}
              </span>
            )}
            {state && <Pill dot tone={state.tone} className="rounded-full bg-secondary px-2.5 py-0.5">{state.label}</Pill>}
          </>
        )}
        actions={<Segmented<Range> value={range} onChange={setRange} ariaLabel="بازه"
          options={(['15m', '1h', '24h', '7d'] as Range[]).map(v => ({ value: v, label: MON_RANGE_LABEL[v] }))} />}
      >
        {data && (
          <div className="flex flex-wrap gap-2">
            {data.models.map(m => (
              <button key={m.key} type="button" onClick={() => navigate(`/monitoring/models/${m.key}`)}
                className={cn('inline-flex h-9 items-center gap-2 rounded-lg border px-3 text-[13px]',
                  m.key === key ? 'border-primary bg-accent font-bold text-primary' : 'border-border bg-card hover:bg-muted')}>
                {m.kind === 'vllm' && <span className="text-[11px] text-muted-foreground">vLLM</span>}
                {m.label}
                <Dot tone={SERVICE_STATE[m.status].tone} />
              </button>
            ))}
          </div>
        )}
      </PageHeader>

      <div className="scrollport min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto flex max-w-[1400px] flex-col gap-7 px-7 pt-6 pb-14">
          {failed && <div className="rounded-xl bg-danger-subtle px-4 py-3 text-[13px] text-danger-text">این مدل پیدا نشد.</div>}
          {!data && !failed && <Skeleton className="h-72" />}

          {data && (
            <div className="grid gap-3 sm:grid-cols-3 xl:grid-cols-6">
              <StatTile label="درخواست کامل‌شده" value={totals?.requests != null ? fa(Math.round(totals.requests)) : (data.app_calls ? fa(data.app_calls.calls) : '—')}
                hint={data.requests_per_min != null ? `${fa(Math.round(data.requests_per_min))} در دقیقه` : 'در اجراهای این بازه'} />
              <StatTile label="توکن تولیدشده" value={compact(totals?.generated_tokens)} hint="خروجی" />
              <StatTile label="توکن ورودی" value={compact(totals?.prompt_tokens)} hint="با تصویر" />
              <StatTile label="میانگین توکن هر درخواست" value={avgTokens != null ? fa(Math.round(avgTokens)) : '—'} hint="ورودی + خروجی" />
              <StatTile label="درخواست ناموفق" value={data.app_calls ? fa(data.app_calls.failed) : '—'}
                hint={data.app_calls?.calls ? `${fa(Math.round((data.app_calls.failed / data.app_calls.calls) * 1000) / 10)}٪ از اجراها` : undefined}
                valueClassName={data.app_calls?.failed ? 'text-danger-text' : undefined} />
              <StatTile label="تلاش دوباره‌ی worker" value={fa(data.worker_timeouts)} hint="بعد از timeout" />
            </div>
          )}

          {data && !data.configured && <NotConfigured />}

          {data?.configured && (
            <>
              <section>
                <SectionTitle hint="vLLM /metrics">تأخیر از نگاه کاربر</SectionTitle>
                <div className="grid gap-4 lg:grid-cols-2">
                  {data.e2e && <LatencyPanel title="تأخیر کامل درخواست" tag="end-to-end" stats={data.e2e} />}
                  {data.ttft && <LatencyPanel title="زمان تا اولین توکن" tag="TTFT" stats={data.ttft} />}
                </div>
              </section>

              <section>
                <SectionTitle>توان عملیاتی و ظرفیت</SectionTitle>
                <div className="grid gap-4 lg:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)_minmax(0,0.8fr)]">
                  <Panel title="توکن در ثانیه" bodyClassName="px-5 pb-4">
                    <LineChart height={140} format={v => `${Math.round(v)}/s`} series={[
                      { label: 'تولید', values: data.tokens_series?.generation ?? [], color: 'var(--primary)' },
                      { label: 'ورودی', values: data.tokens_series?.prompt ?? [], color: 'var(--success)', fill: true },
                    ]} />
                    <Legend className="mt-2" items={[{ label: 'تولید', color: 'var(--primary)' }, { label: 'ورودی', color: 'var(--success)' }]} />
                  </Panel>
                  <Panel title="درخواست‌ها" bodyClassName="px-5 pb-4">
                    <div className="mb-2 flex gap-6 text-[12px]">
                      <div><div className="text-muted-foreground">در حال اجرا</div><div className="text-[18px] font-bold">{fa(Math.round(data.running ?? 0))}</div></div>
                      <div><div className="text-muted-foreground">در صف</div><div className="text-[18px] font-bold text-orange-text">{fa(Math.round(data.waiting ?? 0))}</div></div>
                    </div>
                    <LineChart height={90} gridLines={2} format={v => String(Math.round(v))} series={[
                      { label: 'در حال اجرا', values: data.requests_series?.running ?? [], color: 'var(--primary)' },
                      { label: 'در صف', values: data.requests_series?.waiting ?? [], color: 'var(--orange)', dashed: true },
                    ]} />
                  </Panel>
                  <Panel title="KV cache" bodyClassName="grid place-items-center gap-2 pb-5">
                    <Gauge value={data.kv_cache ?? null} size={110} thickness={10}>{data.kv_cache != null ? `${Math.round(data.kv_cache)}%` : '—'}</Gauge>
                    <div className="text-[12px] text-muted-foreground">prefix cache hit: {data.prefix_cache_hit != null ? `${fa(Math.round(data.prefix_cache_hit))}٪` : '—'}</div>
                  </Panel>
                </div>
              </section>

              <section>
                <SectionTitle hint="طول ورودی و خروجی هر درخواست">توزیع بار</SectionTitle>
                <div className="grid gap-4 lg:grid-cols-2">
                  <Distribution title="توزیع طول ورودی (توکن)" buckets={data.input_lengths?.buckets ?? []} />
                  <Distribution title="توزیع طول خروجی (توکن)" buckets={data.output_lengths?.buckets ?? []} />
                </div>
              </section>
            </>
          )}
        </div>
      </div>
    </div>
  )
}

function LatencyPanel({ title, tag, stats }: { title: string; tag: string; stats: LatencyStats }) {
  return (
    <Panel title={title} hint={<span dir="ltr">{tag}</span>} bodyClassName="px-5 pb-4">
      <div className="mb-3 flex gap-6 text-[12px]">
        {([['p50', stats.p50, 'text-primary'], ['p95', stats.p95, 'text-orange-text'], ['میانگین', stats.avg, 'text-foreground']] as const).map(([k, v, c]) => (
          <div key={k}><div className="text-muted-foreground">{k}</div><div className={cn('text-[18px] font-bold', c)} dir="ltr">{msLabel(v)}</div></div>
        ))}
      </div>
      <LineChart height={120} format={v => msLabel(v)} series={[
        { label: 'p50', values: stats.series.p50, color: 'var(--primary)', fill: true },
        { label: 'p95', values: stats.series.p95, color: 'var(--orange)', dashed: true },
        { label: 'میانگین', values: stats.series.avg, color: 'var(--subtle-foreground)' },
      ]} />
      <Legend className="mt-2" items={[
        { label: 'p50', color: 'var(--primary)' }, { label: 'p95', color: 'var(--orange)', dashed: true },
        { label: 'میانگین', color: 'var(--subtle-foreground)' },
      ]} />
    </Panel>
  )
}

function Distribution({ title, buckets }: { title: string; buckets: { le: string | null; values: (number | null)[] }[] }) {
  // Highest bucket on top, as the axis reads upwards.
  const rows = [...buckets].reverse().filter(b => b.le !== null)
    .map(b => ({ label: b.le === '+Inf' ? '∞' : compact(Number(b.le)), values: b.values }))
  return (
    <Panel title={title} bodyClassName="px-5 pb-4">
      {rows.length === 0 ? <div className="py-6 text-center text-[12px] text-muted-foreground">داده‌ای نیست</div> : (
        <>
          <Heatmap rows={rows} />
          <div className="mt-3 flex items-center gap-2 text-[11px] text-muted-foreground" dir="ltr">
            <span>کم</span>
            <span className="h-1.5 w-28 rounded-full" style={{ background: 'linear-gradient(90deg, color-mix(in oklab, var(--primary) 12%, transparent), var(--primary))' }} />
            <span>زیاد</span>
          </div>
        </>
      )}
    </Panel>
  )
}
