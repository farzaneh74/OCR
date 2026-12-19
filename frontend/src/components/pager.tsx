import { ChevronLeft, ChevronRight } from 'lucide-react'
import { fa } from '@/lib/format'
import { Button } from '@/components/ui/button'
import {
  Pagination, PaginationContent, PaginationEllipsis, PaginationItem,
} from '@/components/ui/pagination'

/**
 * Paged list footer: a Persian "showing x–y of z" line plus page links.
 *
 * Both the archive and the rejected queue grew their own near-identical copy of
 * this during the shadcn migration. This is the union of the two — the archive's
 * version had previous/next arrows, the rejected one did not.
 */
export function Pager({ total, page, perPage, onChange, alwaysShow = false }: {
  total: number
  page: number
  perPage: number
  onChange: (p: number) => void
  /** Show the range line even when everything fits on one page - a list
      footer that says how many it holds. */
  alwaysShow?: boolean
}) {
  const pages = Math.max(1, Math.ceil(total / perPage))
  if (pages <= 1 && !(alwaysShow && total > 0)) return null

  // A URL can name a page past the end — the list shrank under a filter since
  // the link was made. Everything shown is worked out from a page that exists,
  // or the range reads "۴۰۱–۱۲۰ از ۱۲۰".
  const current = Math.min(Math.max(1, page), pages)

  // Always the first and last page and the three around the cursor. A gap of
  // exactly one page shows that page's number: an ellipsis is the same width
  // as the number it would hide, so hiding it only costs a click. Negative
  // entries mark real gaps.
  const shown = [...new Set([1, pages, current - 1, current, current + 1])]
    .filter(i => i >= 1 && i <= pages)
    .sort((a, b) => a - b)
  const slots: number[] = []
  shown.forEach((i, index) => {
    const previous = shown[index - 1]
    if (previous !== undefined && i - previous === 2) slots.push(i - 1)
    else if (previous !== undefined && i - previous > 2) slots.push(-i)
    slots.push(i)
  })

  const first = (current - 1) * perPage + 1
  const last = Math.min(current * perPage, total)

  return (
    <div className="flex flex-wrap items-center justify-between gap-3">
      <span className="text-[11.5px] text-muted-foreground">
        نمایش {fa(first)} تا {fa(last)} از {fa(total)}
      </span>

      <Pagination className="mx-0 w-auto">
        <PaginationContent>
          {/* Real buttons, not PaginationLink. That renders an <a> with no href,
              which is not focusable: Tab skipped the whole pager and a keyboard
              user could not change page at all. */}
          <PaginationItem>
            {/* RTL: "previous" points at the inline start, which is the right —
                hence the right-pointing chevron, and the left-pointing one below. */}
            <Button
              variant="ghost"
              size="icon"
              aria-label="صفحه قبل"
              disabled={current === 1}
              onClick={() => onChange(current - 1)}
            >
              <ChevronRight className="size-3.5" aria-hidden />
            </Button>
          </PaginationItem>

          {slots.map(i =>
            i < 0 ? (
              <PaginationItem key={i}><PaginationEllipsis /></PaginationItem>
            ) : (
              <PaginationItem key={i}>
                <Button
                  variant="ghost" className={i === current ? 'bg-accent font-bold text-primary hover:bg-accent' : undefined}
                  size="icon"
                  aria-current={i === current ? 'page' : undefined}
                  onClick={() => onChange(i)}
                >
                  {fa(i)}
                </Button>
              </PaginationItem>
            ),
          )}

          <PaginationItem>
            <Button
              variant="ghost"
              size="icon"
              aria-label="صفحه بعد"
              disabled={current === pages}
              onClick={() => onChange(current + 1)}
            >
              <ChevronLeft className="size-3.5" aria-hidden />
            </Button>
          </PaginationItem>
        </PaginationContent>
      </Pagination>
    </div>
  )
}
