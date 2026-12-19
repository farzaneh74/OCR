import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import IssuesPage from './IssuesPage'
import { systemApi } from '../services/api'
import { currentLocation, ok, renderAt } from '../test/render'
import type { IssueItem } from '../types'

vi.mock('../services/api', () => ({ systemApi: { issues: vi.fn() } }))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn(), info: vi.fn() } }))

const issues = vi.mocked(systemApi.issues)

const item = (over: Partial<IssueItem> = {}): IssueItem => ({
  uuid: 'r1', document_uuid: 'doc-1', document_number: '34-04-01', display_number: '34-04-01',
  source_filename: 'sheet.tif', category: 'needs_review', status: 'ready',
  warnings: [{ id: 'w1', code: 'x', severity: 'warning', message: 'key field not found',
               params: {}, status: 'open' }],
  dirty_reason: null, dirty_detail: null, error_message: null,
  created_at: '2026-09-01T00:00:00Z', processed_at: '2026-09-01T00:00:00Z',
  image_url: null, ...over,
})

function answer(items: IssueItem[], over = {}) {
  return ok({
    total: items.length, page: 1, page_size: 50, all_count: items.length,
    codes: [
      { code: 'filename_mismatch', count: 3, category: 'has_warning' },
      { code: 'processing_error', count: 1, category: 'processing_error' },
    ],
    items, ...over,
  })
}

const renderPage = () => renderAt(<IssuesPage />, { url: '/issues', path: '/issues' })

beforeEach(() => {
  vi.clearAllMocks()
  issues.mockReturnValue(answer([
    item(),
    item({ uuid: 'r2', category: 'processing_error', status: 'failed', document_uuid: null,
           document_number: null, warnings: [], error_message: 'detector timed out' }),
  ]) as never)
})

describe('the issues worklist', () => {
  it('shows a category card per log code and the pipeline log for each row', async () => {
    renderPage()

    expect(await screen.findByText('key field not found')).toBeInTheDocument()
    expect(screen.getByText('detector timed out')).toBeInTheDocument()
    // A "همه" card plus one card per distinct log code reported by the facet.
    expect(screen.getByRole('button', { name: /همهٔ اسناد دارای لاگ/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /File name names another drawing/ })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /خطا در پردازش/ })).toBeInTheDocument()
  })

  it('narrows to one log code when its card is pressed', async () => {
    renderPage()
    await screen.findByText('key field not found')

    await userEvent.click(screen.getByRole('button', { name: /File name names another drawing/ }))
    await waitFor(() => expect(issues).toHaveBeenLastCalledWith(
      expect.objectContaining({ code: 'filename_mismatch' })))
  })

  it('opens the pipeline-log detail for a row, not the parameters page', async () => {
    renderPage()
    await userEvent.click(await screen.findByText('key field not found'))
    expect(currentLocation()).toBe('/issues/r1')
  })

  it('opens the log detail for a failed run too', async () => {
    renderPage()
    await userEvent.click(await screen.findByText('detector timed out'))
    expect(currentLocation()).toBe('/issues/r2')
  })

  it('searches by file name, debounced', async () => {
    renderPage()
    await screen.findByText('key field not found')

    await userEvent.type(screen.getByRole('textbox', { name: 'جست‌وجوی اسناد' }), 'sheet')
    await waitFor(() => expect(issues).toHaveBeenLastCalledWith(
      expect.objectContaining({ q: 'sheet' })))
  })
})
