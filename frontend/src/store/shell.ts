import { useEffect } from 'react'
import { create } from 'zustand'

/* ═══════════════════════════════════════════════════════════════════════════
   The main menu's width: open (248px, labels) or collapsed (72px, icons).

   The operator's own choice is remembered. A page can ask for the menu to be
   collapsed while it is open - the document page does, because the drawing
   wants the width - and the operator's choice comes back when they leave it.
   Toggling the menu on such a page is a choice like any other.
   ═══════════════════════════════════════════════════════════════════════════ */
const KEY = 'sidebar-collapsed'

const stored = () => {
  try { return localStorage.getItem(KEY) === '1' } catch { return false }
}

interface ShellState {
  /** What the operator chose. */
  preferred: boolean
  /** A page holding it collapsed, until the operator toggles. */
  forced: boolean
  mobileOpen: boolean
  toggle: () => void
  setForced: (forced: boolean) => void
  setMobileOpen: (open: boolean) => void
}

export const useShell = create<ShellState>((set, get) => ({
  preferred: stored(),
  forced: false,
  mobileOpen: false,
  toggle: () => {
    const next = !(get().forced || get().preferred)
    try { localStorage.setItem(KEY, next ? '1' : '0') } catch { /* private mode */ }
    set({ preferred: next, forced: false })
  },
  setForced: forced => set({ forced }),
  setMobileOpen: mobileOpen => set({ mobileOpen }),
}))

export const useCollapsed = () => useShell(s => s.forced || s.preferred)

/** Hold the menu collapsed while the calling page is mounted. */
export function useCollapseMenu() {
  const setForced = useShell(s => s.setForced)
  useEffect(() => {
    setForced(true)
    return () => setForced(false)
  }, [setForced])
}
