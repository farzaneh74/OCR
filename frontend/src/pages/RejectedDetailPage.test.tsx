import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import RejectedDetailPage from './RejectedDetailPage'
import { documentsApi, systemApi } from '../services/api'
import { ROUTER_FUTURE, fail, ok } from '../test/render'
import { signIn } from '../test/fixtures'
import type { RejectedItem } from '../types'

vi.mock('../services/api', () => ({
  systemApi: { rejected: vi.fn() },
  documentsApi: { retryRevision: vi.fn() },
}))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }))
// The viewer fetches an authenticated image and paints to a canvas; neither is
// what this page's own logic is about.
vi.mock('../components/DrawingViewer', () => ({
  default: ({ src }: { src: string | null }) => <div data-testid="viewer" data-src={src ?? ''} />,
}))

const rejected = vi.mocked(systemApi.rejected)
const retry = vi.mocked(documentsApi.retryRevision)

const item = (over: Partial<RejectedItem> = {}): RejectedItem => ({
  uuid: 'r1', source_filename: 'scan_1.png', source_path: '/archive/scan_1.png',
  status: 'dirty', dirty_reason: 'no_title_block', dirty_detail: 'the title block was not found',
  error_message: null, created_at: '2026-09-01T00:00:00Z',
  image_url: '/api/v1/documents/revisions/r1/image', attempts: 2, ...over,
})

function renderDetail(state?: { item: RejectedItem }) {
  render(
    <MemoryRouter initialEntries={[{ pathname: '/rejected/r1', state }]} future={ROUTER_FUTURE}>
      <Routes>
        <Route path="/rejected/:uuid" element={<RejectedDetailPage />} />
        <Route path="/rejected" element={<div>worklist</div>} />
      </Routes>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  signIn('admin')
  rejected.mockReturnValue(ok({ total: 1, page: 1, page_size: 500, by_reason: {}, items: [item()] }) as never)
  retry.mockReturnValue(ok({ status: 'queued' }) as never)
})

describe('a set-aside sheet on its own page', () => {
  it('is titled by its file name, with the drawing number read from it beneath', async () => {
    renderDetail({ item: item({ display_number: '34-04-01-M-U4-501' }) })

    const header = (await screen.findAllByText('scan_1.png'))
      .map(el => el.closest('header')).find(Boolean)!
    expect(header.querySelector('.font-bold')).toHaveTextContent('scan_1.png')
    expect(header).toHaveTextContent('شماره نقشه 340401MU4501')
  })

  it('shows the scan, the reason and the detail when handed the item', async () => {
    renderDetail({ item: item() })

    // The filename shows twice — in the header and in the file table beside the scan.
    expect((await screen.findAllByText('scan_1.png')).length).toBeGreaterThan(0)
    expect(screen.getByText('the title block was not found')).toBeInTheDocument()
    // Reason shown, and the scan handed to the zoom/rotate viewer.
    expect(screen.getAllByText('کادر عنوان پیدا نشد').length).toBeGreaterThan(0)
    expect(screen.getByTestId('viewer')).toHaveAttribute('data-src', '/api/v1/documents/revisions/r1/image')
    // Not fetched: it arrived in the navigation.
    expect(rejected).not.toHaveBeenCalled()
  })

  it('a direct link with no state finds the sheet by re-reading the worklist', async () => {
    renderDetail()

    expect((await screen.findAllByText('scan_1.png')).length).toBeGreaterThan(0)
    expect(rejected).toHaveBeenCalled()
  })

  it('a sheet that is no longer set aside says so', async () => {
    rejected.mockReturnValue(ok({ total: 0, page: 1, page_size: 500, by_reason: {}, items: [] }) as never)
    renderDetail()

    expect(await screen.findByText('این سند یافت نشد')).toBeInTheDocument()
  })

  it('a sheet with no scan says the image is missing', async () => {
    renderDetail({ item: item({ image_url: null }) })

    expect(await screen.findByText('تصویری ذخیره نشده است')).toBeInTheDocument()
  })

  it('retrying queues the sheet and returns to the worklist', async () => {
    renderDetail({ item: item() })
    await screen.findAllByText('scan_1.png')

    await userEvent.click(screen.getByRole('button', { name: /پردازش مجدد/ }))

    expect(retry).toHaveBeenCalledWith('r1')
    expect(await screen.findByText('worklist')).toBeInTheDocument()
  })

  it('a failed retry keeps you on the page', async () => {
    const { toast } = await import('sonner')
    retry.mockReturnValue(fail(500) as never)
    renderDetail({ item: item() })
    await screen.findAllByText('scan_1.png')

    await userEvent.click(screen.getByRole('button', { name: /پردازش مجدد/ }))

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('ارسال مجدد ناموفق بود'))
    expect(screen.getAllByText('scan_1.png').length).toBeGreaterThan(0)
  })

  it('a viewer sees the same sheet with no re-run button', async () => {
    signIn('viewer')
    renderDetail({ item: item() })

    expect((await screen.findAllByText('scan_1.png')).length).toBeGreaterThan(0)
    expect(screen.queryByRole('button', { name: /پردازش مجدد/ })).not.toBeInTheDocument()
  })
})
