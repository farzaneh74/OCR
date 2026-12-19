# Frontend

The panel of دستیار هوشمند نقشه‌خوانی: React, Vite and Tailwind with shadcn/ui,
right-to-left Persian.

## Running it

```bash
npm install
npm run dev               # http://localhost:3000, /api proxied to :8080
```

`/api` goes to `API_PROXY_TARGET` (default `http://localhost:8080`), so a
backend started on the host is enough. The backend lives in its own
repository: https://git.irisaco.com/aig/map-assistant/msc/backend

In Docker the image runs `npm run build` once and serves `dist/` with
`npm run preview` on :3000, unpublished; `nginx` sits in front of it and sends
`/api` to the API. Both are started from the deployment repository, which
expects this one cloned next to it as `frontend/`:
https://git.irisaco.com/aig/map-assistant/documentation/deployment

| Command | What it does |
|---|---|
| `npm run dev` | Vite dev server on :3000 |
| `npm run build` | type-check, then the production bundle in `dist/` |
| `npm run preview` | serves `dist/` on :3000, as the container does |
| `npm run typecheck` | `tsc --noEmit` |
| `npm test` | the Vitest suite, once |

## Tests

```bash
npm install              # once
npm test                 # vitest run — 410 tests, jsdom, no browser, ~30 seconds
npm run test:watch       # re-runs what a change touches
npm run test:coverage    # plus a coverage report in coverage/, and a floor
npx vitest run src/pages/BrowsePage.test.tsx -t "keyboard"   # one area
```

Vitest with Testing Library, configured in `vite.config.ts`. Every
module has a test file beside it (`BrowsePage.tsx` → `BrowsePage.test.tsx`),
except the vendored shadcn primitives in `components/ui/`, which are exercised
through the pages that use them.

**Coverage has a floor** — 90% statements, 88% branches, 78% functions — set a
little under where the suite stands (94 / 93 / 83). `test:coverage` fails below
it, so a new page that arrives without tests is noticed rather than averaged in.

### What is covered

| layer | files | what the tests hold it to |
| --- | --- | --- |
| logic | `lib/*`, `store/auth`, `hooks/*` | error text for every FastAPI error shape, Persian formatting, role floors, the session store, easing maths, the authenticated image loader (abort, revoke, late answers) |
| API client | `services/api.test.ts` | the token on every request, 401 → login but never on the login page, 403 left alone, the exact query string of every call |
| routing | `App.test.tsx`, `components/guards.test.tsx` | every route with and without a session, per role; a typed URL cannot reach an admin page |
| components | one file each | the tree's lazy loading and search races, the drawing viewer's fit, zoom, wheel, rotate, pan; editable tables and BOM column editing; Markdown and OCR tables rendered without executing anything; pager keyboard access; theme and toasts |
| pages | one file each (DocumentPage has two) | what an operator does on the page — filters and the URL, the keyboard, saving and its failures, per-role controls, empty, loading and outage states |

### Writing one

The helpers in `src/test/` are the whole toolkit:

```tsx
import { renderAt, ok, fail, deferred, currentLocation } from '../test/render'
import { signIn, makeRevision, makeDocument, makeWarning } from '../test/fixtures'

vi.mock('../services/api', () => ({ documentsApi: { list: vi.fn() } }))

it('opens a document', async () => {
  signIn('viewer')                                       // role for this test
  vi.mocked(documentsApi.list).mockReturnValue(ok(page) as never)
  renderAt(<BrowsePage />, { url: '/browse?q=501', path: '/browse' })

  await userEvent.click(await screen.findByText('drawing 1'))

  expect(currentLocation()).toBe('/documents/d1')       // where it navigated
})
```

* `renderAt` mounts the element the way `main.tsx` does — theme, RTL, tooltips,
  a router at `url` — and `currentLocation()` reads back the address after a
  click. `routes` adds a stub for wherever a redirect should land.
* `ok(data)` and `fail(status, detail)` are axios-shaped answers; `fail` accepts a
  FastAPI `detail` string or 422 list. `deferred()` is a promise you resolve by
  hand — for in-flight states, double submits, and out-of-order answers.
* `setup.ts` resets `localStorage` and the auth store before every test and
  stubs what jsdom lacks (`matchMedia`, `ResizeObserver`, `IntersectionObserver`,
  `PointerEvent`, canvas, blob URLs).

Three things that have already cost time:

* **Build a rejected mock lazily.** `mockReturnValue(Promise.reject(…))` creates
  the rejection before anything awaits it and Vitest reports an unhandled error.
  Use `fail(…)`, which is safe, or `mockImplementation(() => Promise.reject(…))`.
* **Find Radix dialogs by their text, not by role, when a large table is behind
  them.** A role query walks the whole accessibility tree and can take seconds.
* **React warnings that mean a real bug fail the test.** `setup.ts` turns
  "Function components cannot be given refs" and the duplicate-key warnings into
  failures: they were being printed by the hundred under a green summary, and
  one of them was a genuine bug (shadcn primitives written for React 19 drop the
  ref Radix needs to anchor a tooltip or menu).
* **`setup.ts` answers `:modal` and `:fullscreen` itself.** jsdom's selector
  engine resolves those two by re-entering itself, so one call cost twelve
  million internal checks — seventeen seconds per opened menu. Worth re-testing
  when jsdom is upgraded.
* **Tooltips open after a delay in tests, as in the app.** With a zero delay,
  user-event's hover before a click opens a tooltip while an AlertDialog opens,
  and jsdom's focus handling loops until the test times out.

The backend's warning codes and the panel's Persian titles are kept in step by
`tests/unit/test_warning_codes_frontend_parity.py` in the backend repository,
which reads `src/lib/warnings.ts` from this repository cloned next to it.
