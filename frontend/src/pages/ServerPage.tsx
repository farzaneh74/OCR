import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { Skeleton } from '@/components/ui/skeleton'
import { Gauge, Legend, LineChart, Meter } from '@/components/charts'
import { Segmented } from '@/components/controls'
import { PageHeader, Panel, SectionTitle } from '@/components/page'
import { Pill } from '@/components/pill'
import { StatTile } from '@/components/stat-tile'
import { fa, faDuration } from '@/lib/format'
import { cn } from '@/lib/utils'
import { monitoringApi } from '../services/api'
import type { Gpu, ServerDetail } from '../types'
import { HEALTH, MON_RANGE_LABEL, NotConfigured, alertText, gb } from './MonitoringPage'

/* ═══════════════════════════════════════════════════════════════════════════
   One server in depth: the system, every GPU, the processor, memory, disks,
   network and the containers on it - node exporter, DCGM and cAdvisor, read
   through Prometheus.
   ═══════════════════════════════════════════════════════════════════════════ */

type Range = '15m' | '1h' | '24h' | '30d'
const SECTIONS = [
  ['system', 'سیستم'], ['gpu', 'GPU'], ['cpu', 'پردازنده'], ['memory', 'حافظه'],
  ['disk', 'دیسک'], ['network', 'شبکه'], ['containers', 'کانتینرها'],
] as const

const tempColour = (t: number | null | undefined) =>
  t == null ? 'var(--primary)' : t >= 80 ? 'var(--orange)' : 'var(--purple)'
const loadColour = (v: number | null | undefined) =>
  v == null ? 'var(--primary)' : v >= 90 ? 'var(--danger)' : v >= 80 ? 'var(--orange)' : 'var(--purple)'

export default function ServerPage() {
  const { name = '' } = useParams()
  const navigate = useNavigate()
  const [range, setRange] = useState<Range>('1h')
  const [data, setData] = useState<ServerDetail | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    setFailed(false)
    monitoringApi.server(name, range).then(r => setData(r.data)).catch(() => setFailed(true))
    const timer = setInterval(() => {
      monitoringApi.server(name, range).then(r => setData(r.data)).catch(() => {})
    }, 30_000)
    return () => clearInterval(timer)
  }, [name, range])

  const jump = (id: string) => document.getElementById(`srv-${id}`)?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  const health = data?.configured ? HEALTH[data.health] : null
  const warn = data?.alerts?.[0]

  return (
    <div className="flex h-full min-h-0 flex-col">
      <PageHeader
        crumbs={[{ label: 'پایش', to: '/monitoring' }, { label: 'سرور' }]}
        title={<span dir="ltr">{name}</span>}
        badge={data?.configured && (
          <>
            <span dir="ltr" className="text-[13px] text-muted-foreground">{data.address}</span>
            {warn ? <Pill tone={warn.level === 'critical' ? 'danger' : 'warning'}>{warn.level === 'critical' ? 'بحرانی' : 'هشدار'} · {alertText(warn)}</Pill>
              : health && <Pill tone={health.tone}>{health.label}</Pill>}
          </>
        )}
        actions={<Segmented<Range> value={range} onChange={setRange} ariaLabel="بازه"
          options={(['15m', '1h', '24h', '30d'] as Range[]).map(v => ({ value: v, label: MON_RANGE_LABEL[v] }))} />}
      >
        {data?.configured && (
          <div className="flex flex-col gap-3">
            <div className="flex flex-wrap gap-2">
              {data.servers.map(s => (
                <button key={s.name} type="button" onClick={() => navigate(`/monitoring/servers/${encodeURIComponent(s.name)}`)}
                  className={cn('inline-flex h-9 items-center gap-2 rounded-lg border px-3 text-[13px]',
                    s.name === name ? 'border-primary bg-accent font-bold text-primary' : 'border-border bg-card hover:bg-muted')}>
                  {s.role && <span className="text-[11px] text-muted-foreground">{s.role}</span>}
                  <span dir="ltr">{s.name}</span>
                </button>
              ))}
            </div>
            <div className="flex flex-wrap gap-2">
              {SECTIONS.filter(([id]) => id !== 'gpu' || data.gpus.length > 0).map(([id, label]) => (
                <button key={id} type="button" onClick={() => jump(id)}
                  className="h-8 rounded-full border border-border bg-card px-3 text-[12.5px] hover:bg-muted">{label}</button>
              ))}
            </div>
          </div>
        )}
      </PageHeader>

      <div className="scrollport min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto flex max-w-[1400px] flex-col gap-7 px-7 pt-6 pb-14">
          {failed && (
            <div className="rounded-xl bg-danger-subtle px-4 py-3 text-[13px] text-danger-text">
              این سرور پیدا نشد. <Link to="/monitoring" className="underline">بازگشت به پایش</Link>
            </div>
          )}
          {!data && !failed && <Skeleton className="h-72" />}
          {data && !data.configured && <NotConfigured />}

          {data?.configured && (
            <>
              <section id="srv-system" className="scroll-mt-4 grid gap-3 sm:grid-cols-3 xl:grid-cols-6">
                <StatTile label="روشن از" value={faDuration(data.uptime_s)} />
                <StatTile label="پردازه‌های در حال اجرا" value={data.system.processes_running != null ? fa(data.system.processes_running) : '—'} />
                <StatTile label="سوکت‌های باز" value={data.system.sockets != null ? fa(data.system.sockets) : '—'}
                  hint={data.system.tcp != null ? `TCP ${fa(data.system.tcp)}` : undefined} />
                <StatTile label="file descriptor باز" value={data.system.fds != null ? fa(data.system.fds) : '—'}
                  hint={data.system.fds_max ? `از ${fa(data.system.fds_max)}` : undefined} />
                <StatTile label="پهنای باند کل" value={data.network.mbps != null ? `${fa(Math.round(data.network.mbps))} Mb/s` : '—'} hint="دریافت + ارسال" />
                <StatTile label="کانتینرها" value={fa(data.system.containers)} />
              </section>

              {data.gpus.length > 0 && (
                <section id="srv-gpu" className="scroll-mt-4">
                  <SectionTitle hint="DCGM exporter">GPU</SectionTitle>
                  <div className="grid gap-4 xl:grid-cols-2">
                    {data.gpus.map(g => <GpuCard key={String(g.index)} gpu={g} series={data.gpu_series[String(g.index)] ?? {}} />)}
                  </div>
                </section>
              )}

              <section id="srv-cpu" className="scroll-mt-4">
                <SectionTitle hint="node exporter">پردازنده</SectionTitle>
                <div className="grid gap-4 lg:grid-cols-[repeat(4,minmax(0,170px))_minmax(0,1fr)]">
                  <Panel bodyClassName="grid place-items-center py-5"><Gauge value={data.cpu.percent} color={loadColour(data.cpu.percent)} size={84} label="مصرف CPU">{data.cpu.percent != null ? `${Math.round(data.cpu.percent)}%` : '—'}</Gauge></Panel>
                  <Panel bodyClassName="grid place-items-center py-5"><Gauge value={data.cpu.temp_c} color={tempColour(data.cpu.temp_c)} size={84} label="دمای CPU">{data.cpu.temp_c != null ? `${Math.round(data.cpu.temp_c)}°` : '—'}</Gauge></Panel>
                  <StatTile label="بار سیستم ۱ · ۵ · ۱۵" value={<span dir="ltr">{data.cpu.load.map(v => v == null ? '—' : v.toFixed(1)).join(' · ')}</span>}
                    hint={data.cpu.cores ? `نسبت به ${fa(data.cpu.cores)} هسته` : undefined} valueClassName="text-[18px]" />
                  <StatTile label="هسته‌ها" value={data.cpu.cores != null ? fa(data.cpu.cores) : '—'} />
                  <Panel title="CPU به تفکیک حالت" bodyClassName="px-5 pb-4">
                    <LineChart height={110} format={v => `${v.toFixed(1)}%`} series={Object.entries(data.cpu_modes).map(([mode, values], i) => ({
                      label: mode, values, color: ['var(--primary)', 'var(--orange)', 'var(--danger)', 'var(--subtle-foreground)'][i % 4],
                      dashed: i > 0,
                    }))} />
                    <Legend className="mt-2" items={Object.keys(data.cpu_modes).map((mode, i) => ({
                      label: mode, color: ['var(--primary)', 'var(--orange)', 'var(--danger)', 'var(--subtle-foreground)'][i % 4], dashed: i > 0,
                    }))} />
                  </Panel>
                </div>
              </section>

              <section id="srv-memory" className="scroll-mt-4">
                <SectionTitle hint="node exporter">حافظه</SectionTitle>
                <div className="grid gap-4 lg:grid-cols-[repeat(4,minmax(0,170px))_minmax(0,1fr)]">
                  <Panel bodyClassName="p-4">
                    <div className="text-[12px] text-muted-foreground">RAM</div>
                    <div className="mt-1 text-[20px] font-bold">{data.memory.percent != null ? `${fa(Math.round(data.memory.percent))}٪` : '—'}</div>
                    <Meter value={data.memory.percent} className="mt-2" />
                    <div dir="ltr" className="mt-2 text-end text-[11.5px] text-muted-foreground">{gb(data.memory.used)} / {gb(data.memory.total)} GB</div>
                  </Panel>
                  <Panel bodyClassName="p-4">
                    <div className="text-[12px] text-muted-foreground">swap</div>
                    <div className="mt-1 text-[20px] font-bold">
                      {data.memory.swap_total ? `${fa(Math.round(((data.memory.swap_used ?? 0) / data.memory.swap_total) * 100))}٪` : '—'}
                    </div>
                    <Meter value={data.memory.swap_used} max={data.memory.swap_total ?? 1} className="mt-2" />
                    <div dir="ltr" className="mt-2 text-end text-[11.5px] text-muted-foreground">{gb(data.memory.swap_used)} / {gb(data.memory.swap_total)} GB</div>
                  </Panel>
                  <StatTile label="در دسترس" value={<span dir="ltr">{data.memory.total != null && data.memory.used != null ? gb(data.memory.total - data.memory.used) : '—'} GB</span>}
                    hint={`از ${gb(data.memory.total)} GB`} />
                  <StatTile label="cache · buffers" value={<span dir="ltr">{gb(data.memory_cache)} GB</span>} hint="آزادشدنی" />
                  <Panel title="حافظه در طول زمان" bodyClassName="px-5 pb-4">
                    <LineChart height={110} format={v => `${gb(v)} GB`} series={[
                      { label: 'استفاده‌شده', values: data.memory_series.used, color: 'var(--primary)', fill: true },
                      { label: 'cache', values: data.memory_series.cache, color: 'var(--subtle-foreground)', dashed: true },
                      { label: 'swap', values: data.memory_series.swap, color: 'var(--orange)' },
                    ]} />
                    <Legend className="mt-2" items={[
                      { label: 'استفاده‌شده', color: 'var(--primary)' },
                      { label: 'cache', color: 'var(--subtle-foreground)', dashed: true },
                      { label: 'swap', color: 'var(--orange)' },
                    ]} />
                  </Panel>
                </div>
              </section>

              <section id="srv-disk" className="scroll-mt-4">
                <SectionTitle hint="node exporter">دیسک</SectionTitle>
                <div className="grid gap-4 lg:grid-cols-4">
                  <Panel title="فضا به تفکیک mount" bodyClassName="flex flex-col gap-3 px-5 pb-5">
                    {data.disk.mounts.map(m => {
                      const used = m.size - (m.free ?? 0)
                      const share = (used / m.size) * 100
                      return (
                        <div key={m.mount}>
                          <div dir="ltr" className="flex justify-between text-[12px]">
                            <span className="text-muted-foreground">{gb(used)} / {gb(m.size)} GB</span>
                            <span className="font-semibold">{m.mount}</span>
                          </div>
                          <Meter value={share} color={share >= 90 ? 'var(--danger)' : share >= 80 ? 'var(--orange)' : 'var(--primary)'} className="mt-1" />
                        </div>
                      )
                    })}
                    {data.disk.mounts.length === 0 && <span className="text-[12px] text-muted-foreground">—</span>}
                  </Panel>
                  <IoChart title="سرعت خواندن و نوشتن" unit="MB/s" read={data.disk_io.read_mbps} write={data.disk_io.write_mbps} />
                  <IoChart title="تأخیر" unit="ms" read={data.disk_io.read_latency_ms} write={data.disk_io.write_latency_ms} />
                  <IoChart title="IOPS" unit="" read={data.disk_io.read_iops} write={data.disk_io.write_iops} />
                </div>
              </section>

              <section id="srv-network" className="scroll-mt-4">
                <SectionTitle hint="node exporter">شبکه</SectionTitle>
                <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)_minmax(0,0.8fr)]">
                  <Panel bodyClassName="p-0">
                    <table className="w-full text-[12.5px]">
                      <thead><tr className="bg-muted/50 text-[11.5px] text-muted-foreground">
                        {['رابط', 'وضعیت', 'دریافت', 'ارسال'].map(h => <th key={h} className="px-4 py-2.5 text-start font-medium">{h}</th>)}
                      </tr></thead>
                      <tbody>
                        {data.interfaces.map(i => (
                          <tr key={i.device} className="border-t border-border">
                            <td dir="ltr" className="px-4 py-2.5 text-end font-semibold">{i.device}</td>
                            <td className="px-4 py-2.5">
                              {i.up ? <Pill dot tone="success">{i.speed_bps ? `${fa(Math.round(i.speed_bps / 1e9))} Gb/s` : 'وصل'}</Pill>
                                : <Pill dot tone="neutral">قطع</Pill>}
                            </td>
                            <td dir="ltr" className="px-4 py-2.5 text-end">{i.rx_mbps != null ? `${i.rx_mbps.toFixed(1)} Mb/s` : '—'}</td>
                            <td dir="ltr" className="px-4 py-2.5 text-end">{i.tx_mbps != null ? `${i.tx_mbps.toFixed(1)} Mb/s` : '—'}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </Panel>
                  <Panel title="ترافیک (دریافت / ارسال)" bodyClassName="px-5 pb-4">
                    <LineChart height={120} format={v => `${v.toFixed(1)} Mb/s`} series={[
                      { label: 'دریافت', values: data.network_series.rx, color: 'var(--primary)', fill: true },
                      { label: 'ارسال', values: data.network_series.tx, color: 'var(--success)', dashed: true },
                    ]} />
                    <Legend className="mt-2" items={[{ label: 'دریافت', color: 'var(--primary)' }, { label: 'ارسال', color: 'var(--success)', dashed: true }]} />
                  </Panel>
                  <Panel title="خطا و دورریز بسته" bodyClassName="grid grid-cols-2 gap-3 px-5 pb-5 text-[12px]">
                    {([['خطای دریافت', data.network_drops.rx_errors], ['خطای ارسال', data.network_drops.tx_errors],
                       ['دورریز دریافت', data.network_drops.rx_drops], ['دورریز ارسال', data.network_drops.tx_drops]] as const).map(([k, v]) => (
                      <div key={k}>
                        <div className="text-muted-foreground">{k}</div>
                        <div className={cn('mt-0.5 text-[16px] font-bold', (v ?? 0) > 0 && 'text-danger-text')}>{v != null ? `${fa(Math.round(v))}/ساعت` : '—'}</div>
                      </div>
                    ))}
                  </Panel>
                </div>
              </section>

              <section id="srv-containers" className="scroll-mt-4">
                <SectionTitle hint="cAdvisor">کانتینرها</SectionTitle>
                <Panel bodyClassName="p-0">
                  <table className="w-full text-[12.5px]">
                    <thead><tr className="bg-muted/50 text-[11.5px] text-muted-foreground">
                      {['کانتینر', 'روشن از', 'CPU', 'حافظه', 'شبکه'].map(h => <th key={h} className="px-4 py-2.5 text-start font-medium">{h}</th>)}
                    </tr></thead>
                    <tbody>
                      {data.containers.map(c => {
                        const maxMem = Math.max(1, ...data.containers.map(x => x.memory ?? 0))
                        return (
                          <tr key={c.name} className="border-t border-border">
                            <td dir="ltr" className="px-4 py-2.5 text-end font-semibold">{c.name}</td>
                            <td className="px-4 py-2.5"><Pill dot tone="success">{faDuration(c.uptime_s)}</Pill></td>
                            <td className="px-4 py-2.5">
                              <div className="flex items-center gap-2"><Meter value={c.cpu_percent} className="w-28" />
                                <span dir="ltr">{c.cpu_percent != null ? `${c.cpu_percent.toFixed(1)}%` : '—'}</span></div>
                            </td>
                            <td className="px-4 py-2.5">
                              <div className="flex items-center gap-2"><Meter value={c.memory} max={maxMem} color="var(--purple)" className="w-28" />
                                <span dir="ltr">{c.memory != null ? `${gb(c.memory)} GB` : '—'}</span></div>
                            </td>
                            <td dir="ltr" className="px-4 py-2.5 text-end">{c.net_mbps != null ? `${c.net_mbps.toFixed(1)} Mb/s` : '—'}</td>
                          </tr>
                        )
                      })}
                      {data.containers.length === 0 && <tr><td colSpan={5} className="px-4 py-6 text-center text-muted-foreground">cAdvisor روی این سرور کانتینری گزارش نکرد.</td></tr>}
                    </tbody>
                  </table>
                </Panel>
              </section>
            </>
          )}
        </div>
      </div>
    </div>
  )
}

function IoChart({ title, unit, read, write }: { title: string; unit: string; read: (number | null)[]; write: (number | null)[] }) {
  const last = (v: (number | null)[]) => [...v].reverse().find(x => x != null)
  const now = (last(read) ?? 0) + (last(write) ?? 0)
  return (
    <Panel title={title} action={<span dir="ltr" className="text-[13px] font-bold">{now.toFixed(unit === 'ms' ? 1 : 0)} {unit}</span>}
      bodyClassName="px-5 pb-4">
      <LineChart height={100} format={v => `${v.toFixed(1)} ${unit}`} series={[
        { label: 'خواندن', values: read, color: 'var(--success)' },
        { label: 'نوشتن', values: write, color: 'var(--orange)', dashed: true },
      ]} />
      <Legend className="mt-2" items={[{ label: 'خواندن', color: 'var(--success)' }, { label: 'نوشتن', color: 'var(--orange)', dashed: true }]} />
    </Panel>
  )
}

function GpuCard({ gpu: g, series }: { gpu: Gpu; series: Record<string, (number | null)[]> }) {
  const memPct = g.mem_used != null && g.mem_total ? (g.mem_used / g.mem_total) * 100 : null
  const hotCard = (g.temp ?? 0) >= 80
  return (
    <Panel className={hotCard ? 'border-warning/60' : undefined}
      title={<span dir="ltr">GPU{g.index}</span>}
      action={<Pill tone={hotCard ? 'warning' : 'success'}>{hotCard ? 'دمای بالا' : 'عادی'}</Pill>}
      bodyClassName="px-5 pb-5">
      <div className="flex flex-wrap justify-around gap-4 py-2">
        <Gauge value={g.util ?? null} color={loadColour(g.util)} label="استفاده">{g.util != null ? `${Math.round(g.util)}%` : '—'}</Gauge>
        <Gauge value={memPct} color={loadColour(memPct)} label="VRAM">{memPct != null ? `${Math.round(memPct)}%` : '—'}</Gauge>
        <Gauge value={g.temp ?? null} color={tempColour(g.temp)} label="دما">{g.temp != null ? `${Math.round(g.temp)}°` : '—'}</Gauge>
        <Gauge value={g.power != null ? Math.min(100, (g.power / 350) * 100) : null} color={tempColour(g.temp)} label="توان">{g.power != null ? `${Math.round(g.power)}W` : '—'}</Gauge>
      </div>
      <div dir="ltr" className="mt-3 grid grid-cols-4 gap-2 rounded-lg bg-purple-subtle/40 p-3 text-[12px]">
        {([['VRAM', g.mem_used != null ? `${(g.mem_used / 1024).toFixed(0)} / ${((g.mem_total ?? 0) / 1024).toFixed(0)} GB` : '—'],
           ['SM clock', g.sm_clock != null ? `${Math.round(g.sm_clock)} MHz` : '—'],
           ['Mem clock', g.mem_clock != null ? `${Math.round(g.mem_clock)} MHz` : '—'],
           ['ECC / XID', `${g.ecc ?? 0} / ${g.xid ?? 0}`]] as const).map(([k, v]) => (
          <div key={k}><div className="text-muted-foreground">{k}</div><div className="font-bold">{v}</div></div>
        ))}
      </div>
      <div className="mt-4 grid grid-cols-2 gap-4">
        {([['استفاده', 'util', '%', 'var(--purple)'], ['VRAM', 'mem_used', 'MiB', 'var(--purple)'],
           ['دما', 'temp', '°C', 'var(--danger)'], ['توان', 'power', 'W', 'var(--orange)']] as const).map(([label, key, unit, colour]) => (
          <div key={key}>
            <div className="mb-1 text-[11.5px] text-muted-foreground">{label}</div>
            <LineChart height={70} gridLines={2} format={v => `${Math.round(v)} ${unit}`}
              series={[{ label, values: series[key] ?? [], color: colour, fill: true }]} />
          </div>
        ))}
      </div>
    </Panel>
  )
}
