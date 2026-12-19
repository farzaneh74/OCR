import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { Pager } from './pager'
import { DrawingNumber } from './drawing-number'

/* ─── Pager ───────────────────────────────────────────────────────────────── */

/** The numbered buttons, and "…" where a gap is, in order. */
const pageSlots = () =>
  screen.getAllByRole('listitem').slice(1, -1)
    .map(li => within(li).queryByRole('button')?.textContent ?? '…')

describe('Pager', () => {
  it('renders nothing for a single page', () => {
    const { container } = render(<Pager total={50} page={1} perPage={50} onChange={() => {}} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('renders nothing for an empty list', () => {
    const { container } = render(<Pager total={0} page={1} perPage={50} onChange={() => {}} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('says which rows are on screen, in Persian', () => {
    render(<Pager total={120} page={3} perPage={50} onChange={() => {}} />)
    expect(screen.getByText('نمایش ۱۰۱ تا ۱۲۰ از ۱۲۰')).toBeInTheDocument()
  })

  it('always offers the first and last page, the neighbours, and gaps between', () => {
    render(<Pager total={1000} page={10} perPage={50} onChange={() => {}} />)

    expect(pageSlots()).toEqual(['۱', '…', '۹', '۱۰', '۱۱', '…', '۲۰'])
  })

  it('an ellipsis never stands in for a single hidden page', () => {
    // Page 1 of 4: showing "1 2 … 4" hides page 3 behind a symbol the same
    // width as the number it replaces.
    render(<Pager total={200} page={1} perPage={50} onChange={() => {}} />)

    expect(pageSlots()).toEqual(['۱', '۲', '۳', '۴'])
  })

  it('marks the current page', () => {
    render(<Pager total={500} page={4} perPage={50} onChange={() => {}} />)
    expect(screen.getByText('۴')).toHaveAttribute('aria-current', 'page')
  })

  it('clicking a number, next and previous all report the page', async () => {
    const onChange = vi.fn()
    render(<Pager total={500} page={4} perPage={50} onChange={onChange} />)

    await userEvent.click(screen.getByText('۵'))
    await userEvent.click(screen.getByLabelText('صفحه بعد'))
    await userEvent.click(screen.getByLabelText('صفحه قبل'))

    expect(onChange.mock.calls).toEqual([[5], [5], [3]])
  })

  it('previous does nothing on the first page, next nothing on the last', async () => {
    const onChange = vi.fn()
    const { rerender } = render(<Pager total={100} page={1} perPage={50} onChange={onChange} />)
    screen.getByLabelText('صفحه قبل').click()
    expect(screen.getByLabelText('صفحه قبل')).toBeDisabled()

    rerender(<Pager total={100} page={2} perPage={50} onChange={onChange} />)
    screen.getByLabelText('صفحه بعد').click()

    expect(onChange).not.toHaveBeenCalled()
  })

  it('a page past the end still reads sensibly', () => {
    // The list shrank under a filter while the URL still says page 9.
    render(<Pager total={120} page={9} perPage={50} onChange={() => {}} />)
    expect(screen.getByText('نمایش ۱۰۱ تا ۱۲۰ از ۱۲۰')).toBeInTheDocument()
    expect(screen.getByText('۳')).toHaveAttribute('aria-current', 'page')
  })

  it('every page control is reachable from the keyboard', async () => {
    const onChange = vi.fn()
    render(<Pager total={500} page={4} perPage={50} onChange={onChange} />)

    await userEvent.tab()
    await userEvent.tab()
    await userEvent.keyboard('{Enter}')

    expect(onChange).toHaveBeenCalledWith(1)
  })
})

/* ─── DrawingNumber ───────────────────────────────────────────────────────── */

describe('DrawingNumber', () => {
  it('isolates a Latin number inside Persian text so its groups are not reordered', () => {
    render(<DrawingNumber className="extra">34-04-01-S-Z4-014</DrawingNumber>)
    const el = screen.getByText('34-04-01-S-Z4-014')
    expect(el).toHaveAttribute('dir', 'ltr')
    expect(el).toHaveClass('extra', 'whitespace-nowrap')
  })
})
