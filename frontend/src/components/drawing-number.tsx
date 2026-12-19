import { cn } from '@/lib/utils'

/**
 * A drawing number rendered inside Persian text.
 *
 * The drawing number is Latin text sitting in an RTL page. Left as one plain
 * string, the bidi algorithm reorders the hyphenated groups and
 * "34-04-01-S-Z4-014" renders as "S-Z4-014 ... -34-04-01". Marking the run LTR
 * keeps it as written.
 *
 * This guard was previously repeated inline at seven call sites across the
 * pages, the tree and the landing page — and was the kind of thing that quietly
 * goes missing in a rewrite. It lives in one place now.
 */
export function DrawingNumber({
  children,
  className,
  ...props
}: React.ComponentProps<'span'>) {
  return (
    <span
      dir="ltr"
      className={cn(
        'code inline-block text-start tabular-nums whitespace-nowrap',
        className,
      )}
      {...props}
    >
      {children}
    </span>
  )
}
