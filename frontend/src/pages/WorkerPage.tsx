import { useEffect, useState } from 'react'
import { Download } from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { Columns, Legend, StackedBars } from '@/components/charts'
import { Segmented } from '@/components/controls'
import { PageHeader, Panel } from '@/components/page'
import { Delta, StatTile } from '@/components/stat-tile'
import { fa, faDuration, faTime } from '@/lib/format'
import { runsApi } from '../services/api'
import type { PipelineWorker } from '../types'
import { pct } from './RunsPage'

/* ═══════════════════════════════════════════════════════════════════════════
   The sheet processors (pipeline worker), over a window: how much they ran,
   how it ended, how long it took, how busy they are, and what each model
   cost them.
   ═══════════════════════════════════════════════════════════════════════════ */

type Range = '1h' | '6h' | '24h' | '7d'
const RANGE_LABEL: Record<Range, string> = { '1h': '۱ ساعت', '6h': '۶ ساعت', '24h': '۲۴ ساعت', '7d': '۷ روز' }
const MODEL_LABEL: Record<string, string> = { ocr: 'مدل OCR', llm: 'مدل زبانی', detector: 'مدل تشخیص کادر' }

export default function WorkerPage() {
  const [range, setRange] = useState<Range>('24h')
  const [data, setData] = useState<PipelineWorker | null>(null)

  useEffect(() => {
    setData(null)
    runsApi.worker(range).then(r => setData(r.data)).catch(() => toast.error('دریافت آمار worker ناموفق بود'))
  }, [range])

  const s = data?.summary
  const change = s && data?.previous.total ? Math.round(((s.total - data.previous.total) / data.previous.total) * 100) : null
  const bin = data?.histogram.bin_seconds ?? 1
  const counts = data?.histogram.counts ?? []

  return (
    <div className="flex h-full min-h-0 flex-col">
      <PageHeader
        crumbs={[{ label: 'پایش', to: '/monitoring' }, { label: 'worker' }]}
        title="پردازش اسناد (worker)"
        actions={
          <>
            <Segmented<Range> value={range} onChange={setRange} ariaLabel="بازه"
              options={(Object.keys(RANGE_LABEL) as Range[]).map(v => ({ value: v, label: RANGE_LABEL[v] }))} />
            <Button variant="outline" size="lg" onClick={() => runsApi.exportCsv({ range }).catch(() => toast.error('دریافت فایل ناموفق بود'))}>
              <Download /> CSV
            </Button>
          </>
        }
      />
      <div className="scrollport min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-[1400px] px-7 pt-6 pb-14">
          <div className="grid gap-3 sm:grid-cols-3 xl:grid-cols-6">
            <StatTile label="اجرا در این بازه" value={fa(s?.total ?? 0)} loading={!data}
              hint={change != null ? <Delta value={change}>{fa(Math.abs(change))}٪</Delta> : undefined} />
            <StatTile label="موفق" value={pct(s?.success_rate)} loading={!data} valueClassName="text-success-text"
              hint={`${fa(s?.ok ?? 0)} اجرا`} />
            <StatTile label="میانه‌ی مدت" value={faDuration(s?.median_s)} loading={!data}
              hint={s?.p95_s != null ? `p95 ${faDuration(s.p95_s)} · p99 ${faDuration(s.p99_s)}` : undefined} />
            <StatTile label="در صف" value={fa(data?.queued ?? 0)} loading={!data} hint="صف pipeline" />
            <StatTile label="پردازه‌ی مشغول" loading={!data}
              value={`${fa(data?.capacity.busy ?? 0)}/${fa(data?.capacity.capacity ?? 0)}`}
              hint={`${fa(data?.capacity.workers ?? 0)} worker`} />
            <StatTile label="VLM fallback" value={fa(s?.vlm_fallbacks ?? 0)} loading={!data}
              hint={`در ${pct(s?.vlm_fallback_share, 0)} برگه‌ها`} />
          </div>

          <div className="mt-5 grid gap-5 lg:grid-cols-2">
            <Panel title="اجراها به تفکیک نتیجه" bodyClassName="px-5 pb-5">
              {!data ? <Skeleton className="h-44" /> : (
                <>
                  <StackedBars height={170} bars={data.buckets.map(b => ({
                    label: faTime(b.start),
                    segments: [
                      { label: 'موفق', value: b.ok, color: 'var(--success)' },
                      { label: 'ردشده', value: b.dirty, color: 'var(--warning)' },
                      { label: 'ناموفق', value: b.failed, color: 'var(--danger)' },
                    ],
                  }))} />
                  <Legend className="mt-3" items={[
                    { label: 'موفق', color: 'var(--success)', square: true },
                    { label: 'ردشده', color: 'var(--warning)', square: true },
                    { label: 'ناموفق', color: 'var(--danger)', square: true },
                  ]} />
                </>
              )}
            </Panel>
            <Panel title="توزیع مدت هر اجرا" bodyClassName="px-5 pb-5">
              {!data ? <Skeleton className="h-44" /> : (
                <>
                  <Columns height={170} values={counts}
                    labels={counts.map((_, i) => `${(i * bin).toFixed(1)}–${((i + 1) * bin).toFixed(1)} s`)} />
                  <div className="mt-2 flex justify-between text-[11.5px] text-muted-foreground" dir="ltr">
                    <span>0 s</span>
                    <span dir="rtl">میانه {faDuration(s?.median_s)} · p95 {faDuration(s?.p95_s)}</span>
                    <span>{(bin * counts.length).toFixed(0)} s</span>
                  </div>
                </>
              )}
            </Panel>
          </div>

          <Panel title="فراخوانی مدل‌ها" className="mt-5">
            <table className="w-full border-t border-border text-[13px]">
              <thead>
                <tr className="bg-muted/50 text-[12px] text-muted-foreground">
                  {['مدل', 'تعداد', 'ناموفق', 'میانه', 'p95', 'زمان کل'].map(h => (
                    <th key={h} className="px-5 py-2.5 text-start font-medium">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {(data?.model_calls ?? []).map(m => (
                  <tr key={m.kind} className="border-t border-border">
                    <td className="px-5 py-3 font-semibold text-primary">{MODEL_LABEL[m.kind] ?? m.kind}</td>
                    <td className="px-5 py-3">{fa(m.count)}</td>
                    <td className={m.failed ? 'px-5 py-3 text-danger-text' : 'px-5 py-3'}>{fa(m.failed)}</td>
                    <td className="px-5 py-3">{faDuration((m.median_ms ?? 0) / 1000)}</td>
                    <td className="px-5 py-3">{faDuration((m.p95_ms ?? 0) / 1000)}</td>
                    <td className="px-5 py-3">{faDuration(m.total_ms / 1000)}</td>
                  </tr>
                ))}
                {data && data.model_calls.length === 0 && (
                  <tr><td colSpan={6} className="px-5 py-8 text-center text-muted-foreground">در این بازه فراخوانی‌ای ثبت نشده است.</td></tr>
                )}
              </tbody>
            </table>
          </Panel>
        </div>
      </div>
    </div>
  )
}
