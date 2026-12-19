import { cn } from '@/lib/utils'

/**
 * The IRISA mark — شرکت بین‌المللی سیستم‌ها و اتوماسیون.
 *
 * Authored as inline SVG rather than a file under /public on purpose: an SVG
 * loaded through <img> is its own document and cannot reach the page's fonts,
 * so the Persian wordmark would fall back to a system face and render wrong.
 * Inline, it inherits Vazirmatn like everything else.
 *
 * Brand colours are fixed, not tokenised — a logo that shifts hue with the
 * theme is no longer the logo. The navy sits on `currentColor`-independent
 * values and stays legible on both the light and dark page backgrounds.
 */
export function IrisaLogo({
  className,
  title = 'ایریسا',
  ...props
}: React.ComponentProps<'svg'> & { title?: string }) {
  return (
    <svg
      viewBox="0 0 450 450"
      role="img"
      aria-label={title}
      className={cn('h-auto w-full', className)}
      {...props}
    >
      {/* The diamond. Drawn with a matching round-joined stroke so the four
          points read as softened, the way the printed mark does. */}
      <path
        d="M225 104 L346 225 L225 346 L104 225 Z"
        fill="#2B3A8C"
        stroke="#2B3A8C"
        strokeWidth="26"
        strokeLinejoin="round"
      />

      {/* The banner sits over the diamond's waist, clipping its left and
          right points — that overlap is the whole identity of the mark. */}
      <rect x="45" y="168" width="360" height="112" rx="17" fill="#35A5DE" />

      <text
        x="128"
        y="224"
        fill="#FFFFFF"
        fontFamily="Vazirmatn, system-ui, sans-serif"
        fontSize="62"
        fontWeight="700"
        letterSpacing="1"
        textAnchor="middle"
        dominantBaseline="central"
        direction="ltr"
      >
        IRISA
      </text>

      <text
        x="318"
        y="224"
        fill="#FFFFFF"
        fontFamily="Vazirmatn, system-ui, sans-serif"
        fontSize="58"
        fontWeight="700"
        textAnchor="middle"
        dominantBaseline="central"
        direction="rtl"
      >
        ایریسا
      </text>
    </svg>
  )
}
