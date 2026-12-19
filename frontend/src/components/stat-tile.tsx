import type { ReactNode } from 'react'
import type { LucideIcon } from 'lucide-react'
import { cn } from '@/lib/utils'
import { TONE, type Tone } from '@/components/pill'
import { Skeleton } from '@/components/ui/skeleton'
import { Sparkline } from '@/components/charts'

/* ═══════════════════════════════════════════════════════════════════════════
   One number on a white tile: a tinted icon, a grey label, the value large,
   and under it a hint or a change. Optionally a sparkline beside the value,
   and optionally a button - then it filters or navigates, and `active` draws
   the selection ring the archive's tiles use.
   ═══════════════════════════════════════════════════════════════════════════ */
export function StatTile({
  icon: Icon, tone = 'primary', label, value, hint, spark, sparkColor, onClick, active,
  loading, className, valueClassName,
}: {
  icon?: LucideIcon
  tone?: Tone
  label: ReactNode
  value: ReactNode
  hint?: ReactNode
  spark?: (number | null)[]
  sparkColor?: string
  onClick?: () => void
  active?: boolean
  loading?: boolean
  className?: string
  valueClassName?: string
}) {
  const body = (
    <>
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <div className="text-[12.5px] text-muted-foreground">{label}</div>
          {loading
            ? <Skeleton className="mt-2 h-7 w-20" />
            : <div className={cn('mt-1.5 text-[24px] leading-none font-bold tracking-tight tabular-nums', valueClassName)}>{value}</div>}
        </div>
        {Icon && (
          <span className={cn('grid size-11 shrink-0 place-items-center rounded-xl', TONE[tone].soft, TONE[tone].text)}>
            <Icon className="size-5" />
          </span>
        )}
      </div>
      {(hint || spark) && (
        <div className="mt-3 flex items-end gap-3">
          {hint && <div className="min-w-0 flex-1 text-[12px] text-muted-foreground">{hint}</div>}
          {spark && spark.length > 1 && (
            <Sparkline values={spark} color={sparkColor ?? 'var(--primary)'} className="h-8 w-28 shrink-0" />
          )}
        </div>
      )}
    </>
  )
  const frame = cn(
    'block rounded-2xl border bg-card p-5 text-start shadow-xs transition',
    active ? 'border-primary ring-3 ring-primary/15' : 'border-border',
    onClick && 'cursor-pointer hover:border-[var(--border-hover)] hover:shadow-sm',
    className,
  )
  if (!onClick) return <div className={frame}>{body}</div>
  return (
    <button type="button" onClick={onClick} aria-pressed={active} className={cn(frame, 'w-full')}>
      {body}
    </button>
  )
}

/** A change against the period before: ▲ green when good, ▼ red when bad. */
export function Delta({ value, suffix, good = 'up', children }: {
  value: number
  suffix?: ReactNode
  /** Which direction is good news. */
  good?: 'up' | 'down'
  children?: ReactNode
}) {
  const up = value >= 0
  const positive = (up && good === 'up') || (!up && good === 'down')
  return (
    <span className={cn('inline-flex items-center gap-0.5 rounded-full px-2 py-0.5 text-[11.5px] font-semibold',
      positive ? 'bg-success-subtle text-success-text' : 'bg-danger-subtle text-danger-text')}>
      <span aria-hidden className="text-[8px]">{up ? '▲' : '▼'}</span>
      {children}
      {suffix}
    </span>
  )
}
