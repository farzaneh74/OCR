import { useEffect, useMemo, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { ExternalLink } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { Legend } from '@/components/charts'
import { Segmented } from '@/components/controls'
import { PageHeader, Panel } from '@/components/page'
import { Pill } from '@/components/pill'
import { StatTile } from '@/components/stat-tile'
import { compact, fa, faDateTime, faDuration, faTime, msLabel, plainNumber } from '@/lib/format'
import { RUN_OUTCOMES, reasonLabel } from '@/lib/labels'
import { cn } from '@/lib/utils'
import { runsApi } from '../services/api'
import type { RunCall, RunDetail, RunStage } from '../types'

/* ═══════════════════════════════════════════════════════════════════════════
   One run: what each stage of the pipeline cost, every model call it made and
   how each ended, on a timeline from the moment the sheet joined the queue.
   ═══════════════════════════════════════════════════════════════════════════ */

type Tab = 'path' | 'timeline' | 'counters' | 'info'

const KIND = {
  ocr: { label: 'OCR', colour: 'var(--primary)' },
  llm: { label: 'مدل زبانی', colour: 'var(--purple)' },
  detector: { label: 'تشخیص کادر', colour: '#7B4FD6' },
} as Record<string, { label: string; colour: string }>

const kindOf = (k: string) => KIND[k] ?? { label: k, colour: 'var(--subtle-foreground)' }

export default function RunPage() {
  const { id = '' } = useParams()
  const navigate = useNavigate()
  const [run, setRun] = useState<RunDetail | null>(null)
  const [failed, setFailed] = useState(false)
  const [tab, setTab] = useState<Tab>('path')
  const [stage, setStage] = useState<string | null>(null)

  useEffect(() => {
    setRun(null); setFailed(false)
    runsApi.get(Number(id))
      .then(r => {
        setRun(r.data)
        const slowest = [...r.data.stages].sort((a, b) => b.ms - a.ms)[0]
        setStage(r.data.calls.find(c => !c.ok)?.stage ?? slowest?.key ?? null)
      })
      .catch(() => setFailed(true))
  }, [id])

  if (failed) {
    return (
      <div className="grid h-full place-items-center text-[13px] text-muted-foreground">
        این اجرا پیدا نشد. <Link to="/runs" className="text-primary hover:underline">بازگشت به اجراها</Link>
      </div>
    )
  }

  const o = run ? RUN_OUTCOMES[run.outcome] ?? RUN_OUTCOMES.failed : null
  const name = run ? (run.source_filename || plainNumber(run.document_number) || run.revision_uuid.slice(0, 8)) : ''
  const modelMs = run ? Object.values(run.time_share.by_kind_ms).reduce((s, v) => s + v, 0) : 0
  const failedCalls = run?.calls.filter(c => !c.ok).length ?? 0

  return (
    <div className="flex h-full min-h-0 flex-col">
      <PageHeader
        crumbs={[{ label: 'پایش', to: '/monitoring' }, { label: 'اجراها', to: '/runs' }, { label: `اجرای ${fa(Number(id))}` }]}
        title={run ? <span dir="ltr">{name}</span> : <Skeleton className="h-6 w-56" />}
        badge={o && <Pill tone={o.tone}>{o.label}</Pill>}
        subtitle={run && <>{run.source_filename && run.document_number && <>شماره نقشه <span dir="ltr" className="font-semibold text-foreground">{plainNumber(run.document_number)}</span> · </>}پردازش برگه · {faDateTime(run.started_at)} · <span dir="ltr">{run.worker ?? '—'}</span></>}
        actions={run?.document_uuid && (
          <Button variant="outline" size="lg" onClick={() => navigate(`/documents/${run.document_uuid}`)}>
            سند <ExternalLink />
          </Button>
        )}
      />
      <div className="scrollport min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-[1400px] px-7 pt-6 pb-14">
          {!run ? <Skeleton className="h-28" /> : (
            <>
              <div className="grid gap-3 sm:grid-cols-3 xl:grid-cols-7">
                <StatTile label="مدت کل" value={faDuration((run.duration_ms ?? 0) / 1000)}
                  hint={run.queue_wait_ms != null ? `${faDuration(run.queue_wait_ms / 1000)} در صف` : undefined} />
                <StatTile label="تلاش" value={fa(run.attempt)} hint={`از ${fa(run.max_attempts)}`} />
                <StatTile label="VLM fallback" value={fa(run.vlm_fallbacks)} hint="ناحیه" />
                <StatTile label="فراخوانی OCR" value={fa(run.ocr_calls)} hint={`${fa(run.ocr_retries)} تلاش دوباره`} />
                <StatTile label="مدل زبانی" value={fa(run.llm_calls)} hint="فراخوانی" />
                <StatTile label="توکن" value={compact(run.tokens_in + run.tokens_out)}
                  hint={`${compact(run.tokens_in)} ورودی · ${compact(run.tokens_out)} خروجی`} />
                <StatTile label="اندازه‌ی برگه" value={run.megapixels != null ? `${fa(run.megapixels)} MP` : '—'}
                  hint={run.text_regions != null ? `${fa(run.text_regions)} ناحیه‌ی متن` : undefined} />
              </div>

              {run.error && (
                <div className="mt-4 rounded-xl border border-danger/30 bg-danger-subtle px-4 py-3 text-[12.5px] text-danger-text">
                  <b>{reasonLabel(run.reason)}</b>
                  <pre dir="ltr" className="m-0 mt-1 text-start font-mono text-[11.5px] whitespace-pre-wrap">{run.error}</pre>
                </div>
              )}

              <div className="mt-5">
                <Segmented<Tab> value={tab} onChange={setTab} ariaLabel="بخش" options={[
                  { value: 'path', label: 'مسیر پردازش' },
                  { value: 'timeline', label: 'خط زمانی' },
                  { value: 'counters', label: `شمارنده‌ها (${fa(run.calls.length)})` },
                  { value: 'info', label: 'اطلاعات' },
                ]} />
              </div>

              <div className="mt-4">
                {tab === 'path' && <PathView run={run} stage={stage} onStage={setStage} />}
                {tab === 'timeline' && (
                  <TimelineView run={run} modelMs={modelMs} failedCalls={failedCalls} />
                )}
                {tab === 'counters' && <CountersView run={run} />}
                {tab === 'info' && <InfoView run={run} />}
              </div>

              <Panel title="همه‌ی تلاش‌های این برگه" className="mt-5">
                <ul className="m-0 list-none divide-y divide-border border-t border-border p-0">
                  {run.attempts.map(a => {
                    const ao = RUN_OUTCOMES[a.outcome] ?? RUN_OUTCOMES.failed
                    const self = a.id === run.id
                    return (
                      <li key={a.id} className={cn('flex flex-wrap items-center gap-3 px-5 py-3 text-[13px]', self && 'bg-accent/40')}>
                        <span className="font-bold">اجرای {fa(a.id)}</span>
                        <Pill tone={ao.tone}>{ao.label}</Pill>
                        <span className="text-muted-foreground">{faDateTime(a.started_at)}</span>
                        <span>{faDuration((a.duration_ms ?? 0) / 1000)}</span>
                        <span className="ms-auto">
                          {self ? <span className="text-[12px] text-muted-foreground">همین اجرا</span>
                            : <Link to={`/runs/${a.id}`} className="text-[12.5px] text-primary hover:underline">مشاهده</Link>}
                        </span>
                      </li>
                    )
                  })}
                </ul>
              </Panel>
            </>
          )}
        </div>
      </div>
    </div>
  )
}

function PathView({ run, stage, onStage }: { run: RunDetail; stage: string | null; onStage: (k: string) => void }) {
  const longest = Math.max(1, ...run.stages.map(s => s.ms))
  const current = run.stages.find(s => s.key === stage) ?? null
  const calls = run.calls.filter(c => c.stage === stage)
  const retried = (s: RunStage) => run.calls.some(c => c.stage === s.key && !c.ok)

  return (
    <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_380px]">
      <Panel bodyClassName="p-5">
        <p className="m-0 mb-4 text-[12.5px] text-muted-foreground">روی هر مرحله کلیک کنید تا زمان و فراخوانی‌های مدل آن باز شود.</p>
        <ol dir="ltr" className="m-0 flex list-none flex-col gap-2.5 p-0">
          {run.stages.map((s, i) => {
            const on = s.key === stage
            const warn = retried(s)
            return (
              <li key={s.key}>
                <button type="button" onClick={() => onStage(s.key)} aria-pressed={on}
                  className={cn('w-full rounded-lg border px-3.5 py-2.5 text-start transition-colors',
                    warn ? 'border-warning/50 bg-warning-subtle/60' : on ? 'border-primary bg-accent/40' : 'border-border hover:bg-muted/50')}>
                  <div className="flex items-center gap-2 text-[13px]">
                    <span className="font-bold">{i} · {s.label}</span>
                    <span className="ms-auto text-muted-foreground tabular-nums">{msLabel(s.ms)}</span>
                  </div>
                  <div className="mt-1.5 h-1 rounded-full bg-secondary">
                    <div className={cn('h-full rounded-full', warn ? 'bg-orange' : 'bg-primary')}
                      style={{ width: `${Math.max(2, (s.ms / longest) * 100)}%` }} />
                  </div>
                  {warn && (
                    <div className="mt-1 text-[11.5px] text-warning-text">
                      {run.calls.filter(c => c.stage === s.key && !c.ok).length} retry after a failure
                    </div>
                  )}
                </button>
              </li>
            )
          })}
          {run.stages.length === 0 && <li className="text-[12.5px] text-muted-foreground">این اجرا مرحله‌ای ثبت نکرده است.</li>}
        </ol>
      </Panel>

      <Panel>
        {current ? (
          <>
            <div className="border-b border-border px-5 pt-4 pb-3">
              <div className="text-[11.5px] text-muted-foreground">مرحله‌ی {fa(run.stages.indexOf(current))}</div>
              <div dir="ltr" className="text-start text-[15px] font-bold">{current.label}</div>
              <div className="text-[12px] text-muted-foreground">{msLabel(current.ms)} · {fa(calls.length)} فراخوانی</div>
            </div>
            <div className="px-5 py-4">
              <div className="mb-2 text-[13px] font-bold">فراخوانی‌های مدل</div>
              {calls.length === 0 ? <div className="text-[12.5px] text-muted-foreground">این مرحله مدلی را صدا نزد.</div> : (
                <ul className="m-0 flex list-none flex-col gap-2 p-0" dir="ltr">
                  {calls.map((c, i) => <CallRow key={i} call={c} n={calls.filter((x, j) => j <= i && x.kind === c.kind).length} />)}
                </ul>
              )}
            </div>
          </>
        ) : <div className="p-5 text-[12.5px] text-muted-foreground">مرحله‌ای انتخاب نشده است.</div>}
      </Panel>
    </div>
  )
}

function CallRow({ call, n }: { call: RunCall; n: number }) {
  return (
    <li className="flex items-center gap-2 rounded-lg border border-border px-3 py-2 text-[12.5px]">
      <span>{call.kind} · attempt {n}</span>
      <span className={cn('ms-auto', call.ok ? 'text-success-text' : 'text-danger-text')}>
        {call.ok ? 'ok' : (call.error?.split(':')[0] || 'failed')} · {msLabel(call.ms)}
      </span>
    </li>
  )
}

function TimelineView({ run, modelMs, failedCalls }: { run: RunDetail; modelMs: number; failedCalls: number }) {
  const wait = run.queue_wait_ms ?? 0
  const total = Math.max(1, (run.duration_ms ?? 0) + wait)
  const x = (ms: number) => `${((ms + wait) / total) * 100}%`
  const w = (ms: number) => `${Math.max(0.4, (ms / total) * 100)}%`
  const ticks = useMemo(() => {
    const seconds = total / 1000
    const step = seconds > 60 ? 10 : seconds > 20 ? 5 : seconds > 6 ? 1 : 0.5
    const out: number[] = []
    for (let t = -Math.floor(wait / 1000 / step) * step; t <= seconds; t += step) out.push(t)
    return out
  }, [total, wait])
  const runtime = run.duration_ms ?? 0

  return (
    <div className="flex flex-col gap-5">
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <StatTile label="زمان در صف" value={faDuration(wait / 1000)} hint="پیش از شروع" />
        <StatTile label="مدت اجرا" value={faDuration(runtime / 1000)} hint={`${fa(run.stages.length)} مرحله، پشت سر هم`} />
        <StatTile label="فراخوانی مدل" value={faDuration(modelMs / 1000)}
          hint={`${fa(run.calls.length)} فراخوانی · ${runtime ? fa(Math.round((modelMs / runtime) * 100)) : 0}٪ زمان اجرا`} />
        <StatTile label="تلاش دوباره" value={fa(failedCalls)} hint="فراخوانی ناموفق" />
      </div>

      <Panel title="خط زمانی مرحله‌ها" hint="از برداشتن برگه از صف تا ذخیره"
        action={<Legend items={[
          { label: 'مرحله', color: 'var(--primary)', square: true },
          { label: 'فراخوانی مدل', color: 'var(--purple)', square: true },
          { label: 'تلاش دوباره', color: 'var(--orange)', square: true },
          { label: 'در صف', color: 'var(--input)', square: true },
        ]} />}>
        <div dir="ltr" className="overflow-x-auto border-t border-border">
          <div className="min-w-[720px] px-5 py-4">
            <div className="relative mb-2 ms-[200px] me-[70px] h-4 text-[10.5px] text-muted-foreground">
              {ticks.map(t => (
                <span key={t} className="absolute -translate-x-1/2" style={{ left: x(t * 1000) }}>
                  {t === 0 ? 'start' : `${t} s`}
                </span>
              ))}
            </div>
            {wait > 0 && <GanttRow label="Queued" right={msLabel(wait)} left="0%" width={w(wait)} colour="var(--input)" />}
            {run.stages.map((s, i) => (
              <div key={s.key}>
                <GanttRow label={`${i} · ${s.label}`} right={msLabel(s.ms)} left={x(s.started_ms)} width={w(s.ms)}
                  colour="var(--primary)" bold />
                {run.calls.filter(c => c.stage === s.key).map((c, j) => (
                  <GanttRow key={j} label={`${c.kind}${c.ok ? '' : ` — ${c.error?.split(':')[0] ?? 'failed'}`}`}
                    right={msLabel(c.ms)} left={x(c.started_ms)} width={w(c.ms)}
                    colour={c.ok ? 'var(--purple)' : 'var(--orange)'} sub />
                ))}
              </div>
            ))}
          </div>
        </div>
      </Panel>

      <div className="grid items-start gap-5 lg:grid-cols-2">
        <Panel title="سهم زمان" bodyClassName="px-5 pb-5">
          <div dir="ltr" className="flex h-3 overflow-hidden rounded-full bg-secondary">
            {wait > 0 && <span style={{ width: `${(wait / total) * 100}%`, background: 'var(--input)' }} />}
            {Object.entries(run.time_share.by_kind_ms).map(([k, ms]) => (
              <span key={k} style={{ width: `${(ms / total) * 100}%`, background: kindOf(k).colour }} />
            ))}
          </div>
          <ul className="m-0 mt-4 flex list-none flex-col gap-2.5 p-0 text-[13px]">
            {Object.entries(run.time_share.by_kind_ms).map(([k, ms]) => (
              <li key={k} className="flex items-center gap-2">
                <span className="size-2.5 rounded-[3px]" style={{ background: kindOf(k).colour }} />
                <span className="flex-1">{kindOf(k).label}</span>
                <span className="text-muted-foreground">{faDuration(ms / 1000)}</span>
                <span className="w-12 text-end font-semibold">{fa(Math.round((ms / total) * 100))}٪</span>
              </li>
            ))}
            <li className="flex items-center gap-2">
              <span className="size-2.5 rounded-[3px] bg-input" />
              <span className="flex-1">ذخیره، بارگذاری و بررسی</span>
              <span className="text-muted-foreground">{faDuration(run.time_share.other_ms / 1000)}</span>
              <span className="w-12 text-end font-semibold">{fa(Math.round((run.time_share.other_ms / total) * 100))}٪</span>
            </li>
          </ul>
        </Panel>

        <Panel title="رویدادها" bodyClassName="border-t border-border px-5 py-3">
          <ol className="m-0 flex list-none flex-col gap-2.5 p-0">
            {run.events.map((e, i) => {
              const at = new Date(new Date(run.started_at).getTime() + e.at_ms)
              const dot = e.kind === 'call_failed' ? 'bg-orange' : e.kind.startsWith('call') ? 'bg-purple'
                : e.kind === 'queued' ? 'bg-input' : 'bg-primary'
              const text = e.kind === 'queued' ? 'برگه در صف قرار گرفت'
                : e.kind === 'started' ? 'worker برگه را برداشت'
                : e.kind === 'stage' ? `مرحله تمام شد: ${e.label}`
                : e.kind === 'call_ok' ? `${kindOf(e.label ?? '').label}: موفق` : `${kindOf(e.label ?? '').label}: ناموفق، تلاش دوباره`
              return (
                <li key={i} className="flex items-center gap-3 text-[12.5px]">
                  <span dir="ltr" className="w-24 shrink-0 text-muted-foreground tabular-nums">
                    {at.toLocaleTimeString('en-GB', { hour12: false })}.{String(at.getMilliseconds()).padStart(3, '0')}
                  </span>
                  <span className={cn('size-2 shrink-0 rounded-full', dot)} />
                  <span className="flex-1">{text}</span>
                  {e.detail && <span dir="ltr" className="max-w-[40%] truncate text-[11.5px] text-muted-foreground">{e.detail}</span>}
                </li>
              )
            })}
          </ol>
        </Panel>
      </div>
    </div>
  )
}

function GanttRow({ label, right, left, width, colour, bold, sub }: {
  label: string; right: string; left: string; width: string; colour: string; bold?: boolean; sub?: boolean
}) {
  return (
    <div className="flex items-center border-t border-border/60 py-1.5 text-[12.5px]">
      <span className={cn('w-[200px] shrink-0 truncate', bold && 'font-semibold', sub && 'ps-4 text-[11.5px] text-muted-foreground')}>{label}</span>
      <div className="relative h-3 flex-1">
        <span className={cn('absolute top-0 h-full rounded-[3px]', sub && 'top-0.5 h-2')} style={{ left, width, background: colour }} />
      </div>
      <span className="w-[70px] shrink-0 text-end text-muted-foreground tabular-nums">{right}</span>
    </div>
  )
}

function CountersView({ run }: { run: RunDetail }) {
  const byKind = Object.entries(
    run.calls.reduce<Record<string, { n: number; failed: number; ms: number; tin: number; tout: number }>>((acc, c) => {
      const e = acc[c.kind] ?? { n: 0, failed: 0, ms: 0, tin: 0, tout: 0 }
      e.n += 1; e.failed += c.ok ? 0 : 1; e.ms += c.ms
      e.tin += c.prompt_tokens ?? 0; e.tout += c.completion_tokens ?? 0
      acc[c.kind] = e
      return acc
    }, {}))
  return (
    <Panel>
      <table className="w-full text-[13px]">
        <thead>
          <tr className="bg-muted/50 text-[12px] text-muted-foreground">
            {['مدل', 'فراخوانی', 'ناموفق', 'زمان کل', 'توکن ورودی', 'توکن خروجی'].map(h => (
              <th key={h} className="px-5 py-2.5 text-start font-medium">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {byKind.map(([k, e]) => (
            <tr key={k} className="border-t border-border">
              <td className="px-5 py-3 font-semibold">{kindOf(k).label}</td>
              <td className="px-5 py-3">{fa(e.n)}</td>
              <td className={cn('px-5 py-3', e.failed && 'text-danger-text')}>{fa(e.failed)}</td>
              <td className="px-5 py-3">{faDuration(e.ms / 1000)}</td>
              <td className="px-5 py-3" dir="ltr">{compact(e.tin)}</td>
              <td className="px-5 py-3" dir="ltr">{compact(e.tout)}</td>
            </tr>
          ))}
          {byKind.length === 0 && <tr><td colSpan={6} className="px-5 py-8 text-center text-muted-foreground">فراخوانی‌ای ثبت نشده است.</td></tr>}
        </tbody>
      </table>
    </Panel>
  )
}

function InfoView({ run }: { run: RunDetail }) {
  const rows: [string, React.ReactNode][] = [
    ['شناسه‌ی اجرا', <span dir="ltr">#{run.id}</span>],
    ['برگه', <span dir="ltr">{run.revision_uuid}</span>],
    ['شماره نقشه', <span dir="ltr">{plainNumber(run.document_number) || '—'}</span>],
    ['فایل', <span dir="ltr">{run.source_filename ?? '—'}</span>],
    ['worker', <span dir="ltr">{run.worker ?? '—'}</span>],
    ['در صف از', run.queued_at ? faDateTime(run.queued_at) : '—'],
    ['شروع', `${faDateTime(run.started_at)}`],
    ['پایان', run.finished_at ? faTime(run.finished_at) : '—'],
    ['وضعیت برگه اکنون', run.revision_status ?? '—'],
  ]
  return (
    <Panel bodyClassName="px-5 py-2">
      <dl className="m-0 grid gap-x-8 sm:grid-cols-2">
        {rows.map(([k, v]) => (
          <div key={k} className="flex items-center gap-3 border-b border-border py-3 text-[13px]">
            <dt className="w-36 shrink-0 text-muted-foreground">{k}</dt>
            <dd className="m-0 min-w-0 truncate">{v}</dd>
          </div>
        ))}
      </dl>
    </Panel>
  )
}
