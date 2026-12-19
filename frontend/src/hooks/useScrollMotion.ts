import { useEffect, useRef, useState } from 'react'

/* Motion primitives for the landing page.

   Everything here is rAF-throttled and reads layout once per frame. Scroll
   handlers that call getBoundingClientRect on every event are the usual reason
   a scroll-driven page feels heavy, so nothing does that. */

export const clamp01 = (v: number) => (v < 0 ? 0 : v > 1 ? 1 : v)

/** Ease-out cubic — motion that arrives rather than stops. */
export const easeOut = (t: number) => 1 - Math.pow(1 - clamp01(t), 3)

/** Ease-in-out — for anything that both starts and ends on screen. */
export const easeInOut = (t: number) => {
  // Clamped once, up front. Only the second branch used to clamp, so a value
  // below 0 took the first branch raw and came back cubed: easeInOut(-5) was
  // -500, which as an opacity or an offset is not "a little early".
  const c = clamp01(t)
  return c < 0.5 ? 4 * c * c * c : 1 - Math.pow(-2 * c + 2, 3) / 2
}

export const mix = (from: number, to: number, t: number) => from + (to - from) * clamp01(t)

/** Maps a value from one range to another, clamped. */
export const remap = (v: number, inMin: number, inMax: number, outMin = 0, outMax = 1) =>
  mix(outMin, outMax, (v - inMin) / (inMax - inMin || 1))

/** True when the visitor has asked the system for less motion. */
export function useReducedMotion() {
  const [reduced, setReduced] = useState(false)
  useEffect(() => {
    const query = window.matchMedia('(prefers-reduced-motion: reduce)')
    const update = () => setReduced(query.matches)
    update()
    query.addEventListener('change', update)
    return () => query.removeEventListener('change', update)
  }, [])
  return reduced
}

/**
 * How far a tall element has travelled through the viewport, 0 → 1.
 *
 * 0 when its top edge reaches the top of the screen, 1 when its bottom edge
 * does. Used to drive the sticky pipeline scene.
 */
export function useScrollProgress<T extends HTMLElement>() {
  const ref = useRef<T>(null)
  const [progress, setProgress] = useState(0)

  useEffect(() => {
    let frame = 0
    const measure = () => {
      const el = ref.current
      if (!el) return
      const rect = el.getBoundingClientRect()
      const travel = rect.height - window.innerHeight
      setProgress(travel > 0 ? clamp01(-rect.top / travel) : 0)
    }
    const onScroll = () => {
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(measure)
    }
    window.addEventListener('scroll', onScroll, { passive: true })
    window.addEventListener('resize', onScroll)
    measure()
    return () => {
      window.removeEventListener('scroll', onScroll)
      window.removeEventListener('resize', onScroll)
      cancelAnimationFrame(frame)
    }
  }, [])

  return [ref, progress] as const
}

/** Fires once when an element first comes into view. */
export function useReveal<T extends HTMLElement>(threshold = 0.18) {
  const ref = useRef<T>(null)
  const [shown, setShown] = useState(false)

  useEffect(() => {
    const el = ref.current
    if (!el) return
    if (!('IntersectionObserver' in window)) { setShown(true); return }
    const observer = new IntersectionObserver(
      entries => {
        if (entries[0].isIntersecting) { setShown(true); observer.disconnect() }
      },
      { threshold, rootMargin: '0px 0px -8% 0px' },
    )
    observer.observe(el)
    return () => observer.disconnect()
  }, [threshold])

  return [ref, shown] as const
}

/** Which section is currently under the navbar, for the section menu. */
export function useActiveSection(ids: string[], offset = 140) {
  const [active, setActive] = useState(ids[0])
  useEffect(() => {
    let frame = 0
    const measure = () => {
      let current = ids[0]
      for (const id of ids) {
        const el = document.getElementById(id)
        if (el && el.getBoundingClientRect().top <= offset) current = id
      }
      setActive(current)
    }
    const onScroll = () => {
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(measure)
    }
    window.addEventListener('scroll', onScroll, { passive: true })
    measure()
    return () => { window.removeEventListener('scroll', onScroll); cancelAnimationFrame(frame) }
  }, [ids.join(','), offset])
  return active
}

/** Page scroll 0 → 1, for the reading-progress bar. */
export function usePageProgress() {
  const [progress, setProgress] = useState(0)
  useEffect(() => {
    let frame = 0
    const measure = () => {
      const total = document.documentElement.scrollHeight - window.innerHeight
      setProgress(total > 0 ? clamp01(window.scrollY / total) : 0)
    }
    const onScroll = () => {
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(measure)
    }
    window.addEventListener('scroll', onScroll, { passive: true })
    window.addEventListener('resize', onScroll)
    measure()
    return () => {
      window.removeEventListener('scroll', onScroll)
      window.removeEventListener('resize', onScroll)
      cancelAnimationFrame(frame)
    }
  }, [])
  return progress
}

/**
 * Plays a sequence of stages on its own once the element is in view.
 *
 * The pipeline scene used to be scroll-driven: the visitor had to scroll seven
 * viewport heights to see it, and because wheel events arrive in large discrete
 * jumps the animation stepped rather than moved. Driving it from a clock
 * instead gives continuous motion, costs no page height, and shows the whole
 * thing to someone who never scrolls at all.
 *
 * Returns continuous `progress` (0 → 1), the current `stage`, and controls.
 * Selecting a stage by hand pauses playback — at that point the visitor is
 * reading, not watching.
 */
export function useAutoplay(stageCount: number, options?: {
  /** Seconds each stage is held. */
  stageSeconds?: number
  /** Seconds to rest on the last stage before looping. */
  loopPauseSeconds?: number
  loop?: boolean
}) {
  const stageSeconds = options?.stageSeconds ?? 2.6
  const loopPause = options?.loopPauseSeconds ?? 2.4
  const loop = options?.loop ?? true

  const [ref, inView] = useReveal<HTMLDivElement>(0.35)
  const reduced = useReducedMotion()

  const [progress, setProgress] = useState(0)
  const [playing, setPlaying] = useState(true)
  const targetRef = useRef<number | null>(null)
  const progressRef = useRef(0)

  // Keep the visible progress in a ref so the rAF loop never restarts on state
  // changes — restarting it every frame is what makes hand-rolled animations
  // stutter.
  progressRef.current = progress

  useEffect(() => {
    if (reduced) { setProgress(1); return }

    let frame = 0
    let last = performance.now()
    const total = stageCount * stageSeconds

    const tick = (now: number) => {
      const dt = Math.min((now - last) / 1000, 0.05)  // clamp after a tab switch
      last = now

      let next = progressRef.current

      if (targetRef.current !== null) {
        // Easing toward a hand-picked stage.
        const target = targetRef.current
        const delta = target - next
        if (Math.abs(delta) < 0.002) {
          next = target
          targetRef.current = null
        } else {
          next += delta * Math.min(1, dt * 6)
        }
      } else if (playing && inView) {
        next += dt / total
        if (next >= 1) {
          if (!loop) { next = 1 }
          else if (next >= 1 + loopPause / total) { next = 0 }
          else { next = Math.min(next, 1 + loopPause / total) }
        }
      }

      progressRef.current = next
      setProgress(next)
      frame = requestAnimationFrame(tick)
    }

    frame = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(frame)
  }, [inView, playing, reduced, stageCount, stageSeconds, loop, loopPause])

  const visible = clamp01(progress)
  const stage = Math.min(stageCount - 1, Math.floor(visible * stageCount + 0.0001))

  const goTo = (index: number) => {
    setPlaying(false)
    // Land in the middle of the stage so its visual is fully resolved.
    targetRef.current = clamp01((index + 0.5) / stageCount)
  }

  return {
    ref, progress: visible, stage, playing, inView,
    goTo,
    toggle: () => setPlaying(p => !p),
    restart: () => { targetRef.current = null; progressRef.current = 0; setProgress(0); setPlaying(true) },
  }
}
