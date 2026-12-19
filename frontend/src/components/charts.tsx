import { useId, useMemo, useRef, useState, type ReactNode } from 'react'
import { cn } from '@/lib/utils'

/* ═══════════════════════════════════════════════════════════════════════════
   The panel's charts - small, dependency-free SVG and HTML.

   The rules they follow (the dataviz method, with NeginDS supplying the hues):
     · thin marks: 2px lines, a light area under the first series at most;
     · a second series is told apart by a dashed line as well as by its hue;
     · one y-axis, starting at zero;
     · every chart with two or more series carries a legend, and every line
       chart answers a hover with a crosshair and the values at that point;
     · text is in text colours - the series hue is on the mark and its swatch.

   Lines are drawn in a stretched viewBox with non-scaling strokes, so a chart
   fills whatever width its card gives it without a resize observer; anything
   that must stay round (markers, the hover readout) is HTML on top, placed in
   percentages.
   ═══════════════════════════════════════════════════════════════════════════ */

export interface Series {
  label: string
  values: (number | null)[]
  color: string
  dashed?: boolean
  /** A light area under the line. The first series only, as a rule. */
  fill?: boolean
}

const W = 600

function extent(series: Series[], yMax?: number): number {
  const top = Math.max(0, ...series.flatMap(s => s.values.filter((v): v is number => v != null)))
  return yMax ?? (top > 0 ? top * 1.15 : 1)
}

function points(values: (number | null)[], height: number, max: number): [number, number][] {
  const n = values.length
  return values.map((v, i) => [
    n <= 1 ? W / 2 : (i / (n - 1)) * W,
    v == null ? NaN : height - (Math.max(0, v) / max) * height,
  ] as [number, number])
}

/* A smooth path through the points (monotone-ish cubic), skipping gaps. */
function linePath(pts: [number, number][]): string {
  let d = ''
  let started = false
  pts.forEach(([x, y], i) => {
    if (Number.isNaN(y)) { started = false; return }
    if (!started) { d += `M${x},${y}`; started = true; return }
    const [px, py] = pts[i - 1]
    const cx = (px + x) / 2
    d += ` C${cx},${py} ${cx},${y} ${x},${y}`
  })
  return d
}

function areaPath(pts: [number, number][], height: number): string {
  const valid = pts.filter(([, y]) => !Number.isNaN(y))
  if (valid.length < 2) return ''
  return `${linePath(valid)} L${valid[valid.length - 1][0]},${height} L${valid[0][0]},${height} Z`
}

/* ── Sparkline ────────────────────────────────────────────────────────────── */
/** Decorative: the tile beside it carries the number. */
export function Sparkline({ values, color = 'var(--primary)', className, fill = true }: {
  values: (number | null)[]; color?: string; className?: string; fill?: boolean
}) {
  const id = useId()
  const h = 40
  const max = extent([{ label: '', values, color }])
  const pts = points(values, h - 2, max).map(([x, y]) => [x, y + 1] as [number, number])
  return (
    <svg viewBox={`0 0 ${W} ${h}`} preserveAspectRatio="none" aria-hidden className={cn('block', className)}>
      {fill && (
        <>
          <defs>
            <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0" stopColor={color} stopOpacity="0.18" />
              <stop offset="1" stopColor={color} stopOpacity="0" />
            </linearGradient>
          </defs>
          <path d={areaPath(pts, h)} fill={`url(#${id})`} />
        </>
      )}
      <path d={linePath(pts)} fill="none" stroke={color} strokeWidth="2" vectorEffect="non-scaling-stroke"
        strokeLinecap="round" />
    </svg>
  )
}

/* ── Line chart ───────────────────────────────────────────────────────────── */
export function LineChart({
  series, labels, height = 200, yMax, format = v => String(Math.round(v)), marker, className,
  gridLines = 4, ariaLabel,
}: {
  series: Series[]
  /** One per point - the x axis and the hover readout. */
  labels?: string[]
  height?: number
  yMax?: number
  format?: (v: number) => string
  /** Index of a point on the first series to circle - the peak, say. */
  marker?: number
  className?: string
  gridLines?: number
  ariaLabel?: string
}) {
  const id = useId()
  const box = useRef<HTMLDivElement>(null)
  const [hover, setHover] = useState<number | null>(null)
  const max = extent(series, yMax)
  const n = Math.max(0, ...series.map(s => s.values.length))
  const xPct = (i: number) => (n <= 1 ? 50 : (i / (n - 1)) * 100)

  const onMove = (e: React.MouseEvent) => {
    const rect = box.current?.getBoundingClientRect()
    if (!rect || n === 0) return
    // The chart reads left to right whatever the page's direction.
    const ratio = Math.min(1, Math.max(0, (e.clientX - rect.left) / rect.width))
    setHover(Math.round(ratio * (n - 1)))
  }

  const first = series[0]
  const markerValue = marker != null && first ? first.values[marker] : null

  return (
    <div className={cn('w-full', className)} dir="ltr">
      <div
        ref={box}
        className="relative"
        style={{ height }}
        onMouseMove={onMove}
        onMouseLeave={() => setHover(null)}
        role="img"
        aria-label={ariaLabel ?? series.map(s => s.label).join(' · ')}
      >
        {/* Recessive grid - horizontal hairlines only. */}
        {Array.from({ length: gridLines + 1 }, (_, i) => (
          <div key={i} aria-hidden className="absolute inset-x-0 border-t border-border/70"
            style={{ top: `${(i / gridLines) * 100}%` }} />
        ))}
        <svg viewBox={`0 0 ${W} ${height}`} preserveAspectRatio="none" aria-hidden
          className="absolute inset-0 h-full w-full overflow-visible">
          <defs>
            <linearGradient id={id} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0" stopColor={first?.color} stopOpacity="0.16" />
              <stop offset="1" stopColor={first?.color} stopOpacity="0.02" />
            </linearGradient>
          </defs>
          {series.map((s, i) => {
            const pts = points(s.values, height, max)
            return (
              <g key={s.label}>
                {s.fill && i === 0 && <path d={areaPath(pts, height)} fill={`url(#${id})`} />}
                <path d={linePath(pts)} fill="none" stroke={s.color} strokeWidth="2"
                  strokeDasharray={s.dashed ? '5 5' : undefined} strokeLinecap="round"
                  vectorEffect="non-scaling-stroke" />
              </g>
            )
          })}
        </svg>
        {markerValue != null && first && (
          <span aria-hidden className="absolute size-3 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 bg-card"
            style={{ left: `${xPct(marker!)}%`, top: `${100 - (markerValue / max) * 100}%`, borderColor: first.color }} />
        )}
        {hover != null && (
          <>
            <div aria-hidden className="pointer-events-none absolute inset-y-0 w-px bg-foreground/25"
              style={{ left: `${xPct(hover)}%` }} />
            {series.map(s => s.values[hover] != null && (
              <span key={s.label} aria-hidden
                className="pointer-events-none absolute size-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-card"
                style={{ left: `${xPct(hover)}%`, top: `${100 - ((s.values[hover] as number) / max) * 100}%`, background: s.color }} />
            ))}
            <div className="pointer-events-none absolute top-1 z-10 min-w-28 rounded-lg border border-border bg-popover px-2.5 py-2 text-[11.5px] shadow-md"
              style={xPct(hover) > 60
                ? { right: `${100 - xPct(hover)}%`, marginRight: 10 }
                : { left: `${xPct(hover)}%`, marginLeft: 10 }}>
              {labels?.[hover] && <div className="mb-1 font-semibold text-foreground">{labels[hover]}</div>}
              {series.map(s => (
                <div key={s.label} className="flex items-center gap-1.5 text-muted-foreground">
                  <span className="h-0.5 w-3 rounded" style={{ background: s.color }} />
                  <span className="flex-1">{s.label}</span>
                  <span className="font-semibold text-foreground tabular-nums">
                    {s.values[hover] == null ? '—' : format(s.values[hover] as number)}
                  </span>
                </div>
              ))}
            </div>
          </>
        )}
      </div>
      {labels && labels.length > 1 && (
        <div className="mt-1.5 flex justify-between text-[10.5px] text-subtle-foreground">
          <span>{labels[0]}</span>
          {labels.length > 2 && <span>{labels[Math.floor((labels.length - 1) / 2)]}</span>}
          <span>{labels[labels.length - 1]}</span>
        </div>
      )}
    </div>
  )
}

/* ── Legend ───────────────────────────────────────────────────────────────── */
export function Legend({ items, className }: {
  items: { label: ReactNode; color: string; dashed?: boolean; square?: boolean }[]
  className?: string
}) {
  return (
    <ul className={cn('m-0 flex list-none flex-wrap items-center gap-x-4 gap-y-1 p-0 text-[12px] text-muted-foreground', className)}>
      {items.map((item, i) => (
        <li key={i} className="flex items-center gap-1.5">
          {item.square
            ? <span aria-hidden className="size-2.5 rounded-[3px]" style={{ background: item.color }} />
            : <span aria-hidden className="w-4 border-t-2" style={{ borderColor: item.color, borderStyle: item.dashed ? 'dashed' : 'solid' }} />}
          {item.label}
        </li>
      ))}
    </ul>
  )
}

/* ── Donut ────────────────────────────────────────────────────────────────── */
export function Donut({ segments, size = 128, thickness = 14, children, ariaLabel }: {
  segments: { label: string; value: number; color: string }[]
  size?: number
  thickness?: number
  children?: ReactNode
  ariaLabel?: string
}) {
  const r = (size - thickness) / 2
  const c = 2 * Math.PI * r
  const total = segments.reduce((s, x) => s + x.value, 0)
  const visible = segments.filter(s => s.value > 0)
  // A 2px surface gap between segments, as long as there is more than one.
  const gap = visible.length > 1 ? 2 : 0
  let offset = 0
  return (
    <div className="relative shrink-0" style={{ width: size, height: size }} role="img"
      aria-label={ariaLabel ?? segments.map(s => `${s.label}: ${s.value}`).join('، ')}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} className="-rotate-90">
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--secondary)" strokeWidth={thickness} />
        {total > 0 && visible.map(s => {
          const len = (s.value / total) * c
          const dash = Math.max(0, len - gap)
          const el = (
            <circle key={s.label} cx={size / 2} cy={size / 2} r={r} fill="none" stroke={s.color}
              strokeWidth={thickness} strokeDasharray={`${dash} ${c - dash}`} strokeDashoffset={-offset}>
              <title>{`${s.label}: ${s.value}`}</title>
            </circle>
          )
          offset += len
          return el
        })}
      </svg>
      <div className="absolute inset-0 grid place-items-center text-center">{children}</div>
    </div>
  )
}

/* ── Gauge (one value, 0–100) ─────────────────────────────────────────────── */
export function Gauge({ value, color = 'var(--primary)', size = 76, thickness = 8, label, children }: {
  value: number | null
  color?: string
  size?: number
  thickness?: number
  label?: ReactNode
  children?: ReactNode
}) {
  const r = (size - thickness) / 2
  const c = 2 * Math.PI * r
  const v = Math.max(0, Math.min(100, value ?? 0))
  return (
    <div className="flex flex-col items-center gap-1.5">
      <div className="relative" style={{ width: size, height: size }}>
        <svg width={size} height={size} className="-rotate-90" aria-hidden>
          <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke="var(--secondary)" strokeWidth={thickness} />
          {value != null && (
            <circle cx={size / 2} cy={size / 2} r={r} fill="none" stroke={color} strokeWidth={thickness}
              strokeLinecap="round" strokeDasharray={`${(v / 100) * c} ${c}`} />
          )}
        </svg>
        <div className="absolute inset-0 grid place-items-center text-[14px] font-bold tabular-nums" dir="ltr">
          {children}
        </div>
      </div>
      {label && <div className="text-[11.5px] text-muted-foreground">{label}</div>}
    </div>
  )
}

/* ── Bars ─────────────────────────────────────────────────────────────────── */
/** Stacked columns; each bar's title reads its parts out on hover. */
export function StackedBars({ bars, height = 140, className }: {
  bars: { label: string; segments: { label: string; value: number; color: string }[] }[]
  height?: number
  className?: string
}) {
  const max = Math.max(1, ...bars.map(b => b.segments.reduce((s, x) => s + x.value, 0)))
  return (
    <div dir="ltr" className={cn('flex items-end gap-[3px]', className)} style={{ height }}>
      {bars.map((bar, i) => {
        const total = bar.segments.reduce((s, x) => s + x.value, 0)
        return (
          <div key={i} className="flex min-w-0 flex-1 flex-col-reverse gap-[2px]"
            style={{ height: `${(total / max) * 100}%` }}
            title={[bar.label, ...bar.segments.map(s => `${s.label}: ${s.value}`)].join('\n')}>
            {bar.segments.filter(s => s.value > 0).map((s, j, list) => (
              <div key={j} style={{ flexGrow: s.value, background: s.color }}
                className={cn('min-h-[2px]', j === list.length - 1 && 'rounded-t-[3px]')} />
            ))}
          </div>
        )
      })}
    </div>
  )
}

/** A single-series column chart - a histogram, a distribution. */
export function Columns({ values, color = 'var(--primary)', height = 140, highlight, labels, className }: {
  values: number[]
  color?: string
  height?: number
  /** Index of a bar drawn in the danger hue - the slowest bin, say. */
  highlight?: number
  labels?: string[]
  className?: string
}) {
  const max = Math.max(1, ...values)
  return (
    <div dir="ltr" className={cn('flex items-end gap-[4px]', className)} style={{ height }}>
      {values.map((v, i) => (
        <div key={i} className="min-w-0 flex-1 rounded-t-[4px]"
          title={labels?.[i] ? `${labels[i]}: ${v}` : String(v)}
          style={{ height: `${Math.max(v > 0 ? 3 : 1.5, (v / max) * 100)}%`,
                   background: i === highlight ? 'var(--danger)' : color,
                   opacity: v > 0 ? 1 : 0.35 }} />
      ))}
    </div>
  )
}

/* ── Heatmap ──────────────────────────────────────────────────────────────── */
export function Heatmap({ rows, color = 'var(--primary)', className }: {
  rows: { label: string; values: (number | null)[] }[]
  color?: string
  className?: string
}) {
  const max = useMemo(() => Math.max(1, ...rows.flatMap(r => r.values.map(v => v ?? 0))), [rows])
  return (
    <div dir="ltr" className={cn('flex flex-col gap-[3px]', className)}>
      {rows.map(row => (
        <div key={row.label} className="flex items-center gap-2">
          <div className="flex flex-1 gap-[3px]">
            {row.values.map((v, i) => (
              <div key={i} className="h-4 min-w-0 flex-1 rounded-[3px]" title={`${row.label}: ${v ?? 0}`}
                style={{ background: color, opacity: v ? 0.12 + 0.88 * (v / max) : 0.06 }} />
            ))}
          </div>
          <span className="w-9 shrink-0 text-end text-[10.5px] text-muted-foreground tabular-nums">{row.label}</span>
        </div>
      ))}
    </div>
  )
}

/** A horizontal meter - a mount's fill, a stage's share. */
export function Meter({ value, max = 100, color = 'var(--primary)', className }: {
  value: number | null; max?: number; color?: string; className?: string
}) {
  const pct = value == null || max <= 0 ? 0 : Math.max(0, Math.min(100, (value / max) * 100))
  return (
    <div className={cn('h-1.5 w-full overflow-hidden rounded-full bg-secondary', className)} dir="ltr">
      <div className="h-full rounded-full" style={{ width: `${pct}%`, background: color }} />
    </div>
  )
}
