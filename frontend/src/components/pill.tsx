import { cn } from '@/lib/utils'

/* ═══════════════════════════════════════════════════════════════════════════
   A status, said with a hue and a word - never the hue alone.

   The NeginDS status palette: each tone is a subtle background with text dark
   enough to read on it. `dot` puts the hue in a dot before the word instead,
   which is how the design writes a state in a table column («● فعال»).
   ═══════════════════════════════════════════════════════════════════════════ */
export type Tone =
  'success' | 'warning' | 'danger' | 'info' | 'primary' | 'neutral' | 'purple' | 'orange'

export const TONE: Record<Tone, { pill: string; dot: string; text: string; soft: string }> = {
  success: { pill: 'bg-success-subtle text-success-text', dot: 'bg-success', text: 'text-success-text', soft: 'bg-success-subtle' },
  warning: { pill: 'bg-warning-subtle text-warning-text', dot: 'bg-warning', text: 'text-warning-text', soft: 'bg-warning-subtle' },
  danger: { pill: 'bg-danger-subtle text-danger-text', dot: 'bg-danger', text: 'text-danger-text', soft: 'bg-danger-subtle' },
  info: { pill: 'bg-info-subtle text-info-text', dot: 'bg-info', text: 'text-info-text', soft: 'bg-info-subtle' },
  primary: { pill: 'bg-accent text-primary', dot: 'bg-primary', text: 'text-primary', soft: 'bg-accent' },
  neutral: { pill: 'bg-secondary text-secondary-foreground', dot: 'bg-subtle-foreground', text: 'text-muted-foreground', soft: 'bg-secondary' },
  purple: { pill: 'bg-purple-subtle text-purple-text', dot: 'bg-purple', text: 'text-purple-text', soft: 'bg-purple-subtle' },
  orange: { pill: 'bg-orange-subtle text-orange-text', dot: 'bg-orange', text: 'text-orange-text', soft: 'bg-orange-subtle' },
}

export function Pill({ tone = 'neutral', dot, className, children, ...props }:
  React.ComponentProps<'span'> & { tone?: Tone; dot?: boolean }) {
  if (dot) {
    return (
      <span className={cn('inline-flex items-center gap-1.5 text-[12.5px] font-medium whitespace-nowrap',
        TONE[tone].text, className)} {...props}>
        <span aria-hidden className={cn('size-1.5 shrink-0 rounded-full', TONE[tone].dot)} />
        {children}
      </span>
    )
  }
  return (
    <span
      className={cn(
        'inline-flex h-[22px] items-center gap-1 rounded-full px-2.5 text-[11.5px] font-medium whitespace-nowrap',
        TONE[tone].pill, className,
      )}
      {...props}
    >
      {children}
    </span>
  )
}

/** A bare coloured dot, for a menu item or a legend. */
export function Dot({ tone, className }: { tone: Tone; className?: string }) {
  return <span aria-hidden className={cn('inline-block size-2 shrink-0 rounded-full', TONE[tone].dot, className)} />
}

/** A count in a small grey pill - the tree's and the menu's. */
export function CountPill({ value, className }: { value: string | number; className?: string }) {
  return (
    <span className={cn(
      'inline-flex h-5 min-w-6 shrink-0 items-center justify-center rounded-full bg-secondary px-1.5 text-[10.5px] font-semibold text-muted-foreground tabular-nums',
      className,
    )}>{value}</span>
  )
}
