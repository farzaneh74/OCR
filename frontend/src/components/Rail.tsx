import { useCallback, useEffect, useState, type ReactNode } from 'react'
import { NavLink, useLocation, useNavigate } from 'react-router-dom'
import {
  Activity, BadgeCheck, ChevronsLeft, ChevronsRight, FolderClosed, History,
  LayoutGrid, LogOut, Moon, ShieldAlert, Sun, TriangleAlert, Upload, UserRound, Users,
} from 'lucide-react'
import { ProductMark } from '@/components/brand/product-mark'
import { UserAvatar } from '@/components/controls'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel,
  DropdownMenuSeparator, DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { useThemeContext } from '@/components/theme-provider'
import { atLeast, roleLabel } from '@/lib/roles'
import { fa } from '@/lib/format'
import { cn } from '@/lib/utils'
import { useAuthStore } from '../store/auth'
import { useCollapsed, useShell } from '../store/shell'
import { systemApi } from '../services/api'
import QueueDialog from './QueueDialog'

/* ═══════════════════════════════════════════════════════════════════════════
   The main menu - the only dark surface in the panel (NeginDS bg/inverse).

   Three groups, each shown to the roles that can use what is in it:

     کار با اسناد   everyone sees everything here, including the set-aside
                    worklist - READ-only below admin, since the API still
                    refuses a viewer's retry or delete. Ingest alone is the
                    technical expert's (admin and above): it queues unbounded
                    GPU pipeline work, not just a read.
     مدیریت         the roster, hidden from viewers; read-only below
                    superadmin, which alone may create, edit or deactivate
                    an account.
     پایش           the IT expert's (superadmin): monitoring, services, runs

   Hiding an entry is tidiness, not access control: `RequireRole` in App.tsx
   is what a typed URL meets, and the API is what decides.

   Open it is 248px with labels; collapsed, 72px of icons with the counts as
   red pills on them. The queue card under the menu is the reason to keep an
   eye on it during a long import.
   ═══════════════════════════════════════════════════════════════════════════ */

type Badge = 'rejected' | 'services'

interface Item {
  to: string
  label: string
  Icon: typeof Users
  badge?: Badge
  /** Active on its own path only, not on paths below it. */
  exact?: boolean
}

interface Group { label: string; items: Item[] }

function groupsFor(role: string | undefined): Group[] {
  const admin = atLeast(role, 'admin')
  const superadmin = atLeast(role, 'superadmin')
  const work: Item[] = [
    { to: '/dashboard', label: 'میز کار', Icon: LayoutGrid },
    { to: '/browse', label: 'آرشیو اسناد', Icon: FolderClosed },
    { to: '/final-review', label: 'اسناد بازنگری نهایی', Icon: BadgeCheck },
  ]
  if (admin) {
    work.push({ to: '/ingest', label: 'ورود اسناد', Icon: Upload })
  }
  work.push({ to: '/rejected', label: 'کنارگذاشته‌شده', Icon: TriangleAlert, badge: 'rejected' })
  work.push({ to: '/issues', label: 'وضعیت و هشدارها', Icon: ShieldAlert })
  work.push({ to: '/activity', label: 'تاریخچه فعالیت', Icon: History })
  const groups: Group[] = [{ label: 'کار با اسناد', items: work }]
  if (admin) {
    groups.push({ label: 'مدیریت', items: [
      { to: '/users', label: 'کاربران', Icon: Users },
    ] })
  }
  if (superadmin) {
    groups.push({ label: 'پایش', items: [
      { to: '/status', label: 'وضعیت سرویس‌ها', Icon: Activity, badge: 'services' },
    ] })
  }
  return groups
}

/** Everything the menu's badges and queue card show, polled. */
function useRailData(role: string | undefined) {
  const superadmin = atLeast(role, 'superadmin')
  const [queue, setQueue] = useState({ queued: 0, ready: 0, total: 0, rejected: 0 })
  const [down, setDown] = useState(0)

  const loadStats = useCallback(() => systemApi.stats()
    .then(r => {
      const v = r.data.revisions
      setQueue({ queued: v.pending + v.processing, ready: v.ready, total: v.total,
                 rejected: v.dirty + v.failed })
    })
    .catch(() => {}), [])

  useEffect(() => {
    loadStats()
    const timer = setInterval(loadStats, 10_000)
    return () => clearInterval(timer)
  }, [loadStats])

  // A red dot on وضعیت سرویس‌ها while a model or store is down.
  useEffect(() => {
    if (!superadmin) return
    const load = () => {
      systemApi.services(false)
        .then(r => setDown(r.data.services.filter(s => s.status === 'down').length))
        .catch(() => {})
    }
    load()
    const timer = setInterval(load, 60_000)
    return () => clearInterval(timer)
  }, [superadmin])

  return { queue, down, reloadQueue: loadStats }
}

export default function Rail({ mobile = false }: { mobile?: boolean }) {
  const { user, logout } = useAuthStore()
  const { resolvedTheme, toggle: toggleTheme } = useThemeContext()
  const navigate = useNavigate()
  const { pathname } = useLocation()
  const collapsedPref = useCollapsed()
  const toggle = useShell(s => s.toggle)
  const setMobileOpen = useShell(s => s.setMobileOpen)
  const collapsed = mobile ? false : collapsedPref
  const { queue, down, reloadQueue } = useRailData(user?.role)
  const groups = groupsFor(user?.role)
  const [queueOpen, setQueueOpen] = useState(false)

  const counts: Record<Badge, ReactNode> = {
    rejected: queue.rejected > 0 ? (queue.rejected > 999 ? '۹۹۹+' : fa(queue.rejected)) : null,
    services: null,
  }
  const dots: Partial<Record<Badge, string>> = {
    services: down > 0 ? 'bg-danger' : undefined,
  }
  const dotLabel: Partial<Record<Badge, string>> = {
    services: down > 0 ? `${fa(down)} سرویس در دسترس نیست` : undefined,
  }
  const progress = queue.total ? Math.round((queue.ready / queue.total) * 100) : 0
  const isActive = (item: Item) => item.exact ? pathname === item.to
    : pathname === item.to || pathname.startsWith(`${item.to}/`)

  return (
    <aside
      aria-label="منوی اصلی"
      data-sidebar="sidebar"
      data-collapsed={collapsed || undefined}
      className={cn(
        'flex h-full shrink-0 flex-col border-e border-sidebar-border bg-sidebar text-sidebar-foreground transition-[width] duration-200',
        collapsed ? 'w-[72px]' : 'w-[248px]',
      )}
    >
      {/* ── Brand ─────────────────────────────────────────────────────────── */}
      <div className={cn('flex shrink-0 items-center gap-2.5 pt-5 pb-4', collapsed ? 'justify-center px-2' : 'px-4')}>
        <button type="button" onClick={() => (collapsed ? toggle() : navigate('/dashboard'))}
          aria-label={collapsed ? 'باز کردن منو' : 'میز کار'} className="shrink-0 rounded-lg">
          <ProductMark size={40} />
        </button>
        {!collapsed && (
          <>
            <div className="min-w-0 flex-1">
              <div className="truncate text-[13.5px] leading-5 font-bold text-foreground">مرکز اسناد هوشمند</div>
              <div className="truncate text-[11px] text-sidebar-muted">تبدیل اسناد تصویری به داده</div>
            </div>
            {!mobile && (
              <Tooltip>
                <TooltipTrigger asChild>
                  <button type="button" onClick={toggle} aria-label="جمع کردن منو"
                    className="grid size-7 shrink-0 place-items-center rounded-md text-sidebar-muted hover:bg-sidebar-accent hover:text-sidebar-accent-foreground">
                    <ChevronsRight className="size-4" />
                  </button>
                </TooltipTrigger>
                <TooltipContent side="left">جمع کردن منو</TooltipContent>
              </Tooltip>
            )}
          </>
        )}
      </div>

      {/* ── Groups ────────────────────────────────────────────────────────── */}
      <nav className="min-h-0 flex-1 overflow-y-auto px-3 pb-3">
        {groups.map((group, gi) => (
          <div key={group.label} className={cn(gi > 0 && (collapsed ? 'mt-3 border-t border-sidebar-border pt-3' : 'mt-4'))}>
            {!collapsed && (
              <div className="px-2 pb-2 text-[11px] font-medium text-sidebar-muted">{group.label}</div>
            )}
            {collapsed && gi === 0 && <div className="mx-2 mb-3 border-t border-sidebar-border" />}
            <ul className="m-0 flex list-none flex-col gap-1 p-0">
              {group.items.map(item => {
                const active = isActive(item)
                const count = item.badge ? counts[item.badge] : null
                const dot = item.badge ? dots[item.badge] : undefined
                const link = (
                  <NavLink
                    to={item.to}
                    onClick={() => mobile && setMobileOpen(false)}
                    aria-current={active ? 'page' : undefined}
                    aria-label={collapsed ? item.label : undefined}
                    className={cn(
                      'group relative flex items-center rounded-lg transition-colors',
                      collapsed ? 'mx-auto size-11 justify-center' : 'h-10 gap-3 px-3',
                      active
                        ? 'bg-accent font-semibold text-primary'
                        : 'text-sidebar-foreground hover:bg-sidebar-accent hover:text-sidebar-accent-foreground',
                    )}
                  >
                    <item.Icon className={cn('size-[18px] shrink-0', active ? 'text-primary' : 'text-sidebar-muted group-hover:text-sidebar-accent-foreground')}
                      strokeWidth={1.8} />
                    {!collapsed && <span className="min-w-0 flex-1 truncate text-[13.5px]">{item.label}</span>}
                    {!collapsed && count && (
                      <span className="rounded-full bg-secondary px-2 py-px text-[11px] font-semibold text-secondary-foreground tabular-nums">
                        {count}
                      </span>
                    )}
                    {!collapsed && dot && (
                      <span aria-label={item.badge ? dotLabel[item.badge] : undefined} role="img"
                        className={cn('size-2 rounded-full', dot)} />
                    )}
                    {collapsed && count && (
                      <span className="absolute -top-1 start-0 min-w-[18px] rounded-full bg-danger px-1 text-center text-[9.5px] leading-4 font-bold text-white">
                        {count}
                      </span>
                    )}
                    {collapsed && dot && (
                      <span aria-label={item.badge ? dotLabel[item.badge] : undefined} role="img"
                        className={cn('absolute top-1.5 start-1.5 size-2 rounded-full', dot)} />
                    )}
                    {/* The active item's blue edge, on the menu's inner side. */}
                    {active && <span aria-hidden className="absolute inset-y-1.5 -end-3 w-[3px] rounded-s-full bg-primary" />}
                  </NavLink>
                )
                return (
                  <li key={item.to}>
                    {collapsed ? (
                      <Tooltip>
                        <TooltipTrigger asChild>{link}</TooltipTrigger>
                        <TooltipContent side="left">{item.label}</TooltipContent>
                      </Tooltip>
                    ) : link}
                  </li>
                )
              })}
            </ul>
          </div>
        ))}
      </nav>

      {/* ── Queue, landing link, account ──────────────────────────────────── */}
      <div className="shrink-0 px-3 pb-3">
        {collapsed ? (
          <button type="button" onClick={() => setQueueOpen(true)}
            aria-label={`${fa(queue.queued)} برگه در صف پردازش`}
            title={`${fa(queue.queued)} برگه در صف پردازش`}
            className="mb-2 flex w-full justify-center rounded-lg py-1 hover:bg-sidebar-accent">
            <QueueRing value={progress} label={queue.queued} />
          </button>
        ) : (
          <button type="button" onClick={() => setQueueOpen(true)}
            aria-label="نمایش و مدیریت صف پردازش"
            className="mb-2 w-full rounded-xl border border-sidebar-border bg-muted px-3.5 py-3 text-start transition-colors hover:border-primary/50 hover:bg-sidebar-accent">
            <div className="flex items-center text-[11.5px]">
              <span className="text-muted-foreground">در صف پردازش</span>
              <span className="ms-auto font-bold text-foreground">{fa(queue.queued)} برگه</span>
            </div>
            <div className="mt-2.5 h-1 overflow-hidden rounded-full bg-border" dir="ltr"
              role="progressbar" aria-valuenow={progress} aria-valuemin={0} aria-valuemax={100}
              aria-label="پیشرفت پردازش">
              <div className="h-full rounded-full bg-primary transition-[width]" style={{ width: `${progress}%` }} />
            </div>
          </button>
        )}

        <QueueDialog open={queueOpen} onOpenChange={setQueueOpen} onChanged={reloadQueue} />

        {collapsed && !mobile && (
          <button type="button" onClick={toggle} aria-label="باز کردن منو"
            className="mx-auto mt-1 grid size-9 place-items-center rounded-lg text-sidebar-muted hover:bg-sidebar-accent hover:text-sidebar-accent-foreground">
            <ChevronsLeft className="size-4" />
          </button>
        )}

        <div className="mt-2 border-t border-sidebar-border pt-3">
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <button type="button" aria-label="حساب کاربری"
                className={cn('flex w-full items-center gap-2.5 rounded-lg text-start hover:bg-sidebar-accent',
                  collapsed ? 'justify-center p-1' : 'p-1.5')}>
                <UserAvatar name={user?.full_name || user?.username} url={user?.avatar_url} size={36} solid />
                {!collapsed && (
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[13px] font-bold text-foreground">{user?.full_name || user?.username}</span>
                    <span className="block truncate text-[11px] text-sidebar-muted">{roleLabel(user?.role)}</span>
                  </span>
                )}
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent side="top" align="start" className="w-56">
              <DropdownMenuLabel className="font-normal">
                <div className="text-[13px] font-semibold">{user?.full_name || user?.username}</div>
                <div className="text-[11.5px] text-muted-foreground">{user?.username}</div>
              </DropdownMenuLabel>
              <DropdownMenuSeparator />
              <DropdownMenuItem onSelect={() => navigate('/profile')}>
                <UserRound /> پروفایل
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={toggleTheme}>
                {resolvedTheme === 'dark' ? <Sun /> : <Moon />}
                {resolvedTheme === 'dark' ? 'تم روشن' : 'تم تاریک'}
              </DropdownMenuItem>
              <DropdownMenuSeparator />
              <DropdownMenuItem variant="destructive" onSelect={() => { logout(); navigate('/login') }}>
                <LogOut /> خروج
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>
    </aside>
  )
}

/** The collapsed menu's queue: a ring of progress with the count inside. */
function QueueRing({ value, label }: { value: number; label: number }) {
  const size = 40
  const r = 16
  const c = 2 * Math.PI * r
  return (
    <div className="relative" style={{ width: size, height: size }}>
      <svg width={size} height={size} className="-rotate-90" aria-hidden>
        <circle cx={20} cy={20} r={r} fill="none" stroke="var(--border)" strokeWidth={4} />
        <circle cx={20} cy={20} r={r} fill="none" stroke="var(--primary)" strokeWidth={4}
          strokeLinecap="round" strokeDasharray={`${(value / 100) * c} ${c}`} />
      </svg>
      <span className="absolute inset-0 grid place-items-center text-[11px] font-bold text-foreground">{fa(label)}</span>
    </div>
  )
}
