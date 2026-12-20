import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Download, Search, X } from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { NativeSelect, NativeSelectOption } from '@/components/ui/native-select'
import { Skeleton } from '@/components/ui/skeleton'
import { Chip, Segmented } from '@/components/controls'
import { PageHeader } from '@/components/page'
import { Pager } from '@/components/pager'
import { Pill } from '@/components/pill'
import { Delta, StatTile } from '@/components/stat-tile'
import { DrawingNumber } from '@/components/drawing-number'
import { compact, fa, faDuration, faTime, plainNumber } from '@/lib/format'
import { RUN_OUTCOMES } from '@/lib/labels'
import { cn } from '@/lib/utils'
import { runsApi, type RunQuery } from '../services/api'
import type { Run, RunsSummary } from '../types'

/* ═══════════════════════════════════════════════════════════════════════════
   اجراها — every time a worker picked a sheet up: how it ended, how long it
   took, what it cost in model calls. The IT expert's view of the pipeline.
   ═══════════════════════════════════════════════════════════════════════════ */

const PAGE_SIZE = 50
type Range = '1h' | '24h' | '7d'
const RANGE_LABEL: Record<Range, string> = { '1h': '۱ ساعت', '24h': '۲۴ ساعت', '7d': '۷ روز' }

export const pct = (v: number | null | undefined, digits = 1) =>
  v == null ? '—' : `${(v * 100).toLocaleString('fa-IR', { maximumFractionDigits: digits })}٪`

export default function RunsPage() {
  const navigate = useNavigate()
  const [range, setRange] = useState<Range>('24h')
  const [summary, setSummary] = useState<RunsSummary | null>(null)
  const [items, setItems] = useState<Run[]>([])
  const [workers, setWorkers] = useState<string[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const [q, setQ] = useState('')
  const [query, setQuery] = useState('')
  const [worker, setWorker] = useState('')
  const [outcome, setOutcome] = useState('')
  const [duration, setDuration] = useState('')
  const [fallback, setFallback] = useState(false)
  const [sort, setSort] = useState('newest')
  const [page, setPage] = useState(1)

  const params: RunQuery = {
    range, q: query || undefined, worker: worker || undefined, outcome: outcome || undefined,
    duration: duration || undefined, vlm_fallback: fallback || undefined, sort, page, page_size: PAGE_SIZE,
  }

  const load = useCallback(() => {
    setLoading(true)
    runsApi.list(params)
      .then(r => { setItems(r.data.items); setTotal(r.data.total); setWorkers(r.data.workers) })
      .catch(() => toast.error('دریافت اجراها ناموفق بود'))
      .finally(() => setLoading(false))
  }, [range, query, worker, outcome, duration, fallback, sort, page])

  useEffect(() => { load() }, [load])
  useEffect(() => {
    runsApi.summary(range).then(r => setSummary(r.data)).catch(() => {})
  }, [range])

  const s = summary?.summary
  const prev = summary?.previous
  const change = s && prev && prev.total ? Math.round(((s.total - prev.total) / prev.total) * 100) : null
  const spark = (key: 'total' | 'ok' | 'failed') => summary?.buckets.map(b => b[key])
  const longest = Math.max(1, ...items.map(r => r.duration_ms ?? 0))
  const reset = () => { setWorker(''); setOutcome(''); setDuration(''); setFallback(false); setQ(''); setQuery(''); setPage(1) }
  const filtered = worker || outcome || duration || fallback || query

  return (
    <div className="flex h-full min-h-0 flex-col">
      <PageHeader
        crumbs={[{ label: 'پایش', to: '/monitoring' }]}
        title="اجراها"
        subtitle="هر بار که یک worker کاری انجام داده: پردازش برگه، به ترتیب زمان"
        actions={
          <>
            <Segmented<Range> value={range} onChange={v => { setRange(v); setPage(1) }} ariaLabel="بازه"
              options={(['1h', '24h', '7d'] as Range[]).map(v => ({ value: v, label: RANGE_LABEL[v] }))} />
            <Button variant="outline" size="lg"
              onClick={() => runsApi.exportCsv(params).catch(() => toast.error('دریافت فایل ناموفق بود'))}>
              <Download /> CSV
            </Button>
          </>
        }
      />
      <div className="scrollport min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-[1400px] px-7 pt-6 pb-14">
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-5">
            <StatTile label={`اجرا در ${RANGE_LABEL[range]}`} value={fa(s?.total ?? 0)} loading={!summary}
              spark={spark('total')} hint={change != null ? <Delta value={change}>{fa(Math.abs(change))}٪ نسبت به بازه‌ی قبل</Delta> : undefined} />
            <StatTile label="موفق" value={pct(s?.success_rate)} loading={!summary} valueClassName="text-success-text"
              spark={spark('ok')} sparkColor="var(--success)" hint={`${fa(s?.ok ?? 0)} اجرا`} />
            <StatTile label="میانه‌ی مدت" value={faDuration(s?.median_s)} loading={!summary}
              hint={s?.p95_s != null ? `p95 ${faDuration(s.p95_s)} · p99 ${faDuration(s.p99_s)}` : undefined} />
            <StatTile label="ناموفق" value={fa(s?.failed ?? 0)} loading={!summary} valueClassName="text-danger-text"
              spark={spark('failed')} sparkColor="var(--danger)"
              hint={`${fa(s?.recovered ?? 0)} با تلاش دوباره درست شد`} />
            <StatTile label="VLM fallback" value={fa(s?.vlm_fallbacks ?? 0)} loading={!summary}
              hint={`در ${pct(s?.vlm_fallback_share, 0)} اجراها`} />
          </div>

          <section className="mt-5 rounded-xl border border-border bg-card p-4 shadow-xs">
            <div className="flex flex-wrap gap-2">
              <div className="relative min-w-[220px] flex-1">
                <Search className="pointer-events-none absolute start-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
                <Input value={q} onChange={e => setQ(e.target.value)} placeholder="نام فایل یا شماره نقشه"
                  aria-label="جست‌وجوی اجرا" dir="auto" className="ps-9"
                  onKeyDown={e => { if (e.key === 'Enter') { setQuery(q.trim()); setPage(1) } }} />
              </div>
              <NativeSelect value={worker} onChange={e => { setWorker(e.target.value); setPage(1) }} aria-label="worker" className="w-48">
                <NativeSelectOption value="">worker: همه</NativeSelectOption>
                {workers.map(w => <NativeSelectOption key={w} value={w}>{w}</NativeSelectOption>)}
              </NativeSelect>
              <NativeSelect value={outcome} onChange={e => { setOutcome(e.target.value); setPage(1) }} aria-label="نتیجه" className="w-40">
                <NativeSelectOption value="">نتیجه: همه</NativeSelectOption>
                {Object.entries(RUN_OUTCOMES).map(([k, v]) => <NativeSelectOption key={k} value={k}>{v.label}</NativeSelectOption>)}
              </NativeSelect>
              <NativeSelect value={duration} onChange={e => { setDuration(e.target.value); setPage(1) }} aria-label="مدت" className="w-40">
                <NativeSelectOption value="">مدت: همه</NativeSelectOption>
                <NativeSelectOption value="short">کمتر از ۱۰ ث</NativeSelectOption>
                <NativeSelectOption value="medium">۱۰ تا ۳۰ ث</NativeSelectOption>
                <NativeSelectOption value="long">بیشتر از ۳۰ ث</NativeSelectOption>
              </NativeSelect>
              <NativeSelect value={sort} onChange={e => setSort(e.target.value)} aria-label="ترتیب" className="w-40">
                <NativeSelectOption value="newest">ترتیب: جدیدترین</NativeSelectOption>
                <NativeSelectOption value="oldest">قدیمی‌ترین</NativeSelectOption>
                <NativeSelectOption value="slowest">کندترین</NativeSelectOption>
                <NativeSelectOption value="fastest">سریع‌ترین</NativeSelectOption>
              </NativeSelect>
            </div>
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <span className="text-[12.5px] text-muted-foreground">فیلترهای فعال:</span>
              <Chip active={fallback} onClick={() => { setFallback(!fallback); setPage(1) }}>با VLM fallback</Chip>
              {worker && <Chip active onClear={() => setWorker('')}><span dir="ltr">{worker}</span></Chip>}
              {outcome && <Chip active onClear={() => setOutcome('')}>{RUN_OUTCOMES[outcome]?.label}</Chip>}
              {query && <Chip active onClear={() => { setQ(''); setQuery('') }}><span dir="auto">{query}</span></Chip>}
              {filtered && (
                <button type="button" onClick={reset} className="text-[12.5px] text-muted-foreground hover:text-primary">
                  <X className="me-1 inline size-3.5" />پاک کردن فیلترها
                </button>
              )}
            </div>
          </section>

          <section className="mt-5 overflow-hidden rounded-xl border border-border bg-card shadow-xs">
            <div className="px-5 pt-4 pb-3 text-[12px] text-muted-foreground">{fa(total)} اجرا</div>
            {loading ? (
              <div className="flex flex-col gap-3 px-5 pb-5">{[0, 1, 2, 3, 4].map(i => <Skeleton key={i} className="h-11" />)}</div>
            ) : items.length === 0 ? (
              <div className="px-5 pt-6 pb-12 text-center text-[13px] text-muted-foreground">
                در این بازه اجرایی ثبت نشده است.
              </div>
            ) : (
              <div className="list-scroll border-t border-border">
                <table className="w-full text-[13px]">
                  <thead>
                    <tr className="bg-muted/50 text-[12px] text-muted-foreground">
                      {['اجرا', 'نتیجه', 'نوع', 'شروع', 'مدت', 'VLM fallback', 'OCR / تلاش دوباره', 'توکن', 'worker'].map(h => (
                        <th key={h} className="px-4 py-2.5 text-start font-medium whitespace-nowrap">{h}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody className="stagger">
                    {items.map(r => {
                      const o = RUN_OUTCOMES[r.outcome] ?? RUN_OUTCOMES.failed
                      const bar = r.outcome === 'failed' ? 'bg-danger' : r.outcome === 'dirty' ? 'bg-warning'
                        : r.outcome === 'running' ? 'bg-primary' : 'bg-success'
                      return (
                        <tr key={r.id} onClick={() => navigate(`/runs/${r.id}`)} tabIndex={0}
                          onKeyDown={e => { if (e.key === 'Enter') navigate(`/runs/${r.id}`) }}
                          className="cursor-pointer border-t border-border hover:bg-muted/40">
                          <td className="px-4 py-3">
                            <DrawingNumber className="block max-w-[240px] truncate font-bold">
                              {plainNumber(r.document_number) || r.source_filename || r.revision_uuid.slice(0, 8)}
                            </DrawingNumber>
                            <div className="text-[11.5px] text-muted-foreground">{fa(r.attempt)} تلاش · <span dir="ltr">#{r.id}</span></div>
                          </td>
                          <td className="px-4 py-3"><Pill tone={o.tone}>{o.label}</Pill></td>
                          <td className="px-4 py-3 whitespace-nowrap">پردازش برگه</td>
                          <td className="px-4 py-3 tabular-nums">{faTime(r.started_at)}</td>
                          <td className="px-4 py-3">
                            <div className="flex items-center gap-2" dir="ltr">
                              <div className="h-1.5 w-24 overflow-hidden rounded-full bg-secondary">
                                <div className={cn('h-full rounded-full', bar)}
                                  style={{ width: `${Math.max(4, ((r.duration_ms ?? 0) / longest) * 100)}%` }} />
                              </div>
                              <span className="w-14 text-[12px] tabular-nums">{r.duration_ms != null ? `${(r.duration_ms / 1000).toFixed(1)} s` : '—'}</span>
                            </div>
                          </td>
                          <td className="px-4 py-3 tabular-nums">{r.vlm_fallbacks ? fa(r.vlm_fallbacks) : '—'}</td>
                          <td className="px-4 py-3 tabular-nums" dir="ltr"><span className="block text-end">{r.ocr_calls} / {r.ocr_retries}</span></td>
                          <td className="px-4 py-3 tabular-nums" dir="ltr"><span className="block text-end">{r.tokens_in + r.tokens_out ? compact(r.tokens_in + r.tokens_out) : '—'}</span></td>
                          <td className="px-4 py-3 text-muted-foreground" dir="ltr"><span className="block text-end">{r.worker ?? '—'}</span></td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            )}
            {!loading && items.length > 0 && (
              <div className="border-t border-border px-5 py-3">
                <Pager total={total} page={page} perPage={PAGE_SIZE} onChange={setPage} alwaysShow />
              </div>
            )}
          </section>
        </div>
      </div>
    </div>
  )
}
