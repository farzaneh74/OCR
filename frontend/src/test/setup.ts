import '@testing-library/jest-dom/vitest'
import { cleanup } from '@testing-library/react'
import { afterEach, beforeEach, vi } from 'vitest'
import { useAuthStore } from '../store/auth'

/* ═══════════════════════════════════════════════════════════════════════════
   What jsdom does not implement, and every test would otherwise trip over.

   Each stub is the smallest thing that lets the real component run: none of
   them pretends to lay anything out. A test that needs a size (the drawing
   viewer's fit) sets one itself, on the element it is about.
   ═══════════════════════════════════════════════════════════════════════════ */

// The document page scrolls a section into view; the browse list scrolls a row.
Element.prototype.scrollIntoView = function scrollIntoView() {}

// Radix measures elements as popovers open; the viewer observes its frame.
if (!('ResizeObserver' in globalThis)) {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver
}

/* jsdom's selector engine resolves `:modal` by re-entering itself through
   `:fullscreen`, and the recursion is quadratic: one `matches(':modal')` was
   costing twelve MILLION `:fullscreen` checks. Radix asks for it while working
   out whether a layer is inside a modal dialog, several thousand times per
   opened menu — seventeen seconds per menu in this suite, and nothing at all
   in a browser. Neither pseudo-class is ever true here, so both are answered
   directly and everything else goes to jsdom.

   Remove this once jsdom/nwsapi no longer recurses (check by timing a test
   that opens a dropdown). */
const realMatches = Element.prototype.matches
const realClosest = Element.prototype.closest
const NEVER_MATCHES = /^:(modal|fullscreen)$/
Element.prototype.matches = function (selectors: string) {
  if (NEVER_MATCHES.test(selectors)) return false
  return realMatches.call(this, selectors)
}
Element.prototype.closest = function (selectors: string) {
  if (NEVER_MATCHES.test(selectors)) return null
  return realClosest.call(this, selectors) as never
}

// Radix Select/DropdownMenu call these on pointer interaction.
Element.prototype.hasPointerCapture ??= () => false
Element.prototype.setPointerCapture ??= () => {}
Element.prototype.releasePointerCapture ??= () => {}

// jsdom has no PointerEvent, so fireEvent.pointerDown built a plain Event that
// carried neither `button` nor `clientX` — every drag looked like a right-click
// at NaN. A MouseEvent subclass carries both.
if (!('PointerEvent' in globalThis)) {
  class PointerEventStub extends MouseEvent {
    pointerId: number
    constructor(type: string, init: PointerEventInit = {}) {
      super(type, init)
      this.pointerId = init.pointerId ?? 1
    }
  }
  globalThis.PointerEvent = PointerEventStub as unknown as typeof PointerEvent
}

// The theme provider, the sidebar's mobile check, reduced motion on the landing page.
if (!window.matchMedia) {
  window.matchMedia = (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  }) as MediaQueryList
}

/* The landing page reveals sections as they scroll in; report everything as
   visible, which is also what a browser without the API gives it.

   Asynchronously, once per element. Firing synchronously inside `observe()`
   looked simpler and cost seventeen seconds per opened menu: Radix positions
   its popovers with floating-ui, which watches the anchor with an
   IntersectionObserver and re-observes from inside its own callback — so a
   synchronous stub recursed on every open until it exhausted itself. */
if (!('IntersectionObserver' in globalThis)) {
  globalThis.IntersectionObserver = class {
    private seen = new WeakSet<Element>()
    constructor(private callback: IntersectionObserverCallback) {}
    observe(target: Element) {
      if (this.seen.has(target)) return
      this.seen.add(target)
      queueMicrotask(() => this.callback(
        [{ isIntersecting: true, target } as IntersectionObserverEntry],
        this as unknown as IntersectionObserver))
    }
    unobserve() {}
    disconnect() {}
    takeRecords() { return [] }
  } as unknown as typeof IntersectionObserver
}

// The landing page's graph draws to a canvas; jsdom has no 2D context.
HTMLCanvasElement.prototype.getContext = (() => null) as never

// Blob URLs for authenticated images.
URL.createObjectURL ??= () => 'blob:test'
URL.revokeObjectURL ??= () => {}

/* React warnings that mean the app is broken, not noisy. They are logged, not
   thrown, so a suite can pass while printing them — which is exactly how the
   dropped refs below went unnoticed: every test green, a wall of red above the
   summary. Any test that triggers one now fails. */
const FATAL_WARNINGS = [
  // A shadcn primitive written for React 19 used as a Radix `asChild` child on
  // React 18: the ref is dropped and the tooltip or menu has nothing to anchor to.
  /Function components cannot be given refs/,
  // A list without keys, or with duplicate keys — rows get mixed up on update.
  /Each child in a list should have a unique "key" prop/,
  /Encountered two children with the same key/,
]
let fatal: string[] = []
const realConsoleError = console.error

beforeEach(() => {
  localStorage.clear()
  // Lists remember the row last opened in sessionStorage (useReturnToItem).
  sessionStorage.clear()
  useAuthStore.setState({ token: null, user: null })
  fatal = []
  console.error = (...args: unknown[]) => {
    const text = args.map(String).join(' ')
    if (FATAL_WARNINGS.some(pattern => pattern.test(text))) fatal.push(text.split('\n')[0])
    realConsoleError(...args)
  }
})

afterEach(() => {
  console.error = realConsoleError
  if (fatal.length) {
    throw new Error(`React reported a warning that means a real bug:\n  ${[...new Set(fatal)].join('\n  ')}`)
  }
  cleanup()
  vi.useRealTimers()
  document.documentElement.classList.remove('dark')
})
