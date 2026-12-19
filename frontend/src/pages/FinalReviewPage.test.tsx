import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import FinalReviewPage from './FinalReviewPage'
import { documentsApi } from '../services/api'
import { currentLocation, fail, ok, renderAt } from '../test/render'
import type { FinalReviewDocument } from '../types'

vi.mock('../services/api', () => ({
  documentsApi: { finalReview: vi.fn() },
}))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn(), info: vi.fn() } }))

const finalReview = vi.mocked(documentsApi.finalReview)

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
    await screen.findByText('34-04-01-M-U4-501')

    // Every revision of the drawing is shown — including the first issue.
    expect(screen.getByText('A')).toBeInTheDocument()
    expect(screen.getByText('صدور اول')).toBeInTheDocument()
    // Exactly one carries the «نهایی» marker, and it is revision B.
    const final = screen.getByText('نهایی').closest('button')!
    expect(within(final).getByText('B')).toBeInTheDocument()
  })

  it('opens the document when its number is clicked', async () => {
    renderPage()
    await userEvent.click(await screen.findByText('34-04-01-M-U4-501'))
    expect(currentLocation()).toBe('/documents/d1')
  })

  it('opens a specific revision when its chip is clicked', async () => {
    renderPage()
    await screen.findByText('34-04-01-M-U4-501')
    await userEvent.click(screen.getByText('نهایی').closest('button')!)
    expect(currentLocation()).toBe('/documents/d1?revision=B')
  })

  it('searches by drawing number, debounced, and drives the request', async () => {
    renderPage()
    await screen.findByText('34-04-01-M-U4-501')
    await userEvent.type(screen.getByLabelText('جست‌وجو'), 'pump')
    await waitFor(() => expect(finalReview).toHaveBeenLastCalledWith(1, 50, 'pump'))
  })

  it('nothing to review is a calm empty state, not an error', async () => {
    finalReview.mockReturnValue(answer([], 0) as never)
    renderPage()
    expect(await screen.findByText('هنوز نقشه‌ای برای بازنگری نهایی نیست')).toBeInTheDocument()
  })

  it('a failed load is reported', async () => {
    const { toast } = await import('sonner')
    finalReview.mockReturnValue(fail(500) as never)
    renderPage()
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('دریافت فهرست ناموفق بود'))
  })
})
