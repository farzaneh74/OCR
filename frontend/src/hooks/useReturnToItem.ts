import { useCallback, useEffect } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'

/* ═══════════════════════════════════════════════════════════════════════════
   Coming back to a long list where you left it.

   The archive, the final review, the set-aside worklist and the warnings report
   run to many pages. Each keeps its page (and filters) in the URL, so going
   back lands on the same page; this hook finishes the job. Opening a row
   remembers which one it was, per list, for this tab. When the list has
   rendered again, that row is scrolled into view and outlined for a moment,
   so the eye finds it at once instead of starting from the top.

   A row says which item it is with `data-return-id`. The memory is spent on the
   first render that has rows, found or not, so it never jumps a list later.
   ═══════════════════════════════════════════════════════════════════════════ */

const PREFIX = 'list-return:'
const MARK_MS = 2400

function read(list: string): string | null {
  try { return sessionStorage.getItem(PREFIX + list) } catch { return null }
}

function forget(list: string) {
  try { sessionStorage.removeItem(PREFIX + list) } catch { /* storage unavailable */ }
}

/**
 * @param list  a name for the list, unique across the panel
 * @param ready true once the rows the URL asks for are on the screen
 * @returns     call with an item's id as the row is opened
 */
export function useReturnToItem(list: string, ready: boolean) {
  useEffect(() => {
    if (!ready) return
    const id = read(list)
    if (!id) return
    forget(list)
    // Compared attribute by attribute rather than built into a selector: an id
    // is data, and needs no escaping this way.
    const row = Array.from(document.querySelectorAll<HTMLElement>('[data-return-id]'))
      .find(el => el.dataset.returnId === id)
    if (!row) return
    row.scrollIntoView?.({ block: 'center' })
    row.setAttribute('data-returned', '')
    const timer = setTimeout(() => row.removeAttribute('data-returned'), MARK_MS)
    return () => { clearTimeout(timer); row.removeAttribute('data-returned') }
  }, [list, ready])

  return useCallback((id: string) => {
    try { sessionStorage.setItem(PREFIX + list, id) } catch { /* storage unavailable */ }
  }, [list])
}

/** What a list passes in the navigation state when it opens a row: the list's
    own address, page and filters included. */
export interface FromList { from?: string }

/**
 * The way back from a row's own page to the list it was opened from.
 *
 * `back` steps back in the history when the page was reached from inside the
 * panel - from the list, so it comes back on the page (and, with
 * `useReturnToItem`, at the row) it was left on, or from wherever else linked
 * here, such as the ingest page's latest files. Reached by a direct link, it
 * opens the list's first page.
 * `leave` is for after an action that takes the row off the list (a retry, a
 * delete): to the same page of the list, in place of this one.
 */
export function useBackToList(fallback: string) {
  const navigate = useNavigate()
  const location = useLocation()
  const from = (location.state as FromList | null)?.from
  // "default" is the key of the entry the app was loaded on: nothing to go
  // back to inside the panel.
  const inApp = location.key !== 'default'
  const back = useCallback(() => {
    if (from || inApp) navigate(-1)
    else navigate(fallback)
  }, [from, inApp, fallback, navigate])
  const leave = useCallback(() => {
    navigate(from ?? fallback, { replace: !!from })
  }, [from, fallback, navigate])
  return { back, leave }
}
