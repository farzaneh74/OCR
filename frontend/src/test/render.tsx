import type { ReactElement, ReactNode } from 'react'
import { render } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { ThemeProvider } from '@/components/theme-provider'
import { DirectionProvider } from '@/components/ui/direction'
import { TooltipProvider } from '@/components/ui/tooltip'

/* ═══════════════════════════════════════════════════════════════════════════
   Rendering a page the way main.tsx does: theme, RTL direction, tooltips and a
   router — with the URL under the test's control and readable afterwards.
   ═══════════════════════════════════════════════════════════════════════════ */

/** Renders the current location into the DOM, so a test can assert where a
    click navigated to without reaching into the router. */
export function LocationProbe() {
  const location = useLocation()
  return <div data-testid="location">{location.pathname}{location.search}</div>
}

/** The same v7 opt-ins as App.tsx, so tests run the router the app runs. */
export const ROUTER_FUTURE = { v7_startTransition: true, v7_relativeSplatPath: true } as const

export function Providers({ children }: { children: ReactNode }) {
  return (
    <ThemeProvider defaultTheme="light">
      <DirectionProvider dir="rtl">
        {/* A real delay, not 0. With tooltips opening instantly, hovering a
            button that opens a Radix AlertDialog (as user-event does before
            every click) sends jsdom's focus handling round in a loop and the
            test hangs. The app uses 200ms. */}
        <TooltipProvider delayDuration={700}>{children}</TooltipProvider>
      </DirectionProvider>
    </ThemeProvider>
  )
}

/**
 * renderAt(<BrowsePage />, { url: '/browse?q=501', path: '/browse' })
 *
 * `path` is the route pattern the element is mounted on (for `useParams`);
 * `routes` adds sibling routes, e.g. a stub for where a redirect lands.
 */
export function renderAt(element: ReactElement, {
  url = '/', path = '*', routes,
}: { url?: string; path?: string; routes?: ReactNode } = {}) {
  return render(
    <Providers>
      <MemoryRouter initialEntries={[url]} future={ROUTER_FUTURE}>
        <Routes>
          <Route path={path} element={element} />
          {routes}
        </Routes>
        <LocationProbe />
      </MemoryRouter>
    </Providers>,
  )
}

export const currentLocation = () =>
  document.querySelector('[data-testid="location"]')?.textContent ?? ''

/** A resolved axios-shaped response, so a mocked API call reads like the real one. */
export const ok = <T,>(data: T) => Promise.resolve({ data } as { data: T })

/** A rejected axios-shaped error carrying a FastAPI `detail`. */
export function fail(status: number, detail?: unknown) {
  const promise = Promise.reject(Object.assign(new Error(`HTTP ${status}`), {
    response: { status, data: detail === undefined ? {} : { detail } },
  }))
  // Built eagerly by `mockReturnValue`, possibly long before the code under
  // test awaits it; without this Node reports it as an unhandled rejection.
  // Whoever does await it still gets the rejection.
  promise.catch(() => {})
  return promise
}

/** A promise the test resolves by hand, for asserting in-flight states and races. */
export function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (error: unknown) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}
