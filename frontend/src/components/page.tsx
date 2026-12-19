import { Fragment, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { ChevronLeft } from 'lucide-react'
import { cn } from '@/lib/utils'

/* ═══════════════════════════════════════════════════════════════════════════
   The frame every panel page shares: a white header bar - optional breadcrumb,
   title, a grey line under it, actions at the inline end - over a scrolling
   body on the grey page background.
   ═══════════════════════════════════════════════════════════════════════════ */

export interface Crumb { label: ReactNode; to?: string }

export function PageHeader({ title, subtitle, crumbs, actions, badge, children, className }: {
  title: ReactNode
  subtitle?: ReactNode
  crumbs?: Crumb[]
  actions?: ReactNode
  /** Beside the title - «مدیر سامانه», a state pill. */
  badge?: ReactNode
  /** Under the title row: a switcher, chips. */
  children?: ReactNode
  className?: string
}) {
  return (
    <header className={cn('shrink-0 border-b border-border bg-card px-7 pt-4 pb-4', className)}>
      <div className="flex flex-wrap items-start gap-4">
        <div className="min-w-0 flex-1">
          {crumbs && crumbs.length > 0 && (
            <nav aria-label="مسیر" className="mb-1 flex flex-wrap items-center gap-1 text-[12px] text-muted-foreground">
              {crumbs.map((c, i) => (
                <Fragment key={i}>
                  {i > 0 && <ChevronLeft className="size-3 opacity-60" aria-hidden />}
                  {c.to
                    ? <Link to={c.to} className="hover:text-foreground">{c.label}</Link>
                    : <span>{c.label}</span>}
                </Fragment>
              ))}
            </nav>
          )}
          <div className="flex flex-wrap items-center gap-2.5">
            <h1 className="m-0 text-[21px] leading-tight font-bold tracking-tight">{title}</h1>
            {badge}
          </div>
          {subtitle && <p className="mt-1.5 mb-0 text-[12.5px] text-muted-foreground">{subtitle}</p>}
        </div>
        {actions && <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div>}
      </div>
      {children && <div className="mt-3.5">{children}</div>}
    </header>
  )
}

/** The page frame: header, then a scrolling body. */
export function Page({ header, children, className, bodyClassName, maxWidth = 'max-w-[1240px]' }: {
  header: ReactNode
  children: ReactNode
  className?: string
  bodyClassName?: string
  maxWidth?: string
}) {
  return (
    <div className={cn('flex h-full min-h-0 flex-col', className)}>
      {header}
      <div className="scrollport min-h-0 flex-1 overflow-y-auto">
        <div className={cn('mx-auto w-full px-7 pt-6 pb-14', maxWidth, bodyClassName)}>{children}</div>
      </div>
    </div>
  )
}

/** A white panel with an optional header row: title, hint, and an action. */
export function Panel({ title, hint, action, children, className, bodyClassName, id, footer }: {
  title?: ReactNode
  hint?: ReactNode
  action?: ReactNode
  children?: ReactNode
  className?: string
  bodyClassName?: string
  id?: string
  footer?: ReactNode
}) {
  return (
    <section id={id} className={cn('overflow-hidden rounded-2xl border border-border bg-card shadow-xs', className)}>
      {(title || action) && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 px-5 pt-4 pb-3">
          {title && <h2 className="m-0 text-[15px] font-bold">{title}</h2>}
          {hint && <span className="text-[12px] text-muted-foreground">{hint}</span>}
          {action && <div className="ms-auto flex items-center gap-2">{action}</div>}
        </div>
      )}
      <div className={bodyClassName}>{children}</div>
      {footer && <div className="border-t border-border px-5 py-3">{footer}</div>}
    </section>
  )
}

/** A heading between groups of panels, with a grey note beside it. */
export function SectionTitle({ children, hint, className }: {
  children: ReactNode; hint?: ReactNode; className?: string
}) {
  return (
    <div className={cn('mb-3 flex items-baseline gap-2', className)}>
      <h2 className="m-0 text-[15px] font-bold">{children}</h2>
      {hint && <span className="text-[12px] text-muted-foreground">{hint}</span>}
    </div>
  )
}
