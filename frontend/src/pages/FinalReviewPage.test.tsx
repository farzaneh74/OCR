import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import FinalReviewPage from './FinalReviewPage'
import { documentsApi } from '../services/api'
import { currentLocation, fail, ok, renderAt } from '../test/render'
import type { FinalReviewDocument } from '../types'

vi.mock('../services/api', () => ({
  documentsApi: { finalReview: vi.fn(), facets: vi.fn() },
}))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn(), info: vi.fn() } }))

const finalReview = vi.mocked(documentsApi.finalReview)
const facets = vi.mocked(documentsApi.facets)

const doc = (over: Partial<FinalReviewDocument> = {}): FinalReviewDocument => ({
  uuid: 'd1', full_number: '34-04-01-M-U4-501', display_number: null,
  description: 'PIPING ARRANGEMENT', latest_revision_code: 'B', revision_count: 3,
  updated_at: '2026-09-01T00:00:00Z',
  revisions: [
    { uuid: 'rB', revision_code: 'B', is_latest: true, status: 'ready', is_edited: false, source_filename: 'b.png', created_at: '2026-09-01T00:00:00Z' },
    { uuid: 'rA', revision_code: 'A', is_latest: false, status: 'ready', is_edited: false, source_filename: 'a.png', created_at: '2026-08-01T00:00:00Z' },
    { uuid: 'r0', revision_code: '', is_latest: false, status: 'ready', is_edited: false, source_filename: '0.png', created_at: '2026-07-01T00:00:00Z' },
  ],
  ...over,
})

const answer = (items: FinalReviewDocument[], total = items.length) =>
  ok({ total, page: 1, page_size: 50, items })

const renderPage = () => renderAt(<FinalReviewPage />, { url: '/final-review', path: '/final-review' })

beforeEach(() => {
  vi.clearAllMocks()
  finalReview.mockReturnValue(answer([doc()]) as never)
})

describe('FinalReviewPage', () => {
  it('lists each drawing with all its revisions, the latest marked as final', async () => {
    renderPage()
    await screen.findByText('340401MU4501')

    // Every revision of the drawing is shown — including the first issue.
    expect(screen.getByText('A')).toBeInTheDocument()
    expect(screen.getByText('صدور اول')).toBeInTheDocument()
    // Exactly one carries the «نهایی» marker, and it is revision B.
    const final = screen.getByText('نهایی').closest('button')!
    expect(within(final).getByText('B')).toBeInTheDocument()
  })

  it('shows the format of every revision, whether a drawing has one format or several', async () => {
    finalReview.mockReturnValue(answer([
      doc({ uuid: 'd1', revisions: [
        { uuid: 'rC', revision_code: 'C', is_latest: true, status: 'ready', is_edited: false, source_filename: 'c.pdf', source_format: 'pdf', created_at: '2026-09-03T00:00:00Z' },
        { uuid: 'rB', revision_code: 'B', is_latest: false, status: 'ready', is_edited: false, source_filename: 'b.TIFF', created_at: '2026-09-02T00:00:00Z' },
        { uuid: 'rA', revision_code: 'A', is_latest: false, status: 'ready', is_edited: false, source_filename: 'a.tif', created_at: '2026-09-01T00:00:00Z' },
      ] }),
      doc({ uuid: 'd2', full_number: '34-04-01-M-U4-502', source_filename: '340401MU4502.png', revisions: [
        { uuid: 'rX', revision_code: 'A', is_latest: true, status: 'ready', is_edited: false, source_filename: 'x.png', created_at: '2026-09-01T00:00:00Z' },
        { uuid: 'rY', revision_code: '', is_latest: false, status: 'ready', is_edited: false, source_filename: 'y.png', created_at: '2026-08-01T00:00:00Z' },
      ] }),
    ]) as never)
    renderPage()
    await screen.findAllByText('نهایی')

    const chips = (uuid: string) => [...document.querySelectorAll(`[data-return-id="${uuid}"] [data-format]`)]
      .map(e => e.textContent)
    expect(chips('d1')).toEqual(['PDF', 'TIFF', 'TIF'])
    expect(chips('d2')).toEqual(['PNG', 'PNG'])
    // The card also names every format the drawing came in as, once each.
    expect(document.querySelector('[data-return-id="d1"] [aria-label="قالب‌ها"]')).toHaveTextContent('PDFTIFFTIF')
    expect(document.querySelector('[data-return-id="d2"] [aria-label="قالب‌ها"]')).toHaveTextContent(/^PNG$/)
  })

  it('opens the document when its number is clicked', async () => {
    renderPage()
    await userEvent.click(await screen.findByText('340401MU4501'))
    expect(currentLocation()).toBe('/documents/d1')
  })

  it('opens a specific revision when its chip is clicked', async () => {
    renderPage()
    await screen.findByText('340401MU4501')
    await userEvent.click(screen.getByText('نهایی').closest('button')!)
    expect(currentLocation()).toBe('/documents/d1?revision=B')
  })

  it('searches by drawing number, debounced, and drives the request', async () => {
    renderPage()
    await screen.findByText('340401MU4501')
    await userEvent.type(screen.getByLabelText('جست‌وجو'), 'pump')
    await waitFor(() => expect(finalReview).toHaveBeenLastCalledWith(1, 50, 'pump'))
  })

  it('titles a card by its file name, with the drawing number read and its sheet beneath', async () => {
    finalReview.mockReturnValue(answer([doc({
      source_filename: '34-06-40-V-10-667.tif', drawing_number_core: '34-06-40-V-10-667',
      full_number: '34-06-40-V-10-667-001', sheet_number: '001',
    })]) as never)
    renderPage()

    const title = await screen.findByText('34-06-40-V-10-667.tif')
    expect(title.closest('a')).toHaveAttribute('href', '/documents/d1')
    const card = within(title.closest('[data-return-id]') as HTMLElement)
    expect(card.getByText('340640V10667')).toBeInTheDocument()
    expect(card.getByText('Sheet')).toBeInTheDocument()
    expect(card.getByText('001')).toBeInTheDocument()
  })

  it('coming back from a drawing brings its card into view', async () => {
    finalReview.mockReturnValue(answer([doc(), doc({ uuid: 'd2', full_number: '34-04-01-M-U4-502' })]) as never)
    const { unmount } = renderPage()
    await userEvent.click(await screen.findByText('340401MU4502'))
    expect(currentLocation()).toBe('/documents/d2')
    unmount()

    renderPage()
    const card = (await screen.findByText('340401MU4502')).closest('[data-return-id]')!
    await waitFor(() => expect(card).toHaveAttribute('data-returned'))
    expect(screen.getByText('340401MU4501').closest('[data-return-id]')).not.toHaveAttribute('data-returned')
  })

  it('nothing to review is a calm empty state, not an error', async () => {
    finalReview.mockReturnValue(answer([], 0) as never)
    renderPage()
    expect(await screen.findByText('هنوز نقشه‌ای برای بازنگری نهایی نیست')).toBeInTheDocument()
  })

  it('an empty list says what the archive does hold, and where the rest went', async () => {
    finalReview.mockReturnValue(answer([], 0) as never)
    facets.mockReturnValue(ok({ total: 45, needs_review: 45 }) as never)
    renderPage()

    const why = await screen.findByTestId('final-review-why')
    expect(why).toHaveTextContent('۴۵ سند در آرشیو هست، اما هیچ‌کدام بدون «نیازمند بررسی» نیست.')
    expect(within(why).getByRole('link', { name: /۴۵ سند نیازمند بررسی/ })).toHaveAttribute(
      'href', '/browse?attention=needs_review')
    expect(within(why).getByRole('link', { name: /کنارگذاشته‌شده/ })).toHaveAttribute('href', '/rejected')
  })

  it('an empty archive says the files are still queued or set aside', async () => {
    finalReview.mockReturnValue(answer([], 0) as never)
    facets.mockReturnValue(ok({ total: 0, needs_review: 0 }) as never)
    renderPage()

    expect(await screen.findByTestId('final-review-why'))
      .toHaveTextContent('هنوز هیچ سندی در آرشیو ثبت نشده است')
  })

  it('a failed load is reported', async () => {
    const { toast } = await import('sonner')
    finalReview.mockReturnValue(fail(500) as never)
    renderPage()
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('دریافت فهرست ناموفق بود'))
  })
})
