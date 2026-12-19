import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { TooltipProvider } from '@/components/ui/tooltip'
import DocumentPage from './DocumentPage'
import { documentsApi } from '../services/api'
import { SHEET_WARNING, makeDocument, makeRevision, signIn } from '../test/fixtures'
import { ROUTER_FUTURE } from '../test/render'

vi.mock('../services/api', () => ({
  documentsApi: {
    get: vi.fn(), updateRevision: vi.fn(), resetRevision: vi.fn(),
    reviewWarning: vi.fn(), reopenWarning: vi.fn(), retryRevision: vi.fn(), removeRevision: vi.fn(),
    runs: vi.fn(() => Promise.resolve({ data: [] })),
  },
  // The report-a-problem card asks for the reader's own reports on this sheet.
  reportsApi: {
    mine: vi.fn(() => Promise.resolve({ data: { counts: { all: 0, open: 0, closed: 0 }, items: [] } })),
    create: vi.fn(),
  },
  download: vi.fn(),
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }))
// The viewer fetches an authenticated image and the text blocks pull in a
// Markdown parser; neither is what these tests are about.
vi.mock('../components/DrawingViewer', () => ({ default: () => null }))
vi.mock('../components/OtherTextBlocks', () => ({ default: () => null }))

const api = vi.mocked(documentsApi)

function renderPage() {
  render(
    <TooltipProvider>
      <MemoryRouter initialEntries={['/documents/doc-1']} future={ROUTER_FUTURE}>
        <Routes>
          <Route path="/documents/:uuid" element={<DocumentPage />} />
        </Routes>
      </MemoryRouter>
    </TooltipProvider>,
  )
}

const saveButton = () => screen.getByRole('button', { name: /^Save/ })

beforeEach(() => {
  vi.clearAllMocks()
  signIn('admin')
  api.get.mockResolvedValue({ data: makeDocument() } as never)
})

describe('saving an edit', () => {
  it('says beforehand that it settles every open warning', async () => {
    renderPage()

    await userEvent.click(await screen.findByRole('button', { name: /^Correct$/ }))

    expect(screen.getByText(/Saving marks 2 open warnings corrected\s+and confirmed/)).toBeInTheDocument()
    expect(saveButton()).toHaveTextContent('Save changes')
  })

  it('names no warnings in the request: the server closes them all', async () => {
    api.updateRevision.mockResolvedValue({
      data: makeRevision({ warnings: [{ ...SHEET_WARNING, status: 'corrected' }], open_warning_count: 0 }),
    } as never)
    renderPage()

    await userEvent.click(await screen.findByRole('button', { name: /^Correct$/ }))
    await userEvent.type(screen.getByText('Scale', { selector: 'dt' }).parentElement!.querySelector('input')!, '0')
    await userEvent.click(saveButton())

    await waitFor(() => expect(api.updateRevision).toHaveBeenCalledTimes(1))
    expect(api.updateRevision.mock.calls[0][1]).not.toHaveProperty('resolve_warnings')
    expect(api.reviewWarning).not.toHaveBeenCalled()
  })

  it('says nothing about warnings when none are open', async () => {
    api.get.mockResolvedValue({
      data: makeDocument(makeRevision({ warnings: [], open_warning_count: 0 })),
    } as never)
    renderPage()

    await userEvent.click(await screen.findByRole('button', { name: /^Correct$/ }))

    expect(screen.queryByText(/Saving marks/)).not.toBeInTheDocument()
  })
})

describe('rejecting', () => {
  it('re-seeds the page from the content the rejection put back', async () => {
    api.get.mockResolvedValue({
      data: makeDocument(makeRevision({ warnings: [{ ...SHEET_WARNING, rejectable: true }] })),
    } as never)
    const base = makeRevision()
    api.reviewWarning.mockResolvedValue({
      data: makeRevision({
        warnings: [{ ...SHEET_WARNING, status: 'rejected' }], open_warning_count: 0,
        title_block: { ...base.title_block!, contractor: 'italimpianti genova' },
      }),
    } as never)
    renderPage()

    await userEvent.click(await screen.findByRole('button', { name: /^Reject$/ }))
    await userEvent.click(screen.getByRole('button', { name: /Take the change back/ }))

    // Contractors are stored lower-case and shown in capitals, as printed.
    expect(await screen.findByText('ITALIMPIANTI GENOVA')).toBeInTheDocument()
    expect(api.get).toHaveBeenCalledTimes(1)
  })
})

describe('confirming', () => {
  it('updates the warnings in place without reloading the sheet', async () => {
    api.reviewWarning.mockResolvedValue({
      data: makeRevision({
        warnings: [{ ...SHEET_WARNING, status: 'confirmed', resolved_by: 'کاربر ادمین' }],
        open_warning_count: 0,
      }),
    } as never)
    renderPage()

    const [confirm] = await screen.findAllByRole('button', { name: /^Confirm$/ })
    await userEvent.click(confirm)

    expect(await screen.findByText(/کاربر ادمین/)).toBeInTheDocument()
    expect(screen.getByText('All reviewed')).toBeInTheDocument()
    expect(api.get).toHaveBeenCalledTimes(1)
  })
})

describe('a review in flight', () => {
  it('holds off an edit, so its answer cannot throw a draft away', async () => {
    let finish: (value: unknown) => void = () => {}
    api.reviewWarning.mockReturnValue(new Promise(resolve => { finish = resolve }) as never)
    renderPage()

    const [confirm] = await screen.findAllByRole('button', { name: /^Confirm$/ })
    await userEvent.click(confirm)

    expect(screen.getByRole('button', { name: /^Correct$/ })).toBeDisabled()
    finish({ data: makeRevision({ warnings: [{ ...SHEET_WARNING, status: 'confirmed' }] }) })
    await waitFor(() => expect(screen.getByRole('button', { name: /^Correct$/ })).toBeEnabled())
  })
})

describe('a viewer', () => {
  it('reads the warnings but is offered no way to review them', async () => {
    signIn('viewer')
    renderPage()

    expect(await screen.findByRole('region', { name: 'Warnings' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Fix and confirm/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Confirm$/ })).not.toBeInTheDocument()
  })
})
