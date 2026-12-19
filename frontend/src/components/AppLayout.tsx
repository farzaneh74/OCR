import { useEffect, useState } from 'react'
import { Navigate, Outlet } from 'react-router-dom'
import { Menu } from 'lucide-react'
import { useAuthStore } from '../store/auth'
import { useShell } from '../store/shell'
import { authApi } from '../services/api'
import Rail from './Rail'
import { ProductMark } from '@/components/brand/product-mark'
import { Sheet, SheetContent, SheetTitle } from '@/components/ui/sheet'
import { Spinner } from '@/components/ui/spinner'

/* ═══════════════════════════════════════════════════════════════════════════
   The signed-in panel: the dark main menu on the right (it is RTL), the page
   beside it owning its own scrolling.

   Below the md breakpoint the menu becomes a drawer behind a thin top bar, so
   the archive stays usable on a laptop at high zoom.

   An account that still owes a password change - just created, or reset by an
   IT expert - is sent to the change screen before anything else renders. The
   API refuses everything else for it anyway (403); this is the tidy half.
   ═══════════════════════════════════════════════════════════════════════════ */
export default function AppLayout() {
  const { token, user, setUser, logout } = useAuthStore()
  const [checking, setChecking] = useState(true)
  const mobileOpen = useShell(s => s.mobileOpen)
  const setMobileOpen = useShell(s => s.setMobileOpen)

  useEffect(() => {
    if (!token) { setChecking(false); return }
    authApi.me()
      .then(r => { setUser(r.data); setChecking(false) })
      .catch(() => { logout(); setChecking(false) })
  }, [])

  useEffect(() => {
    document.body.classList.add('admin-layout')
    return () => document.body.classList.remove('admin-layout')
  }, [])

  if (checking) {
    return (
      <div className="grid h-screen place-items-center">
        <Spinner className="size-8" />
      </div>
    )
  }

  if (!token) return <Navigate to="/login" replace />
  if (user?.must_change_password) return <Navigate to="/change-password" replace />

  return (
    <div className="flex h-svh overflow-hidden bg-background">
      <div className="hidden md:flex">
        <Rail />
      </div>

      <div className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
        <div className="flex h-12 shrink-0 items-center gap-2 border-b border-sidebar-border bg-sidebar px-3 md:hidden">
          <button type="button" onClick={() => setMobileOpen(true)} aria-label="منو"
            className="grid size-9 place-items-center rounded-lg text-sidebar-foreground hover:bg-sidebar-accent hover:text-sidebar-accent-foreground">
            <Menu className="size-5" />
          </button>
          <ProductMark size={28} />
          <span className="text-[13px] font-bold text-foreground">مرکز اسناد هوشمند</span>
        </div>
        <main className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
          <Outlet />
        </main>
      </div>

      <Sheet open={mobileOpen} onOpenChange={setMobileOpen}>
        <SheetContent side="right" showCloseButton={false} className="w-[260px] max-w-[80vw] border-0 p-0"
          aria-describedby={undefined}>
          <SheetTitle className="sr-only">منوی اصلی</SheetTitle>
          <Rail mobile />
        </SheetContent>
      </Sheet>
    </div>
  )
}
