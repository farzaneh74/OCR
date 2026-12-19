import type { ReactNode } from 'react'
import { ChevronDown, X } from 'lucide-react'
import { cn } from '@/lib/utils'
import { fa } from '@/lib/format'
import { Checkbox } from '@/components/ui/checkbox'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { useAuthedImage } from '../hooks/useAuthedImage'

/* ═══════════════════════════════════════════════════════════════════════════
   The small controls the redesign repeats on every page.
   ═══════════════════════════════════════════════════════════════════════════ */

/* ── Segmented control ────────────────────────────────────────────────────── */
/** A grey track with the selected option raised in white and blue - the time
    ranges, the ingest tabs, the document-type switch. */
export function Segmented<T extends string>({ value, onChange, options, className, size = 'md', ariaLabel }: {
  value: T
  onChange: (value: T) => void
  options: { value: T; label: ReactNode }[]
  className?: string
  size?: 'sm' | 'md'
  ariaLabel?: string
}) {
  return (
    <div role="radiogroup" aria-label={ariaLabel}
      className={cn('inline-flex items-center gap-0.5 rounded-lg bg-secondary p-1', className)}>
      {options.map(o => {
        const on = o.value === value
        return (
          <button
            key={o.value}
            type="button"
            role="radio"
            aria-checked={on}
            onClick={() => onChange(o.value)}
            className={cn(
              'inline-flex items-center gap-1.5 rounded-md font-medium whitespace-nowrap transition-colors',
              size === 'sm' ? 'h-7 px-2.5 text-[12px]' : 'h-8 px-3.5 text-[13px]',
              on ? 'bg-card text-primary shadow-xs' : 'text-secondary-foreground hover:text-foreground',
            )}
          >
            {o.label}
          </button>
        )
      })}
    </div>
  )
}

/* ── Filter chips ─────────────────────────────────────────────────────────── */
/** A rounded toggle chip with an optional count; blue outline when on. */
export function Chip({ active, onClick, count, children, onClear, className }: {
  active?: boolean
  onClick?: () => void
  count?: number
  children: ReactNode
  /** Shows an × that clears the filter - the active-filter chips. */
  onClear?: () => void
  className?: string
}) {
  return (
    <button
      type="button"
      onClick={onClear ?? onClick}
      aria-pressed={onClear ? undefined : !!active}
      className={cn(
        'inline-flex h-8 shrink-0 items-center gap-1.5 rounded-full border px-3 text-[12.5px] font-medium whitespace-nowrap transition-colors',
        active
          ? 'border-primary/60 bg-accent text-primary'
          : 'border-border bg-card text-secondary-foreground hover:border-[var(--border-hover)] hover:text-foreground',
        className,
      )}
    >
      {onClear && <X className="size-3.5" aria-label="حذف فیلتر" />}
      {children}
      {count !== undefined && (
        <span className={cn('rounded-full px-1.5 text-[11px] tabular-nums',
          active ? 'bg-primary/10' : 'bg-secondary')}>{fa(count)}</span>
      )}
    </button>
  )
}

/** A chip that opens a checklist - size, contractor, revision. */
export function ChoiceChip({ label, options, selected, onChange, empty = 'گزینه‌ای نیست' }: {
  label: ReactNode
  options: { value: string; label: ReactNode; count?: number }[]
  selected: string[]
  onChange: (next: string[]) => void
  empty?: ReactNode
}) {
  const on = selected.length > 0
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button type="button" aria-haspopup="dialog" className={cn(
          'inline-flex h-8 shrink-0 items-center gap-1.5 rounded-full border px-3 text-[12.5px] font-medium whitespace-nowrap transition-colors',
          on ? 'border-primary/60 bg-accent text-primary'
            : 'border-border bg-card text-secondary-foreground hover:border-[var(--border-hover)] hover:text-foreground',
        )}>
          {label}
          {on && <span className="rounded-full bg-primary/10 px-1.5 text-[11px]">{fa(selected.length)}</span>}
          <ChevronDown className="size-3.5" aria-hidden />
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-60 p-1.5">
        {options.length === 0 && <div className="px-2 py-3 text-center text-[12px] text-muted-foreground">{empty}</div>}
        <div className="max-h-72 overflow-y-auto">
          {options.map(o => {
            const checked = selected.includes(o.value)
            return (
              <label key={o.value} className="flex cursor-pointer items-center gap-2.5 rounded-md px-2 py-1.5 text-[13px] hover:bg-muted">
                <Checkbox checked={checked} onCheckedChange={() =>
                  onChange(checked ? selected.filter(v => v !== o.value) : [...selected, o.value])} />
                <span className="min-w-0 flex-1 truncate">{o.label}</span>
                {o.count !== undefined && <span className="text-[11px] text-muted-foreground tabular-nums">{fa(o.count)}</span>}
              </label>
            )
          })}
        </div>
        {on && (
          <button type="button" onClick={() => onChange([])}
            className="mt-1 w-full rounded-md px-2 py-1.5 text-start text-[12px] text-primary hover:bg-muted">
            پاک کردن
          </button>
        )}
      </PopoverContent>
    </Popover>
  )
}

/* ── Avatars ──────────────────────────────────────────────────────────────── */
const HUES = ['bg-accent text-primary', 'bg-success-subtle text-success-text',
  'bg-orange-subtle text-orange-text', 'bg-purple-subtle text-purple-text',
  'bg-info-subtle text-info-text']

/** A person: their picture when they have one, else the first letter of their
    name on a tint that stays the same for them everywhere. */
export function UserAvatar({ name, url, size = 36, className, solid }: {
  name: string | null | undefined
  url?: string | null
  size?: number
  className?: string
  /** The signed-in user's own, in the brand blue. */
  solid?: boolean
}) {
  const { url: src } = useAuthedImage(url ?? null)
  const text = (name || '؟').trim()
  const hue = HUES[[...text].reduce((s, ch) => s + ch.charCodeAt(0), 0) % HUES.length]
  return (
    <span
      className={cn('inline-grid shrink-0 place-items-center overflow-hidden rounded-full font-bold',
        solid ? 'bg-primary text-primary-foreground' : hue, className)}
      style={{ width: size, height: size, fontSize: Math.max(11, size * 0.4) }}
      aria-hidden
    >
      {src ? <img src={src} alt="" className="size-full object-cover" /> : text.slice(0, 1).toUpperCase()}
    </span>
  )
}
