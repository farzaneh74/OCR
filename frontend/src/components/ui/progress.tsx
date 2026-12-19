import * as React from "react"
import { Progress as ProgressPrimitive } from "radix-ui"

import { cn } from "@/lib/utils"

/**
 * LOCAL PATCH — do not lose this on `shadcn add progress --overwrite`.
 *
 * The upstream component positions the indicator with a physical
 * `transform: translateX(-${100 - value}%)`. On an RTL page that fills the bar
 * from the wrong edge, and because it is an inline style no utility class can
 * override it — every RTL consumer would need its own `rtl:-scale-x-100` hack.
 *
 * Sizing the indicator with the logical `inline-size` instead is direction-
 * agnostic: a block child starts at the inline start on its own, which is the
 * right edge under `dir="rtl"` and the left edge under `dir="ltr"`. Same
 * animation, no mirroring, correct in both directions.
 */
function Progress({
  className,
  value,
  ...props
}: React.ComponentProps<typeof ProgressPrimitive.Root>) {
  return (
    <ProgressPrimitive.Root
      data-slot="progress"
      className={cn(
        "relative flex h-1 w-full items-center overflow-x-hidden rounded-md bg-muted",
        className
      )}
      {...props}
    >
      <ProgressPrimitive.Indicator
        data-slot="progress-indicator"
        className="h-full bg-primary transition-all"
        style={{ inlineSize: `${value || 0}%` }}
      />
    </ProgressPrimitive.Root>
  )
}

export { Progress }
