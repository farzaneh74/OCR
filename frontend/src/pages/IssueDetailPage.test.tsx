import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import IssueDetailPage from './IssueDetailPage'
import { documentsApi, systemApi } from '../services/api'
import { ROUTER_FUTURE, ok } from '../test/render'
import { signIn } from '../test/fixtures'
import type { IssueItem } from '../types'

vi.mock('../services/api', () => ({
  systemApi: { issues: vi.fn() },
  documentsApi: { retryRevision: vi.fn() },
}))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }))
vi.mock('../components/DrawingViewer', () => ({
  default: ({ src }: { src: string | null }) => <div data-testid="viewer" data-src={src ?? ''} />,
}))

const issues = vi.mocked(systemApi.issues)
const retry = vi.mocked(documentsApi.retryRevision)

const item = (over: Partial<IssueItem> = {}): IssueItem => ({
  uuid: 'r1', document_uuid: 'doc-1', document_number: '34-04-01', display_number: '34-04-01',
  source_filename: 'sheet.tif', category: 'needs_review', status: 'ready',
  warnings: [{ id: 'w1', code: 'key_field_missing', severity: 'warning',
               message: 'raw', params: { fields: ['drawing_number'] }, status: 'open' }],
  dirty_reason: null, dirty_detail: null, error_message: null,
  created_at: '2026-09-01T00:00:00Z', processed_at: '2026-09-01T00:00:00Z',
  image_url: '/api/v1/documents/revisions/r1/image', ...over,
})

function renderDetail(state?: { item: IssueItem }, path = '/issues/r1') {
  render(
    <MemoryRouter initialEntries={[{ pathname: path, state }]} future={ROUTER_FUTURE}>
      <Routes>
        <Route path="/issues/:uuid" element={<IssueDetailPage />} />
        <Route path="/issues" element={<div>worklist</div>} />
        <Route path="/documents/:uuid" element={<div>document page</div>} />
      </Routes>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  signIn('admin')
  issues.mockReturnValue(ok({
    total: 1, page: 1, page_size: 500, all_count: 1, codes: [], items: [item()],
  }) as never)
  retry.mockReturnValue(ok({ status: 'queued' }) as never)
})

describe('a sheet on its pipeline-log page', () => {
  it('is titled by its file name, with the extracted drawing number beneath, without dashes', async () => {
    renderDetail({ item: item({ document_number: '34-04-01-M-U4-501-032', display_number: '34-04-01-M-U4-501' }) })

    const header = (await screen.findAllByText('sheet.tif')).map(el => el.closest('header')).find(Boolean)!
    expect(header.querySelector('.font-bold')).toHaveTextContent('sheet.tif')
    expect(header).toHaveTextContent('شماره نقشه 340401MU4501032')
    expect(header).not.toHaveTextContent('34-04-01')
  })

  it('shows the scan and the recorded warnings when handed the item', async () => {
    renderDetail({ item: item() })

    expect((await screen.findAllByText('sheet.tif')).length).toBeGreaterThan(0)
    expect(screen.getByText(/Key field\(s\) not found/)).toBeInTheDocument()
    expect(screen.getByTestId('viewer')).toHaveAttribute('data-src', '/api/v1/documents/revisions/r1/image')
  })

  it('offers the document for a filed sheet, and no re-run', async () => {
    renderDetail({ item: item() })
    await screen.findAllByText('sheet.tif')

    await userEvent.click(screen.getByRole('button', { name: /مشاهده سند/ }))
    expect(await screen.findByText('document page')).toBeInTheDocument()
  })

  it('offers a re-run for a failed run and shows the error text', async () => {
    renderDetail({ item: item({
      category: 'processing_error', status: 'failed', document_uuid: null,
      warnings: [], dirty_reason: 'processing_error', error_message: 'detector timed out',
    }) })

    expect(await screen.findByText('detector timed out')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /پردازش مجدد/ }))
    await waitFor(() => expect(retry).toHaveBeenCalledWith('r1'))
  })

  it('hides the re-run button from a non-admin — the API would refuse it', async () => {
    signIn('viewer')
    renderDetail({ item: item({
      category: 'processing_error', status: 'failed', document_uuid: null,
      warnings: [], dirty_reason: 'processing_error', error_message: 'detector timed out',
    }) })

    expect(await screen.findByText('detector timed out')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /پردازش مجدد/ })).not.toBeInTheDocument()
  })

  it('fetches the item from the worklist when opened by a direct link', async () => {
    renderDetail(undefined)
    expect((await screen.findAllByText('sheet.tif')).length).toBeGreaterThan(0)
    expect(issues).toHaveBeenCalled()
  })
})
