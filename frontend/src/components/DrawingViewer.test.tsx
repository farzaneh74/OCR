import { act, fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import DrawingViewer from './DrawingViewer'
import { useAuthedImage } from '../hooks/useAuthedImage'
import { Providers } from '../test/render'

vi.mock('../hooks/useAuthedImage', () => ({ useAuthedImage: vi.fn() }))

const image = vi.mocked(useAuthedImage)

/* An A0-ish sheet in a 1032×632 frame. The frame loses 32px to padding in the
   fit, so the fitted scale is min(1000/10000, 600/6000) = 10%. */
const SHEET = { w: 10000, h: 6000 }
const FRAME = { width: 1032, height: 632 }

function loaded(blob = new Blob(['png'])) {
  image.mockReturnValue({ url: 'blob:sheet', blob, error: false, progress: 100, decoding: false })
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(() => ({
    ...FRAME, top: 0, left: 0, right: FRAME.width, bottom: FRAME.height, x: 0, y: 0,
    toJSON: () => ({}),
  }) as DOMRect)
  Object.defineProperty(HTMLImageElement.prototype, 'naturalWidth', { configurable: true, get: () => SHEET.w })
  Object.defineProperty(HTMLImageElement.prototype, 'naturalHeight', { configurable: true, get: () => SHEET.h })
})

afterEach(() => vi.restoreAllMocks())

function renderViewer(props: { width?: number | null; height?: number | null } = {}) {
  const view = render(<Providers>
    <DrawingViewer src="/api/v1/documents/revisions/r1/image" alt="sheet" {...props} />
  </Providers>)
  const img = () => screen.getByAltText('sheet') as HTMLImageElement
  return {
    ...view,
    img,
    load: () => act(() => { fireEvent.load(img()) }),
    frame: () => img().parentElement as HTMLElement,
    zoom: () => screen.getByRole('button', { name: 'Fit to frame' }).textContent,
    rerender: (next: { width?: number | null; height?: number | null }) => view.rerender(
      <Providers><DrawingViewer src="/api/v1/documents/revisions/r1/image" alt="sheet" {...next} /></Providers>),
  }
}

const click = (name: string) => userEvent.click(screen.getByRole('button', { name }))

describe('states before the sheet is shown', () => {
  it('says there is no image when there is none', () => {
    image.mockReturnValue({ url: null, blob: null, error: false, progress: 0, decoding: false })
    render(<DrawingViewer src={null} />)
    expect(screen.getByText('No image available')).toBeInTheDocument()
  })

  it('says the download failed', () => {
    image.mockReturnValue({ url: null, blob: null, error: true, progress: 0, decoding: false })
    render(<DrawingViewer src="/x" />)
    expect(screen.getByText('The image could not be loaded')).toBeInTheDocument()
  })

  it('shows download progress while fetching', () => {
    image.mockReturnValue({ url: null, blob: null, error: false, progress: 42, decoding: false })
    render(<DrawingViewer src="/x" />)
    expect(screen.getByText('Loading image — 42%')).toBeInTheDocument()
  })

  it('says so while a TIFF is being decoded, rather than sitting at 100%', () => {
    image.mockReturnValue({ url: null, blob: null, error: false, progress: 100, decoding: true })
    render(<DrawingViewer src="/x" />)
    expect(screen.getByText('Preparing TIFF image…')).toBeInTheDocument()
  })
})

describe('the opening view', () => {
  it('opens fitted when the size is only known once the image loads', () => {
    loaded()
    const v = renderViewer()
    v.load()
    expect(v.zoom()).toBe('10%')
  })

  it('opens fitted when the page already knows the sheet size — as the document page does', () => {
    loaded()
    const v = renderViewer({ width: SHEET.w, height: SHEET.h })
    v.load()
    expect(v.zoom()).toBe('10%')
  })

  it('opens fitted when the image arrives after the viewer mounted', () => {
    image.mockReturnValue({ url: null, blob: null, error: false, progress: 10, decoding: false })
    const v = renderViewer({ width: SHEET.w, height: SHEET.h })
    loaded()
    v.rerender({ width: SHEET.w, height: SHEET.h })
    v.load()
    expect(v.zoom()).toBe('10%')
  })

  it('shows the gesture hint until the first interaction', async () => {
    loaded()
    const v = renderViewer()
    v.load()
    expect(screen.getByText(/Drag to pan/)).toBeInTheDocument()

    await click('Zoom in')
    expect(screen.queryByText(/Drag to pan/)).not.toBeInTheDocument()
  })

  it('reports the sheet dimensions', () => {
    loaded()
    renderViewer().load()
    expect(screen.getByText('Original size: 10,000 × 6,000 px')).toBeInTheDocument()
  })
})

describe('zooming', () => {
  it('the buttons zoom in and out by a step', async () => {
    loaded()
    const v = renderViewer()
    v.load()

    await click('Zoom in')
    expect(v.zoom()).toBe('14%')
    await click('Zoom out')
    expect(v.zoom()).toBe('10%')
  })

  it('100% and fit, and the pressed state follows', async () => {
    loaded()
    const v = renderViewer()
    v.load()
    expect(screen.getByRole('button', { name: 'Fit' })).toHaveAttribute('aria-pressed', 'true')

    await click('Actual size')
    expect(v.zoom()).toBe('100%')
    expect(screen.getByRole('button', { name: 'Actual size' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Fit' })).toHaveAttribute('aria-pressed', 'false')

    await click('Fit')
    expect(v.zoom()).toBe('10%')
  })

  it('double-click toggles between fitted and 100%', () => {
    loaded()
    const v = renderViewer()
    v.load()

    fireEvent.doubleClick(v.frame())
    expect(v.zoom()).toBe('100%')
    fireEvent.doubleClick(v.frame())
    expect(v.zoom()).toBe('10%')
  })

  it('the wheel zooms, even though the image arrived after the viewer mounted', () => {
    image.mockReturnValue({ url: null, blob: null, error: false, progress: 0, decoding: false })
    const v = renderViewer()
    loaded()
    v.rerender({})
    v.load()
    const before = v.zoom()

    fireEvent.wheel(v.frame(), { deltaY: -500, clientX: 516, clientY: 316 })

    expect(v.zoom()).not.toBe(before)
  })

  it('the wheel does not scroll the page behind the sheet', () => {
    loaded()
    const v = renderViewer()
    v.load()
    const event = new WheelEvent('wheel', { deltaY: 100, bubbles: true, cancelable: true })

    act(() => { v.frame().dispatchEvent(event) })

    expect(event.defaultPrevented).toBe(true)
  })

  it('never zooms below 5% or above 1200%', () => {
    loaded()
    const v = renderViewer()
    v.load()

    // Direct events: sixty user-event clicks take seconds under coverage.
    const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }))
    for (let i = 0; i < 20; i++) press('Zoom out')
    expect(v.zoom()).toBe('5%')

    for (let i = 0; i < 40; i++) press('Zoom in')
    expect(v.zoom()).toBe('1,200%')
  })

  it('a minimap appears once the sheet no longer fits', async () => {
    loaded()
    const v = renderViewer()
    v.load()
    const images = () => v.container.querySelectorAll('img').length
    expect(images()).toBe(1)

    await click('Actual size')

    expect(images()).toBe(2)
  })
})

describe('rotating and panning', () => {
  it('a fitted sheet stays fitted when turned', async () => {
    loaded()
    const v = renderViewer()
    v.load()

    await click('Rotate clockwise')

    // Turned, the sheet is 6000 wide and 10000 tall: min(1000/6000, 600/10000) = 6%.
    expect(v.zoom()).toBe('6%')
    expect(screen.getByText('View rotated: 90°')).toBeInTheDocument()
    expect(v.img().style.transform).toContain('rotate(90deg)')
  })

  it('a chosen zoom is kept across a turn', async () => {
    loaded()
    const v = renderViewer()
    v.load()
    await click('Actual size')

    await click('Rotate counter-clockwise')

    expect(v.zoom()).toBe('100%')
    expect(v.img().style.transform).toContain('rotate(270deg)')
  })

  it('four turns come back to upright', async () => {
    loaded()
    const v = renderViewer()
    v.load()
    for (let i = 0; i < 4; i++) await click('Rotate clockwise')
    expect(screen.queryByText(/View rotated/)).not.toBeInTheDocument()
  })

  it('dragging pans the sheet by the distance moved', () => {
    loaded()
    const v = renderViewer()
    v.load()

    fireEvent.pointerDown(v.frame(), { button: 0, clientX: 100, clientY: 100, pointerId: 1 })
    fireEvent.pointerMove(v.frame(), { clientX: 160, clientY: 70, pointerId: 1 })
    fireEvent.pointerUp(v.frame(), { pointerId: 1 })
    fireEvent.pointerMove(v.frame(), { clientX: 400, clientY: 400, pointerId: 1 })

    expect(v.img().style.transform).toContain('translate(60px, -30px)')
  })

  it('a right-button drag does not pan', () => {
    loaded()
    const v = renderViewer()
    v.load()

    fireEvent.pointerDown(v.frame(), { button: 2, clientX: 100, clientY: 100 })
    fireEvent.pointerMove(v.frame(), { clientX: 300, clientY: 300 })

    expect(v.img().style.transform).toContain('translate(0px, 0px)')
  })
})

describe('opening in a new tab', () => {
  it('hands the tab its own URL, which outlives this viewer', async () => {
    const blob = new Blob(['png'])
    loaded(blob)
    const create = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:tab')
    const open = vi.spyOn(window, 'open').mockReturnValue({} as Window)
    renderViewer().load()

    await click('Open in a new tab')

    expect(create).toHaveBeenCalledWith(blob)
    expect(open).toHaveBeenCalledWith('blob:tab', '_blank')
  })

  it('a blocked popup does not leak the URL', async () => {
    loaded()
    vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:tab')
    const revoke = vi.spyOn(URL, 'revokeObjectURL')
    vi.spyOn(window, 'open').mockReturnValue(null)
    renderViewer().load()

    await click('Open in a new tab')

    expect(revoke).toHaveBeenCalledWith('blob:tab')
  })
})

describe('switching sheets', () => {
  it('the next sheet opens fitted and upright, whatever was done to the last one', async () => {
    loaded()
    const view = render(<Providers><DrawingViewer src="/a" alt="sheet" /></Providers>)
    act(() => { fireEvent.load(screen.getByAltText('sheet')) })
    await click('Actual size')
    await click('Rotate clockwise')

    view.rerender(<Providers><DrawingViewer src="/b" alt="sheet" /></Providers>)
    act(() => { fireEvent.load(screen.getByAltText('sheet')) })

    expect(screen.getByRole('button', { name: 'Fit to frame' }).textContent).toBe('10%')
    expect(screen.queryByText(/View rotated/)).not.toBeInTheDocument()
    expect(screen.getByText(/Drag to pan/)).toBeInTheDocument()
  })
})
