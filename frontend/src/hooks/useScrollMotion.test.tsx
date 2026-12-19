import { act, render, renderHook, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  clamp01, easeInOut, easeOut, mix, remap, useActiveSection, useAutoplay, usePageProgress,
  useReducedMotion, useReveal,
} from './useScrollMotion'

describe('the easing maths', () => {
  it('clamp01 keeps a value in [0, 1]', () => {
    expect([clamp01(-2), clamp01(0.4), clamp01(9)]).toEqual([0, 0.4, 1])
  })

  it.each([easeOut, easeInOut])('%o starts at 0, ends at 1, and never leaves that range', ease => {
    expect(ease(0)).toBe(0)
    expect(ease(1)).toBe(1)
    for (const t of [-5, -1, -0.2, 0.1, 0.5, 0.9, 1.3, 7]) {
      const value = ease(t)
      expect(value).toBeGreaterThanOrEqual(0)
      expect(value).toBeLessThanOrEqual(1)
    }
  })

  it.each([easeOut, easeInOut])('%o is monotonic', ease => {
    let previous = -Infinity
    for (let t = 0; t <= 1.0001; t += 0.05) {
      expect(ease(t)).toBeGreaterThanOrEqual(previous)
      previous = ease(t)
    }
  })

  it('easeInOut is symmetric about the midpoint', () => {
    expect(easeInOut(0.5)).toBeCloseTo(0.5)
    expect(easeInOut(0.25) + easeInOut(0.75)).toBeCloseTo(1)
  })

  it('mix interpolates and clamps its parameter', () => {
    expect(mix(10, 20, 0.5)).toBe(15)
    expect(mix(10, 20, 3)).toBe(20)
  })

  it('remap maps and clamps, and survives an empty input range', () => {
    expect(remap(5, 0, 10)).toBe(0.5)
    expect(remap(15, 0, 10, 100, 200)).toBe(200)
    expect(Number.isFinite(remap(3, 3, 3))).toBe(true)
  })
})

describe('motion hooks', () => {
  afterEach(() => vi.restoreAllMocks())

  it('useReducedMotion follows the media query', () => {
    vi.spyOn(window, 'matchMedia').mockReturnValue({
      matches: true, addEventListener: () => {}, removeEventListener: () => {},
    } as unknown as MediaQueryList)

    expect(renderHook(() => useReducedMotion()).result.current).toBe(true)
  })

  it('useReveal reports an element once it is seen', async () => {
    function Probe() {
      const [ref, shown] = useReveal<HTMLDivElement>()
      return <div ref={ref}>{shown ? 'shown' : 'hidden'}</div>
    }
    const { container } = render(<Probe />)
    // The observer reports asynchronously, as a browser's does.
    await waitFor(() => expect(container.textContent).toBe('shown'))
  })

  it('usePageProgress is 0 on a page that cannot scroll', () => {
    expect(renderHook(() => usePageProgress()).result.current).toBe(0)
  })

  it('useActiveSection picks the last section that has passed the offset', () => {
    function Probe() {
      const active = useActiveSection(['a', 'b', 'c'], 100)
      return <><div id="a" /><div id="b" /><div id="c" /><span>{active}</span></>
    }
    const tops: Record<string, number> = { a: -400, b: 50, c: 600 }
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
      return { top: tops[this.id] ?? 9999 } as DOMRect
    })

    const { container } = render(<Probe />)
    act(() => { window.dispatchEvent(new Event('scroll')) })

    expect(container.querySelector('span')?.textContent).toBe('b')
  })

  it('useAutoplay jumps to a chosen stage and pauses', () => {
    vi.spyOn(window, 'matchMedia').mockReturnValue({
      matches: true, addEventListener: () => {}, removeEventListener: () => {},
    } as unknown as MediaQueryList)
    const { result } = renderHook(() => useAutoplay(7))

    // Reduced motion shows the finished scene.
    expect(result.current.progress).toBe(1)
    expect(result.current.stage).toBe(6)

    act(() => result.current.goTo(2))
    expect(result.current.playing).toBe(false)

    act(() => result.current.toggle())
    expect(result.current.playing).toBe(true)
  })
})
