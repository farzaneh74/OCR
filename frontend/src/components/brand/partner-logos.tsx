import { useState } from 'react'
import { cn } from '@/lib/utils'
import { IrisaLogo } from './irisa-logo'

/**
 * Credits row: who built the system, and who it was built for.
 *
 * The Mobarakeh mark is the customer's own logo and is loaded as a file rather
 * than hand-drawn — reproducing someone else's calligraphic wordmark by eye
 * would be visibly wrong on their own brand. If the file is ever missing,
 * `onError` swaps in a plain type fallback so the row never shows a broken
 * image.
 */

const MOBARAKEH_SRC = '/logos/msc_logo.webp'

function MobarakehMark({ className }: { className?: string }) {
  const [failed, setFailed] = useState(false)

  if (failed) {
    return (
      <span
        className={cn(
          'inline-flex items-center justify-center rounded-md border border-border',
          'bg-card px-4 py-2 text-center text-[13px] font-bold leading-tight text-foreground',
          className,
        )}
      >
        مجتمع فولاد مبارکه
      </span>
    )
  }

  return (
    <img
      src={MOBARAKEH_SRC}
      alt="مجتمع فولاد مبارکه اصفهان"
      onError={() => setFailed(true)}
      // The customer mark is monochrome line-art; on the dark theme it would
      // disappear against the background, so it inverts there.
      className={cn('w-auto object-contain dark:invert', className)}
      loading="lazy"
    />
  )
}

export function PartnerLogos({ className }: { className?: string }) {
  return (
    <div className={cn('flex flex-wrap items-center justify-center gap-x-12 gap-y-8', className)}>
      <figure className="flex flex-col items-center gap-3">
        <IrisaLogo className="h-14 w-auto" />
        <figcaption className="max-w-[15rem] text-center text-[11.5px] leading-relaxed text-muted-foreground">
          توسعه‌یافته توسط
          <span className="mt-0.5 block font-semibold text-foreground">
            شرکت بین‌المللی سیستم‌ها و اتوماسیون
          </span>
        </figcaption>
      </figure>

      <span aria-hidden className="hidden h-12 w-px bg-border sm:block" />

      <figure className="flex flex-col items-center gap-3">
        {/* The supplied file is a 1030x1030 canvas whose mark occupies only the
            middle third of it (bbox y 341-688, centred), so rendered to fit a
            56px row the wordmark comes out ~19px tall against IRISA's 56px.
            The image is therefore rendered at 144px and the row clips it back
            to 56px: 144 x 347/1030 puts the mark at ~48px, optically matched to
            the logo beside it. The mark is centred in its canvas, so clipping
            takes the empty margins and nothing else.

            An earlier attempt used max-h here, which does nothing — max-height
            caps, it cannot stretch, so `h-full` won and the mark stayed tiny.
            Trimming the asset itself is the real fix; this works until then. */}
        <div className="flex h-14 items-center justify-center overflow-hidden">
          <MobarakehMark className="h-36 max-w-none" />
        </div>
        <figcaption className="max-w-[15rem] text-center text-[11.5px] leading-relaxed text-muted-foreground">
          برای
          <span className="mt-0.5 block font-semibold text-foreground">
            مجتمع فولاد مبارکه اصفهان
          </span>
        </figcaption>
      </figure>
    </div>
  )
}
