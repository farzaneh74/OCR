import {
  createContext, useCallback, useContext, useEffect, useMemo, useState,
} from 'react'

/* ═══════════════════════════════════════════════════════════════════════════
   Theme.

   Before the shadcn migration each of Rail, LoginPage and LandingPage called a
   hook that held its own useState — three independent copies of the theme that
   only looked consistent because those routes never render at the same time.
   This is the single source of truth.

   Light is the default on purpose: these are industrial operators who sit in
   front of the panel all day under bright shop lighting, and they asked for it.
   Dark and system are still available.
   ═══════════════════════════════════════════════════════════════════════════ */

export type Theme = 'light' | 'dark' | 'system'
type Resolved = 'light' | 'dark'

interface ThemeState {
  /** What the user chose — may be 'system'. */
  theme: Theme
  /** What is actually on screen — never 'system'. */
  resolvedTheme: Resolved
  setTheme: (theme: Theme) => void
  toggle: () => void
}

const ThemeContext = createContext<ThemeState | undefined>(undefined)

const STORAGE_KEY = 'theme'

function systemPrefers(): Resolved {
  return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
}

function readStored(defaultTheme: Theme): Theme {
  try {
    const stored = localStorage.getItem(STORAGE_KEY)
    // The pre-migration hook wrote exactly 'dark' or 'light', so old values
    // carry over as-is and nobody gets reset on first load after deploy.
    if (stored === 'dark' || stored === 'light' || stored === 'system') return stored
  } catch {
    /* private mode, storage disabled — fall through to the default */
  }
  return defaultTheme
}

export function ThemeProvider({
  children,
  defaultTheme = 'light',
}: {
  children: React.ReactNode
  defaultTheme?: Theme
}) {
  const [theme, setThemeState] = useState<Theme>(() => readStored(defaultTheme))
  const [resolvedTheme, setResolvedTheme] = useState<Resolved>(() =>
    theme === 'system' ? systemPrefers() : theme,
  )

  useEffect(() => {
    const root = document.documentElement

    const apply = () => {
      const next: Resolved = theme === 'system' ? systemPrefers() : theme
      root.classList.toggle('dark', next === 'dark')
      setResolvedTheme(next)
    }

    apply()

    // Only follow the OS while the user has actually chosen 'system'.
    if (theme !== 'system') return
    const mq = window.matchMedia('(prefers-color-scheme: dark)')
    mq.addEventListener('change', apply)
    return () => mq.removeEventListener('change', apply)
  }, [theme])

  const setTheme = useCallback((next: Theme) => {
    try {
      localStorage.setItem(STORAGE_KEY, next)
    } catch {
      /* nothing to do — the choice just will not survive a reload */
    }
    setThemeState(next)
  }, [])

  const toggle = useCallback(() => {
    setTheme(resolvedTheme === 'dark' ? 'light' : 'dark')
  }, [resolvedTheme, setTheme])

  const value = useMemo<ThemeState>(
    () => ({ theme, resolvedTheme, setTheme, toggle }),
    [theme, resolvedTheme, setTheme, toggle],
  )

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>
}

export function useThemeContext(): ThemeState {
  const context = useContext(ThemeContext)
  if (!context) throw new Error('useThemeContext must be used within a ThemeProvider')
  return context
}
