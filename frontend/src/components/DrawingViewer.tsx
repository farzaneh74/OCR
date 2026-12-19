import { useCallback, useEffect, useLayoutEffect, useMemo, useReducer, useRef, useState } from 'react'
import {
  ExternalLink, Maximize, RotateCcw, RotateCw, Scaling, ZoomIn, ZoomOut,
} from 'lucide-react'
import { useAuthedImage } from '../hooks/useAuthedImage'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { num, numPercent } from '@/lib/format'
import { cn } from '@/lib/utils'

/* ═══════════════════════════════════════════════════════════════════════════
   Drawing viewer.

   These are A0 sheets at 300 dpi. A pair of +/- buttons is useless on a sheet
   that size — the only way to actually read a dimension is to grab the drawing
   and pull it around, the way you would on paper.

   So: drag to pan, wheel to zoom toward the cursor, double-click to toggle
   between fit and 100%, rotate by hand when a sheet was scanned on its side,
   and a minimap once you are zoomed in far enough to lose track of where you
   are.

   The view opens FITTED — the whole sheet in the frame. Opening at 100% was
   tried and reverted: an A0 at its own size fills the frame with one corner of
   the drawing, and an operator who cannot see the whole sheet cannot tell which
   corner. 100% is one click away.

   The pan maths runs in PHYSICAL coordinates. The image used to be placed with
   `insetInlineStart`, a logical property that mirrors under RTL, while the
   anchored-zoom correction is computed from `clientX` in unmirrored screen
   space — so every zoom nudged the sheet sideways and a few notches walked it
   off centre. The sheet's own pixels do not flip with the document direction,
   which is the reasoning the minimap already states for itself.
   ═══════════════════════════════════════════════════════════════════════════ */

const MIN_SCALE = 0.05
const MAX_SCALE = 12

const clamp = (s: number) => Math.min(MAX_SCALE, Math.max(MIN_SCALE, s))

/* ── The view, as one piece of state ───────────────────────────────────────
   Scale, pan and rotation move together and must never be updated
   independently. They used to be two `useState`s, and the wheel handler called
   `setOffset` from *inside* the `setScale` updater — a side effect in a
   function React is free to call more than once, and does call twice under
   StrictMode. The pan was therefore applied twice for one wheel notch and then
   reconciled back, which is the "it zooms twice and comes back" the operators
   reported. A reducer makes each gesture one atomic, pure transition, so there
   is nowhere for a second invocation to do damage. */
interface View { scale: number; x: number; y: number; rotation: number }

type Action =
  | { type: 'zoomAt'; factor: number; cx: number; cy: number }
  | { type: 'zoomBy'; factor: number }
  | { type: 'setScale'; scale: number }
  | { type: 'panTo'; x: number; y: number }
  | { type: 'rotate'; delta: number; refit?: number }

function reduce(view: View, action: Action): View {
  switch (action.type) {
    /* Anchored zoom: the point under the pointer stays under the pointer,
       which is what makes zooming feel like moving a lens rather than jumping.
       The pan correction is part of the same transition, not a side effect. */
    case 'zoomAt': {
      const scale = clamp(view.scale * action.factor)
      const ratio = scale / view.scale
      return {
        ...view,
        scale,
        x: action.cx - (action.cx - view.x) * ratio,
        y: action.cy - (action.cy - view.y) * ratio,
      }
    }
    case 'zoomBy':
      return { ...view, scale: clamp(view.scale * action.factor) }
    case 'setScale':
      return { ...view, scale: clamp(action.scale), x: 0, y: 0 }
    case 'panTo':
      return { ...view, x: action.x, y: action.y }
    /* Pan is deliberately kept across a rotation. Resetting it would throw the
       operator back to the middle of the sheet every time they turned it.

       `scale` is carried across untouched, and `refit` is how a FITTED view
       stays fitted: turning a sheet swaps the dimensions the fit is measured
       against, so the same scale is no longer the fitting one. Without it a
       view that was fitted silently stopped being fitted, which is the "zoom
       changes when I rotate" that was reported. */
    case 'rotate':
      return {
        ...view,
        rotation: (view.rotation + action.delta + 360) % 360,
        scale: action.refit ?? view.scale,
        ...(action.refit ? { x: 0, y: 0 } : {}),
      }
  }
}

interface Props {
  /** API path, e.g. /api/v1/documents/revisions/<uuid>/image. */
  src: string | null
  alt?: string
  /** Natural pixel size, used for the fit calculation and the readout. */
  width?: number | null
  height?: number | null
  height_?: never
}

export default function DrawingViewer({ src: path, alt, width, height }: Props) {
  // The scan is pulled through the authenticated API, never straight from
  // object storage, so what reaches the <img> is a local blob URL.
  const { url: src, blob, error: loadError, progress: fetchProgress, decoding } = useAuthedImage(path)
  const frameRef = useRef<HTMLDivElement>(null)
  const imgRef = useRef<HTMLImageElement>(null)

  const [view, dispatch] = useReducer(reduce, { scale: 1, x: 0, y: 0, rotation: 0 })
  const { scale, rotation } = view
  const [fitScale, setFitScale] = useState(1)
  const [natural, setNatural] = useState({ w: width || 0, h: height || 0 })
  const [dragging, setDragging] = useState(false)
  // True for as long as wheel events keep arriving, so the CSS transition is
  // out of the way during the gesture and back for button presses.
  const [zooming, setZooming] = useState(false)
  const zoomIdle = useRef<number>()
  const [loaded, setLoaded] = useState(false)
  const [frameSize, setFrameSize] = useState({ w: 0, h: 0 })
  // Whether the operator has done anything to the view yet — the gesture hint
  // is shown until they have.
  const [touched, setTouched] = useState(false)

  const dragState = useRef({ startX: 0, startY: 0, originX: 0, originY: 0 })

  /* A sheet turned 90° occupies its own height horizontally. Everything that
     reasons about how much room the drawing needs — the fit calculation and
     the minimap — has to ask for these, not for `natural`. */
  const effective = useMemo(
    () => (rotation % 180 === 0
      ? { w: natural.w, h: natural.h }
      : { w: natural.h, h: natural.w }),
    [natural.w, natural.h, rotation],
  )

  /* The scale that WOULD fit the sheet in the frame. */
  const computeFit = useCallback(() => {
    const frame = frameRef.current
    if (!frame || !effective.w || !effective.h) return null
    const rect = frame.getBoundingClientRect()
    return Math.min((rect.width - 32) / effective.w, (rect.height - 32) / effective.h)
  }, [effective.w, effective.h])

  /* Measured, not applied: the fit button, the `isFitted` readout and the
     minimap threshold all need the number, but the view only moves there when
     somebody asks for it. */
  const measureFit = useCallback(() => {
    const next = computeFit()
    if (next !== null) setFitScale(next)
  }, [computeFit])

  const fit = useCallback(() => {
    const next = computeFit()
    if (next === null) return
    setFitScale(next)
    dispatch({ type: 'setScale', scale: next })
  }, [computeFit])

  /* "Open in new tab" used to hand `src` straight to window.open. `src` is the
     hook's own object URL, and the hook revokes it whenever this component
     unmounts or switches sheet — so the new tab was racing a revocation it
     always lost, and opened to nothing. Mint a URL from the same blob that this
     component does not own, and let the new tab keep it.

     No refetch: the bytes are already here, and an A0 scan is not something to
     download twice for the sake of a second tab. */
  const openInNewTab = useCallback(() => {
    if (!blob) return
    const fresh = URL.createObjectURL(blob)
    const tab = window.open(fresh, '_blank')
    if (!tab) {
      // Popup blocked — nothing will ever load it, so do not leak the URL.
      URL.revokeObjectURL(fresh)
      return
    }
    // Revoking immediately cancels the load in the tab that just opened; the
    // browser only needs the URL until it has read the bytes. A minute is far
    // more than that and still bounds the leak.
    window.setTimeout(() => URL.revokeObjectURL(fresh), 60_000)
  }, [blob])

  /* The fit number is kept current as the sheet loads, the frame resizes or
     the sheet is turned. Re-fitting on resize would silently throw away a zoom
     the operator had chosen, so only the NUMBER is recomputed — except on the
     very first measurement, which is the opening view. */
  const openedFitted = useRef(false)

  /* A different sheet is a fresh opening view: fitted, upright, untouched. The
     component is not remounted when the page switches revision, so without this
     the second sheet inherited the first one's zoom and rotation. */
  useEffect(() => {
    openedFitted.current = false
    setLoaded(false)
    setTouched(false)
    dispatch({ type: 'rotate', delta: -view.rotation })
    // Only the path matters here; the rotation read is the one being undone.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path])

  /* `src` and `loaded` are dependencies as well as `computeFit`. The frame only
     exists once the image URL has arrived, and when the page already passes
     the sheet's size — as the document page does — `computeFit` never changes
     identity after that, so an effect keyed on it alone ran while there was no
     frame, found nothing to measure, and never ran again: the sheet opened at
     100% with one corner of the drawing on screen. */
  useEffect(() => {
    const next = computeFit()
    if (next === null) return
    setFitScale(next)
    if (!openedFitted.current) {
      openedFitted.current = true
      dispatch({ type: 'setScale', scale: next })
    }
  }, [computeFit, src, loaded])

  useEffect(() => {
    const onResize = () => measureFit()
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [measureFit])

  /* The minimap needs the frame in pixels. It used to take the frame element
     itself and measure it while rendering, which is neither reactive — nothing
     re-ran when the frame resized — nor safe once React renders concurrently.
     Observe the box here instead and hand the minimap a plain measurement. */
  useLayoutEffect(() => {
    const frame = frameRef.current
    if (!frame) return
    const measure = () => {
      const rect = frame.getBoundingClientRect()
      setFrameSize(prev =>
        prev.w === rect.width && prev.h === rect.height ? prev : { w: rect.width, h: rect.height })
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(frame)
    return () => observer.disconnect()
  }, [src])

  /* Wheel zoom, anchored at the cursor. One dispatch per notch.

     Keyed on `src` for the same reason as the fit: the frame is not rendered
     until the image URL exists, which is always after mount, so an effect that
     ran once on mount attached to nothing and the wheel never zoomed at all. */
  useEffect(() => {
    const frame = frameRef.current
    if (!frame) return

    const onWheel = (e: WheelEvent) => {
      e.preventDefault()
      const rect = frame.getBoundingClientRect()
      setZooming(true)
      window.clearTimeout(zoomIdle.current)
      // A wheel gesture has no end event, so it is inferred: 140ms after the
      // last notch the transition comes back for whatever moves the view next.
      zoomIdle.current = window.setTimeout(() => setZooming(false), 140)
      setTouched(true)
      dispatch({
        type: 'zoomAt',
        factor: Math.exp(-e.deltaY * 0.0016),
        cx: e.clientX - rect.left - rect.width / 2,
        cy: e.clientY - rect.top - rect.height / 2,
      })
    }

    frame.addEventListener('wheel', onWheel, { passive: false })
    return () => {
      frame.removeEventListener('wheel', onWheel)
      window.clearTimeout(zoomIdle.current)
    }
  }, [src])

  const onPointerDown = (e: React.PointerEvent) => {
    if (e.button !== 0) return
    ;(e.target as Element).setPointerCapture?.(e.pointerId)
    setTouched(true)
    dragState.current = {
      startX: e.clientX, startY: e.clientY, originX: view.x, originY: view.y,
    }
    setDragging(true)
  }

  const onPointerMove = (e: React.PointerEvent) => {
    if (!dragging) return
    const d = dragState.current
    dispatch({
      type: 'panTo',
      x: d.originX + (e.clientX - d.startX),
      y: d.originY + (e.clientY - d.startY),
    })
  }

  const endDrag = () => setDragging(false)

  const zoomBy = (factor: number) => { setTouched(true); dispatch({ type: 'zoomBy', factor }) }
  const actualSize = () => { setTouched(true); dispatch({ type: 'setScale', scale: 1 }) }
  /* A fitted view stays fitted across a rotation; any other zoom is left
     exactly where the operator put it. The fit is recomputed against the
     dimensions the rotation will produce, not the ones on screen now. */
  const rotate = (delta: number) => {
    const frame = frameRef.current
    let refit: number | undefined
    if (frame && isFitted && effective.w && effective.h) {
      const rect = frame.getBoundingClientRect()
      // Turned 90°, so the sheet's width and height swap.
      refit = Math.min((rect.width - 32) / effective.h, (rect.height - 32) / effective.w)
    }
    setTouched(true)
    dispatch({ type: 'rotate', delta, refit })
  }

  const zoomPercent = Math.round(scale * 100)
  const isFitted = Math.abs(scale - fitScale) < 0.005
  /* Shown until the first interaction teaches the gesture. It used to be keyed
     on "scale is exactly 1", on the belief that the view opens at 100% — it
     opens fitted, so the hint was never shown to anyone. */
  const untouched = !touched
  // Only worth showing the minimap once the sheet no longer fits the frame.
  const showMinimap = loaded && scale > fitScale * 1.6 && effective.w > 0

  if (!path || loadError) {
    return (
      <div className="grid min-h-80 place-items-center rounded-lg border border-border bg-secondary text-[13px] text-muted-foreground">
        {loadError ? 'The image could not be loaded' : 'No image available'}
      </div>
    )
  }

  if (!src) {
    return (
      <div className="relative h-[min(66vh,620px)] overflow-hidden rounded-lg border border-border bg-secondary">
        <Skeleton className="absolute inset-3 rounded-sm" />
        <div className="absolute inset-x-0 bottom-5 text-center text-xs text-muted-foreground">
          {decoding
            ? 'Preparing TIFF image…'
            : <>Loading image{fetchProgress ? ` — ${numPercent(fetchProgress)}` : '…'}</>}
        </div>
      </div>
    )
  }

  return (
    <div className="relative">
      <div
        ref={frameRef}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
        onDoubleClick={() => { setTouched(true); if (isFitted) actualSize(); else fit() }}
        className={cn(
          'relative h-[min(66vh,620px)] touch-none select-none overflow-hidden',
          'rounded-lg border border-border bg-secondary',
          dragging ? 'cursor-grabbing' : 'cursor-grab',
        )}
        style={{
          // Faint blueprint grid so the extent of the pan is legible. Stays
          // inline: the two stacked gradients do not survive an arbitrary
          // class value legibly.
          backgroundImage:
            'linear-gradient(var(--border-soft) 1px, transparent 1px),' +
            'linear-gradient(90deg, var(--border-soft) 1px, transparent 1px)',
          backgroundSize: '28px 28px',
        }}
      >
        {!loaded && <Skeleton className="absolute inset-3 rounded-sm" />}

        <img
          ref={imgRef}
          src={src}
          alt={alt || ''}
          draggable={false}
          onLoad={e => {
            const img = e.currentTarget
            setNatural({ w: img.naturalWidth, h: img.naturalHeight })
            setLoaded(true)
          }}
          style={{
            // PHYSICAL left, not `insetInlineStart`. The logical property
            // mirrors under RTL while the anchored-zoom correction below is
            // computed in unmirrored screen space, so the two disagreed and
            // every zoom walked the sheet sideways. The drawing's own pixels
            // do not flip with the document direction.
            position: 'absolute', left: '50%', top: '50%',
            // The layout box MUST be the sheet's true pixel size, because the
            // fit calculation works against natural.w/h. Tailwind preflight
            // ships `img,video{max-width:100%;height:auto}`, and an inline
            // `width` does not override a max-width — so the box was being
            // clamped to the frame (~1000px) while the transform still shrank
            // it as though it were 9479px, and a fit that reported 9% drew the
            // sheet at roughly a ninth of that. Opt this one image out.
            maxWidth: 'none',
            width: natural.w || 'auto',
            height: natural.h || 'auto',
            // Rotation sits between the centring translate and the scale, so it
            // turns about the sheet's own centre; the anchored-zoom maths above
            // stays in screen space and keeps working at any angle.
            transform: `translate(${view.x}px, ${view.y}px) translate(-50%, -50%) `
              + `rotate(${rotation}deg) scale(${scale})`,
            transformOrigin: 'center center',
            // No transition on a continuous gesture. Each wheel notch
             // restarted the animation from wherever the last one had got to,
             // so a run of them rendered as the sheet lurching and springing
             // back rather than tracking the cursor. Buttons still animate.
            transition: dragging || zooming ? 'none'
              : 'transform var(--dur-base) var(--ease-out)',
            imageRendering: scale > 2 ? 'pixelated' : 'auto',
            boxShadow: 'var(--shadow-lg)',
            background: '#fff',
            opacity: loaded ? 1 : 0,
            willChange: 'transform',
          }}
        />

        {/* Controls float over the sheet so they never take space from it. */}
        <div className="absolute bottom-3 end-3 flex items-center gap-0.5 rounded-full border border-border bg-card/90 p-[3px] shadow-[var(--shadow-md)] backdrop-blur-[10px]">
          <ViewerButton onClick={() => zoomBy(1 / 1.35)} label="Zoom out">
            <ZoomOut />
          </ViewerButton>
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                variant="ghost"
                size="sm"
                onClick={fit}
                aria-label="Fit to frame"
                className="h-7 min-w-[52px] rounded-full px-2.5 text-[11.5px] font-bold text-muted-foreground tabular-nums"
              >
                {numPercent(zoomPercent)}
              </Button>
            </TooltipTrigger>
            <TooltipContent dir="ltr">Fit to frame</TooltipContent>
          </Tooltip>
          <ViewerButton onClick={() => zoomBy(1.35)} label="Zoom in">
            <ZoomIn />
          </ViewerButton>
          <span className="mx-[3px] h-[18px] w-px bg-border" />
          <ViewerButton onClick={() => rotate(-90)} label="Rotate counter-clockwise">
            <RotateCcw />
          </ViewerButton>
          <ViewerButton onClick={() => rotate(90)} label="Rotate clockwise">
            <RotateCw />
          </ViewerButton>
          <span className="mx-[3px] h-[18px] w-px bg-border" />
          <ViewerButton onClick={() => { setTouched(true); fit() }} label="Fit" active={isFitted}>
            <Maximize />
          </ViewerButton>
          <ViewerButton onClick={actualSize} label="Actual size" active={Math.abs(scale - 1) < 0.005}>
            <Scaling />
          </ViewerButton>
          <ViewerButton onClick={openInNewTab} label="Open in a new tab">
            <ExternalLink />
          </ViewerButton>
        </div>

        {showMinimap && (
          <Minimap src={src} natural={effective} rotation={rotation}
            scale={scale} offset={{ x: view.x, y: view.y }} frame={frameSize} />
        )}

        {/* Shown until the first interaction teaches the gesture. */}
        {loaded && untouched && (
          <div className="pointer-events-none absolute bottom-3.5 start-3 rounded-full bg-card/80 px-2.5 py-1 text-[11px] text-muted-foreground">
            Drag to pan · scroll to zoom · double-click for actual size
          </div>
        )}
      </div>

      {natural.w > 0 && (
        <div className="mt-2 flex flex-wrap gap-3.5 text-[11.5px] text-muted-foreground">
          <span>Original size: {num(natural.w)} × {num(natural.h)} px</span>
          {rotation !== 0 && <span>View rotated: {num(rotation)}°</span>}
        </div>
      )}
    </div>
  )
}

/**
 * One control in the floating bar. `active` marks the view the button would
 * put you in when you are already in it — fit, and 100% — so the two are not
 * both offered as if neither were current.
 */
function ViewerButton({ onClick, label, active, children }: {
  onClick: () => void; label: string; active?: boolean; children: React.ReactNode
}) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          variant={active ? 'secondary' : 'ghost'}
          size="icon"
          onClick={onClick}
          aria-label={label}
          aria-pressed={active}
          className={cn('rounded-full text-muted-foreground', active && 'text-primary')}
        >
          {children}
        </Button>
      </TooltipTrigger>
      <TooltipContent dir="ltr">{label}</TooltipContent>
    </Tooltip>
  )
}

/**
 * Shows which part of the sheet is on screen once it no longer fits.
 *
 * `natural` is the sheet's EFFECTIVE size — already swapped when the view is
 * turned 90° — so every ratio below is computed against the footprint the
 * drawing actually occupies. `frame` is the frame's measured size, not the
 * element: measuring here would mean reading layout during render.
 */
function Minimap({ src, natural, rotation, scale, offset, frame }: {
  src: string
  natural: { w: number; h: number }
  rotation: number
  scale: number
  offset: { x: number; y: number }
  frame: { w: number; h: number }
}) {
  if (!frame.w || !frame.h || !natural.w || !natural.h) return null

  const boxW = 132
  const boxH = Math.max(44, Math.round((boxW * natural.h) / natural.w))
  const turned = rotation % 180 !== 0

  // Viewport size in sheet pixels, expressed as a fraction of the whole sheet.
  const visibleW = Math.min(1, frame.w / (natural.w * scale))
  const visibleH = Math.min(1, frame.h / (natural.h * scale))
  const centreX = 0.5 - offset.x / (natural.w * scale)
  const centreY = 0.5 - offset.y / (natural.h * scale)

  const left = Math.min(1 - visibleW, Math.max(0, centreX - visibleW / 2))
  const top = Math.min(1 - visibleH, Math.max(0, centreY - visibleH / 2))

  return (
    <div
      className="pointer-events-none absolute start-3 top-3 overflow-hidden rounded-sm border border-border bg-card shadow-[var(--shadow-md)]"
      style={{
        width: boxW, height: boxH,
        animation: 'fade-in var(--dur-fast) var(--ease) both',
      }}
    >
      {/* Laid out at the UNrotated footprint and then turned, so the thumbnail
          fills the (already swapped) box instead of being letterboxed in it. */}
      <img
        src={src} alt=""
        className="absolute opacity-55"
        style={{
          left: '50%', top: '50%',
          width: turned ? boxH : boxW,
          height: turned ? boxW : boxH,
          maxWidth: 'none',
          objectFit: 'fill',
          transform: `translate(-50%, -50%) rotate(${rotation}deg)`,
        }}
      />
      {/* Physical left/top, not logical: this box tracks the sheet's own
          pixels, which do not flip with the document direction. */}
      <div
        className="absolute rounded-[2px] border-[1.5px] border-primary bg-primary/15"
        style={{
          left: `${left * 100}%`, top: `${top * 100}%`,
          width: `${visibleW * 100}%`, height: `${visibleH * 100}%`,
        }}
      />
    </div>
  )
}
