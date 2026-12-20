import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Route } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import DocumentPage from './DocumentPage'
import { documentsApi } from '../services/api'
import { makeDocument, makeRevision, signIn } from '../test/fixtures'
import { currentLocation, deferred, fail, ok, renderAt } from '../test/render'
import type { DocumentDetail, RevisionDetail } from '../types'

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
vi.mock('../components/DrawingViewer', () => ({
  default: ({ src }: { src: string | null }) => <div data-testid="viewer">{src}</div>,
}))
vi.mock('../components/OtherTextBlocks', () => ({
  default: ({ blocks }: { blocks: string[] }) => <div data-testid="texts">{blocks.join('|')}</div>,
}))

const api = vi.mocked(documentsApi)
const toast = async () => (await import('sonner')).toast

function revision(over: Partial<RevisionDetail> = {}) {
  return makeRevision({
    warnings: [], warning_log: [], open_warning_count: 0,
    text_structured: {
      bill_of_material: [{ 'Q.TA Q.TY': '4', DENOMINAZIONE: 'FLANGE', WEIGHT: '12' }],
      revision_list: [{ revision: 'A', date: '1402/01/01', description: 'first issue', by: 'MR' }],
      reference_dwg: [
        { drawing_number: '34-04-01-M-U4-502', drawing_number_raw: '-502', description: 'plan' },
        { drawing_number: '', drawing_number_raw: 'SEE VENDOR', description: '', drawing_number_status: 'invalid' },
      ],
      other_texts: ['NOTE ONE', 'NOTE TWO'],
    },
    rotated_degrees_cw: 90,
    image_url: '/api/v1/documents/revisions/rev-1/image',
    ...over,
  })
}

function documentWith(latest: RevisionDetail = revision(), over: Partial<DocumentDetail> = {}): DocumentDetail {
  return {
    ...makeDocument(latest),
    tree_path: [{ key: 'group', label: 'کد اصلی', code: '34' }],
    ...over,
  }
}

function renderPage(url = '/documents/doc-1') {
  return renderAt(<DocumentPage />, {
    url, path: '/documents/:uuid',
    routes: <Route path="/browse" element={<div>archive</div>} />,
  })
}

const loaded = () => screen.findByRole('heading', { name: 'Drawing information' })
const edit = () => userEvent.click(screen.getByRole('button', { name: /^Correct$/ }))
const save = () => userEvent.click(screen.getByRole('button', { name: /^Save/ }))
const metaInput = (label: string) =>
  screen.getByText(label, { selector: 'dt' }).parentElement!.querySelector('input') as HTMLInputElement

beforeEach(() => {
  vi.clearAllMocks()
  signIn('admin')
  api.get.mockReturnValue(ok(documentWith()) as never)
  api.updateRevision.mockImplementation(((_uuid: string, _payload: unknown) =>
    ok(revision({ is_edited: true }))) as never)
  api.resetRevision.mockReturnValue(ok(revision()) as never)
})

describe('reading a document', () => {
  it('shows a skeleton, then the document', async () => {
    const pending = deferred<unknown>()
    api.get.mockReturnValue(pending.promise as never)
    renderPage()
    expect(screen.queryByText('340401MU4501032')).not.toBeInTheDocument()

    pending.resolve({ data: documentWith() })

    expect(await screen.findAllByText('340401MU4501032')).not.toHaveLength(0)
  })

  it('a document that does not exist offers the way back to the archive', async () => {
    api.get.mockReturnValue(fail(404) as never)
    renderPage()

    expect(await screen.findByText('Document not found')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Back to the archive' }))
    expect(currentLocation()).toBe('/browse')
  })

  it('fills every section from the latest revision', async () => {
    renderPage()
    await loaded()

    expect(screen.getByTestId('viewer')).toHaveTextContent('/api/v1/documents/revisions/rev-1/image')
    expect(screen.getByText(/This sheet was scanned turned 90°/)).toBeInTheDocument()
    expect(screen.getByText('ITALIMPIANTI')).toBeInTheDocument()
    expect(screen.getByText('02.M.02')).toBeInTheDocument()
    expect(screen.getByText('Group', { exact: false }).closest('span')).toHaveTextContent('Group: 34')
    expect(screen.getByText('first issue')).toBeInTheDocument()
    expect(screen.getByText('FLANGE')).toBeInTheDocument()
    expect(screen.getByTestId('texts')).toHaveTextContent('NOTE ONE|NOTE TWO')
  })

  it('shows bill-of-material headers exactly as extracted, never translated', async () => {
    renderPage()
    const table = (await screen.findByText('FLANGE')).closest('table')!

    const headers = within(table).getAllByRole('columnheader').map(h => h.textContent)
    expect(headers).toEqual(['Q.TA Q.TY', 'DENOMINAZIONE', 'WEIGHT'])
  })

  it("orders the bill-of-material columns as the sheet prints them", async () => {
    api.get.mockReturnValue(ok(documentWith(revision({
      text_structured: {
        ...revision().text_structured!,
        bill_of_material_columns: ['DENOMINAZIONE', 'WEIGHT', 'Q.TA Q.TY'],
      },
    }))) as never)
    renderPage()
    const table = (await screen.findByText('FLANGE')).closest('table')!

    const headers = within(table).getAllByRole('columnheader').map(h => h.textContent)
    expect(headers).toEqual(['DENOMINAZIONE', 'WEIGHT', 'Q.TA Q.TY'])
  })

  it('shows the file name the scan was uploaded under', async () => {
    renderPage()
    await loaded()

    const cell = screen.getByText('File name', { selector: 'dt' }).parentElement!
    expect(cell).toHaveTextContent(revision().source_filename!)
  })

  it('puts the file name in the drawing number\'s column, where the contractor was', async () => {
    renderPage()
    await loaded()

    const terms = [...document.querySelectorAll('#sec-metadata dt')].map(dt => dt.textContent)
    const at = (label: string) => terms.indexOf(label)
    // Five to a row: the file name opens the second row, under the drawing
    // number; the contractor follows the issue.
    expect(at('Drawing number')).toBe(0)
    expect(at('File name')).toBe(5)
    expect(at('Contractor')).toBeGreaterThan(at('File name'))
    expect(document.querySelector('#sec-metadata dl')).toHaveClass('xl:grid-cols-5')
  })

  it('titles the page with the file name and shows the extracted drawing number under it', async () => {
    renderPage()
    await loaded()

    const header = document.querySelector('header')!
    const title = within(header).getByText(revision().source_filename!, { selector: 'span' })
    expect(title).toHaveClass('font-bold')
    // The drawing number the OCR read, dash-free, sits beneath the title.
    const under = within(header).getByText(/Drawing no\./).parentElement!
    expect(under).toHaveTextContent('Drawing no. 340401MU4501032')
    expect(title.compareDocumentPosition(under) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('shows drawing numbers without their dashes', async () => {
    renderPage()
    await loaded()

    const cell = screen.getByText('Drawing number', { selector: 'dt' }).parentElement!
    expect(cell).toHaveTextContent('340401MU4501032')
    expect(cell).not.toHaveTextContent('-')
    // The references too.
    expect(screen.getByText('340401MU4502')).toBeInTheDocument()
  })

  it('an untouched number without its dashes is not sent as a change', async () => {
    renderPage()
    await loaded()
    await edit()
    await userEvent.clear(metaInput('Contractor'))
    await userEvent.type(metaInput('Contractor'), 'KOBE STEEL')
    await save()

    await waitFor(() => expect(api.updateRevision).toHaveBeenCalled())
    const payload = api.updateRevision.mock.calls[0][1] as { title_block?: Record<string, unknown> }
    expect(payload.title_block).not.toHaveProperty('drawing_number')
  })

  it('reads left to right, in English', async () => {
    renderPage()
    await loaded()

    const root = screen.getByRole('heading', { name: 'Drawing information' }).closest('[dir]')
    expect(root).toHaveAttribute('dir', 'ltr')
  })

  it('flags a reference that did not match the numbering standard', async () => {
    renderPage()
    const note = await screen.findByText('This reference does not match the numbering standard')
    expect(note.closest('tr')).toHaveTextContent('SEE VENDOR')
  })

  it('empty sections say so', async () => {
    api.get.mockReturnValue(ok(documentWith(revision({
      text_structured: { bill_of_material: [], revision_list: [], reference_dwg: [], other_texts: [] },
      rotated_degrees_cw: 0,
    }))) as never)
    renderPage()

    expect(await screen.findByText('No revision list was found on this drawing')).toBeInTheDocument()
    expect(screen.getByText('This sheet has no bill of material.')).toBeInTheDocument()
    expect(screen.getByText('No reference list was found on this drawing')).toBeInTheDocument()
    expect(screen.getByText('No free text was found on this drawing')).toBeInTheDocument()
    expect(screen.queryByText(/was scanned turned/)).not.toBeInTheDocument()
  })

  it('badges a hand-corrected document', async () => {
    api.get.mockReturnValue(ok(documentWith(revision({ is_edited: true }))) as never)
    renderPage()

    expect(await screen.findByText('Corrected by a user')).toBeInTheDocument()
    expect(screen.queryByText('Non-standard')).not.toBeInTheDocument()
  })
})

describe('revisions', () => {
  const twoRevisions = () => {
    const latest = revision()
    const doc = documentWith(latest)
    doc.revisions = [
      doc.revisions[0],
      { uuid: 'rev-0', revision_code: '', is_latest: false, status: 'ready', is_edited: false,
        source_filename: 'old.png', created_at: '2026-01-01T00:00:00Z' },
    ]
    return doc
  }

  it('switching revision asks for it by code through the URL', async () => {
    api.get.mockReturnValue(ok(twoRevisions()) as never)
    renderPage()

    await userEvent.click(await screen.findByRole('radio', { name: 'Revision —' }))

    expect(currentLocation()).toBe('/documents/doc-1?revision=')
    await waitFor(() => expect(api.get).toHaveBeenLastCalledWith('doc-1', ''))
  })

  it('no switcher for a single revision', async () => {
    renderPage()
    await loaded()
    expect(screen.queryByText('Revision:')).not.toBeInTheDocument()
  })
})

describe('who may edit', () => {
  it('a viewer is offered neither editing nor a reset', async () => {
    signIn('viewer')
    api.get.mockReturnValue(ok(documentWith(revision({ is_edited: true }))) as never)
    renderPage()
    await loaded()

    expect(screen.queryByRole('button', { name: /^Correct$/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Restore the original output' })).not.toBeInTheDocument()
  })

  it('a sheet that was set aside cannot be edited — the API only corrects processed sheets', async () => {
    api.get.mockReturnValue(ok(documentWith(revision({ status: 'dirty' }))) as never)
    renderPage()

    expect(await screen.findByRole('button', { name: /^Correct$/ })).toBeDisabled()
  })
})

describe('editing', () => {
  it('turns every field into an input and marks the page as being edited', async () => {
    renderPage()
    await loaded()

    await edit()

    expect(screen.getByText('Editing')).toBeInTheDocument()
    // Without its dashes, like everywhere else; the server puts them back.
    expect(metaInput('Drawing number')).toHaveValue('340401MU4501032')
    expect(metaInput('Drawing number')).toHaveAttribute('dir', 'auto')
    expect(screen.getByPlaceholderText('Separate each block from the next with a blank line'))
      .toHaveValue('NOTE ONE\n\nNOTE TWO')
  })

  it('sends only what changed, splitting item numbers on commas of either script', async () => {
    renderPage()
    await loaded()
    await edit()

    await userEvent.clear(metaInput('Contractor'))
    await userEvent.type(metaInput('Contractor'), 'KOBE STEEL')
    const items = screen.getByText(/Item numbers/, { selector: 'dt' }).parentElement!.querySelector('input')!
    await userEvent.clear(items)
    await userEvent.type(items, '02.M.02، 02.M.07, AB12 ,')
    await save()

    await waitFor(() => expect(api.updateRevision).toHaveBeenCalled())
    const [uuid, payload] = api.updateRevision.mock.calls[0] as [string, Record<string, never>]
    expect(uuid).toBe('rev-1')
    // The untouched sections are not sent: the server would read them as edits.
    expect(payload).toEqual({
      title_block: { contractor: 'KOBE STEEL', item_number: ['02.M.02', '02.M.07', 'AB12'] },
    })
  })

  it('a save with nothing changed sends nothing', async () => {
    renderPage()
    await loaded()
    await edit()

    await save()

    expect(api.updateRevision).not.toHaveBeenCalled()
    expect(screen.queryByText('Editing')).not.toBeInTheDocument()
  })

  it('after saving, shows what the server stored rather than what was typed', async () => {
    api.updateRevision.mockReturnValue(ok(revision({
      is_edited: true,
      title_block: { ...revision().title_block!, contractor: 'STORED AS THIS' },
    })) as never)
    api.get.mockReturnValueOnce(ok(documentWith()) as never)
      .mockReturnValue(ok(documentWith(revision({
        is_edited: true, title_block: { ...revision().title_block!, contractor: 'STORED AS THIS' },
      }))) as never)
    renderPage()
    await loaded()
    await edit()
    await userEvent.type(metaInput('Contractor'), ' typed')

    await save()

    expect(await screen.findByText('STORED AS THIS')).toBeInTheDocument()
    expect(screen.queryByText('Editing')).not.toBeInTheDocument()
  })

  it('a failed save keeps the edit open with what was typed', async () => {
    api.updateRevision.mockReturnValue(fail(409, 'already has revision A') as never)
    renderPage()
    await loaded()
    await edit()
    await userEvent.type(metaInput('Contractor'), ' X')

    await save()

    await waitFor(async () => expect((await toast()).error).toHaveBeenCalled())
    expect(screen.getByText('Editing')).toBeInTheDocument()
    expect(metaInput('Contractor')).toHaveValue('ITALIMPIANTI X')
  })

  it("a failed save says the server's reason, not only that it failed", async () => {
    api.updateRevision.mockReturnValue(fail(409, "Document '34-04-01-M-U4-777' already has revision 'A'. Nothing was changed.") as never)
    renderPage()
    await loaded()
    await edit()
    await userEvent.type(metaInput('Scale'), '0')

    await save()

    await waitFor(async () => expect((await toast()).error).toHaveBeenCalledWith(
      expect.stringContaining('already has revision')))
  })

  it('cancelling throws the draft away', async () => {
    renderPage()
    await loaded()
    await edit()
    await userEvent.clear(metaInput('Contractor'))
    await userEvent.type(metaInput('Contractor'), 'NOPE')

    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))

    expect(screen.getByText('ITALIMPIANTI')).toBeInTheDocument()
    expect(api.updateRevision).not.toHaveBeenCalled()
  })

  it('correcting the number to one that lives elsewhere follows the sheet to its new document', async () => {
    api.updateRevision.mockReturnValue(ok(revision({
      document_uuid: 'doc-moved', document_number: '34-04-01-M-U4-777', is_edited: true,
    })) as never)
    api.get.mockImplementation(((uuid: string) => uuid === 'doc-1'
      ? ok(documentWith())
      : ok(documentWith(revision(), { uuid: 'doc-moved', full_number: '34-04-01-M-U4-777' }))) as never)
    renderPage()
    await loaded()
    await edit()
    await userEvent.clear(metaInput('Drawing number'))
    await userEvent.type(metaInput('Drawing number'), '34-04-01-M-U4-777')

    await save()

    await waitFor(() => expect(currentLocation()).toBe('/documents/doc-moved'))
    expect(screen.queryByText('Document not found')).not.toBeInTheDocument()
  })

  it('correcting the revision code of a revision opened by code keeps it open', async () => {
    api.updateRevision.mockReturnValue(ok(revision({ revision_code: 'B', is_edited: true })) as never)
    renderPage('/documents/doc-1?revision=A')
    await loaded()
    await edit()
    await userEvent.clear(metaInput('Revision'))
    await userEvent.type(metaInput('Revision'), 'B')

    await save()

    await waitFor(() => expect(currentLocation()).toBe('/documents/doc-1?revision=B'))
  })
})

describe('resetting to the pipeline output', () => {
  it('asks first, then restores and reloads', async () => {
    api.get.mockReturnValue(ok(documentWith(revision({ is_edited: true }))) as never)
    renderPage()

    await userEvent.click(await screen.findByRole('button', { name: 'Restore the original output' }))
    expect(api.resetRevision).not.toHaveBeenCalled()
    await userEvent.click(await screen.findByRole('button', { name: 'Restore' }))

    expect(api.resetRevision).toHaveBeenCalledWith('rev-1')
    await waitFor(() => expect(api.get).toHaveBeenCalledTimes(2))
  })

  it('not offered on a sheet nobody corrected', async () => {
    renderPage()
    await loaded()
    expect(screen.queryByRole('button', { name: 'Restore the original output' })).not.toBeInTheDocument()
  })

  it('a failed reset is reported and the dialog closes', async () => {
    api.get.mockReturnValue(ok(documentWith(revision({ is_edited: true }))) as never)
    api.resetRevision.mockReturnValue(fail(500) as never)
    renderPage()

    await userEvent.click(await screen.findByRole('button', { name: 'Restore the original output' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Restore' }))

    await waitFor(async () => expect((await toast()).error).toHaveBeenCalledWith('The original output could not be restored'))
  })
})

describe('the section menu', () => {
  it('lists the sections with the document totals', async () => {
    renderPage()
    await loaded()

    const nav = screen.getByRole('navigation', { name: 'Sections' })
    const items = within(nav).getAllByRole('button')
    // Each entry is its label, then - for a section that holds rows - how many.
    // An admin also gets the processing runs, once they have loaded.
    expect(items.map(b => b.querySelector('span')?.textContent).slice(0, 6)).toEqual([
      'Drawing', 'Drawing information', 'Revision list', 'Bill of material', 'Reference drawings',
      'Other texts',
    ])
    expect(items[2]).toHaveTextContent('Revision list1')
    expect(items[3]).toHaveTextContent('Bill of material1')

    const summary = screen.getByRole('region', { name: 'Summary' })
    expect(within(summary).getByText('Material rows').nextSibling).toHaveTextContent('1')
  })

  it('the back button goes back', async () => {
    renderAt(<DocumentPage />, {
      url: '/documents/doc-1', path: '/documents/:uuid',
    })
    await loaded()
    await userEvent.click(screen.getByRole('button', { name: 'Back' }))
  })
})
