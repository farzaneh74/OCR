import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import BrowsePage from './BrowsePage'
import { documentsApi } from '../services/api'
import { signIn } from '../test/fixtures'
import { currentLocation, deferred, fail, ok, renderAt } from '../test/render'
import type { DocumentListItem } from '../types'

vi.mock('../services/api', () => ({
  documentsApi: {
    list: vi.fn(),
    // The counts behind the attention filters and the column filters.
    facets: vi.fn(() => Promise.resolve({ data: {
      total: 3, warned: 1, edited: 0, multi_revision: 0, untitled: 0,
      needs_review: 1, has_warning: 1, set_aside: 0, processing_error: 0,
      sizes: [{ value: 'A1', count: 3 }], contractors: [{ value: 'italimpianti', count: 3 }],
      revisions: [{ value: 'A', count: 3 }],
      sheets: [{ value: '032', count: 2 }, { value: 'B01', count: 1 }],
      uploaders: [{ value: 'ali', label: 'علی رضایی', count: 2 }, { value: 'sara', label: 'sara', count: 1 }],
      formats: [{ value: 'tif', count: 2 }, { value: 'tiff', count: 0 }, { value: 'png', count: 0 },
                { value: 'pdf', count: 1 }, { value: 'dwg', count: 0 }],
    } })),
  },
}))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }))
// The tree has its own tests. Here it only has to report a selection and show
// which one it was given.
vi.mock('../components/TreeSidebar', () => ({
  LEVEL_NAMES: { group: 'گروه', unit: 'واحد', section: 'بخش', dept: 'دپارتمان', subdept: 'زیردپارتمان' },
  default: ({ selection, onSelect }: {
    selection: { path: string[] }
    onSelect: (s: { path: string[] }) => void
  }) => (
    <div data-testid="tree" data-selection={selection.path.join('/')}>
      <button onClick={() => onSelect({ path: ['34', '04'] })}>tree-pick</button>
    </div>
  ),
}))

const list = vi.mocked(documentsApi.list)

const doc = (n: number, over: Partial<DocumentListItem> = {}): DocumentListItem => ({
  uuid: `d${n}`, full_number: `34-04-01-M-U4-${500 + n}`, sheet_number: '',
  description: `drawing ${n}`, size: 'A1', scale: '1:50', latest_revision_code: 'A',
  revision_count: 1, reference_count: 0, updated_at: '2026-09-01T00:00:00Z', warning_count: 0, ...over,
})

function page(items: DocumentListItem[], total = items.length) {
  return ok({ total, page: 1, page_size: 50, items })
}

function renderBrowse(url = '/browse') {
  return renderAt(<BrowsePage />, { url, path: '/browse' })
}

const lastQuery = () => list.mock.calls[list.mock.calls.length - 1][0]
const rows = () => screen.getAllByRole('row').filter(r => r.hasAttribute('data-row'))

beforeEach(() => {
  vi.clearAllMocks()
  signIn('admin')
  list.mockReturnValue(page([doc(1), doc(2), doc(3)]) as never)
})

describe('the URL is the state', () => {
  it('defaults to the whole archive, most recently changed first', async () => {
    renderBrowse()
    await screen.findByText('340401MU4501')

    expect(lastQuery()).toEqual({
      path: [], q: undefined, page: 1, page_size: 50,
      sort: 'updated_at', order: 'desc', attention: undefined,
      size: undefined, contractor: undefined, revision: undefined, uploader: undefined,
    })
  })

  it('reads every filter from the URL, so a link reopens the same list', async () => {
    renderBrowse('/browse?path=34&path=04&q=pump&page=3&sort=updated_at&order=desc&attention=needs_review')
    await waitFor(() => expect(list).toHaveBeenCalled())

    expect(lastQuery()).toEqual({
      path: ['34', '04'], q: 'pump', page: 3, page_size: 50,
      sort: 'updated_at', order: 'desc', attention: 'needs_review',
      size: undefined, contractor: undefined, revision: undefined, uploader: undefined,
    })
    expect(screen.getByRole('textbox')).toHaveValue('pump')
    expect(screen.getByTestId('tree')).toHaveAttribute('data-selection', '34/04')
  })

  it('picking a folder in the tree filters the list and starts from page one', async () => {
    renderBrowse('/browse?page=4&q=pump')
    await waitFor(() => expect(list).toHaveBeenCalled())

    await userEvent.click(screen.getByText('tree-pick'))

    expect(currentLocation()).toBe('/browse?path=34&path=04&q=pump&page=1&sort=updated_at&order=desc')
  })

  it('searching happens on Enter and resets the page', async () => {
    renderBrowse('/browse?page=4')
    await waitFor(() => expect(list).toHaveBeenCalled())

    await userEvent.type(screen.getByRole('textbox'), 'pump{Enter}')

    expect(currentLocation()).toContain('q=pump')
    expect(currentLocation()).toContain('page=1')
    await waitFor(() => expect(lastQuery()).toMatchObject({ q: 'pump', page: 1 }))
  })

  it('a search of only spaces is no search', async () => {
    renderBrowse()
    await waitFor(() => expect(list).toHaveBeenCalled())

    await userEvent.type(screen.getByRole('textbox'), '   {Enter}')

    expect(currentLocation()).not.toContain('q=')
  })

  it('surrounding spaces are not part of the search', async () => {
    renderBrowse()
    await waitFor(() => expect(list).toHaveBeenCalled())

    await userEvent.type(screen.getByRole('textbox'), '  501 {Enter}')

    expect(currentLocation()).toContain('q=501&')
  })

  it('the clear button empties the search', async () => {
    renderBrowse('/browse?q=pump')
    await screen.findByText('340401MU4501')

    await userEvent.click(screen.getByRole('button', { name: 'پاک کردن' }))

    expect(currentLocation()).not.toContain('q=')
    expect(screen.getByRole('textbox')).toHaveValue('')
  })

  it('an attention filter toggles on and off', async () => {
    renderBrowse()
    await screen.findByText('340401MU4501')
    const button = screen.getByRole('button', { name: /نیازمند بررسی/ })
    expect(button).toHaveAttribute('aria-pressed', 'false')

    await userEvent.click(button)
    expect(currentLocation()).toContain('attention=needs_review')
    await waitFor(() => expect(lastQuery()).toMatchObject({ attention: 'needs_review' }))

    await userEvent.click(screen.getByRole('button', { name: /نیازمند بررسی/ }))
    expect(currentLocation()).not.toContain('attention')
  })

  it('only one attention filter is active at a time', async () => {
    renderBrowse('/browse?attention=needs_review')
    await screen.findByText('340401MU4501')

    await userEvent.click(screen.getByRole('button', { name: /هشداردارها/ }))
    expect(currentLocation()).toContain('attention=has_warning')
    expect(currentLocation()).not.toContain('needs_review')
  })

  it('a column filter reads from the URL and is sent on its own', async () => {
    renderBrowse('/browse?size=A1&revision=A')
    await screen.findByText('340401MU4501')

    // Each column keeps its own filter, spreadsheet-style; both reach the server.
    expect(lastQuery()).toMatchObject({ size: ['A1'], revision: ['A'] })
    // The header carries a per-column filter control for the value columns.
    expect(screen.getByRole('button', { name: 'Filter by Size' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Filter by Contractor' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Filter by Rev.' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Filter by Uploaded by' })).toBeInTheDocument()
    // …and offers to clear every column filter at once.
    await userEvent.click(screen.getByRole('button', { name: /پاک‌کردن فیلتر ستون‌ها/ }))
    expect(currentLocation()).not.toContain('size=')
    expect(currentLocation()).not.toContain('revision=')
  })

  it('the Uploaded by column filters by who uploaded, like the other columns', async () => {
    renderBrowse('/browse?page=3')
    await screen.findByText('340401MU4501')

    // The popover lists each uploader by the name the column shows, with a count…
    await userEvent.click(screen.getByRole('button', { name: 'Filter by Uploaded by' }))
    const option = await screen.findByText('علی رضایی')
    expect(option.closest('label')).toHaveTextContent('۲')

    // …and picking one puts their username in the URL and starts from page one.
    await userEvent.click(option)
    expect(currentLocation()).toContain('uploader=ali')
    expect(currentLocation()).toContain('page=1')
    await waitFor(() => expect(lastQuery()).toMatchObject({ uploader: ['ali'] }))
  })

  it('an uploader filter in the URL is sent and cleared with the other column filters', async () => {
    renderBrowse('/browse?uploader=ali&uploader=sara')
    await screen.findByText('340401MU4501')

    expect(lastQuery()).toMatchObject({ uploader: ['ali', 'sara'] })
    await userEvent.click(screen.getByRole('button', { name: /پاک‌کردن فیلتر ستون‌ها/ }))
    expect(currentLocation()).not.toContain('uploader=')
  })

  it('the Sheet column filters like the others: values with counts, then the URL and the query', async () => {
    renderBrowse('/browse?page=3')
    await screen.findByText('340401MU4501')

    await userEvent.click(screen.getByRole('button', { name: 'Filter by Sheet' }))
    const option = await screen.findByText('B01')
    expect(option.closest('label')).toHaveTextContent('۱')

    await userEvent.click(option)
    expect(currentLocation()).toContain('sheet=B01')
    expect(currentLocation()).toContain('page=1')
    await waitFor(() => expect(lastQuery()).toMatchObject({ sheet: ['B01'] }))
  })

  it('the Format column offers tif, tiff, png, pdf and dwg, each with its count', async () => {
    renderBrowse('/browse?page=3')
    await screen.findByText('340401MU4501')

    await userEvent.click(screen.getByRole('button', { name: 'Filter by Format' }))
    const options = within(await screen.findByRole('dialog')).getAllByRole('checkbox')
    const labels = options.map(o => o.closest('label')!.textContent!.replace(/[۰-۹]/g, '').trim())
    expect(labels).toEqual(['tif', 'tiff', 'png', 'pdf', 'dwg'])
    expect(screen.getByText('tif').closest('label')).toHaveTextContent('۲')

    await userEvent.click(screen.getByText('pdf'))
    expect(currentLocation()).toContain('format=pdf')
    expect(currentLocation()).toContain('page=1')
    await waitFor(() => expect(lastQuery()).toMatchObject({ format: ['pdf'] }))
  })

  it('a sheet filter in the URL is sent, and cleared with the other column filters', async () => {
    renderBrowse('/browse?sheet=032&sheet=B01')
    await screen.findByText('340401MU4501')

    expect(lastQuery()).toMatchObject({ sheet: ['032', 'B01'] })
    expect(screen.getByRole('button', { name: 'Filter by Sheet' })).toHaveTextContent('۲')
    await userEvent.click(screen.getByRole('button', { name: /پاک‌کردن فیلتر ستون‌ها/ }))
    expect(currentLocation()).not.toContain('sheet=')
  })

  it('the same column flips and keeps the page; a new column starts from page one', async () => {
    list.mockReturnValue(page([doc(1)], 500) as never)
    renderBrowse('/browse?page=3')
    await screen.findByText('340401MU4501')

    // The default is the last change, newest first.
    await userEvent.click(screen.getByRole('button', { name: 'Sort by Changed' }))
    expect(currentLocation()).toContain('sort=updated_at&order=asc')
    expect(currentLocation()).toContain('page=3')

    // A drawing number reads in order: ascending.
    await userEvent.click(screen.getByRole('button', { name: 'Sort by File · Drawing no.' }))
    expect(currentLocation()).toContain('sort=full_number&order=asc')
    expect(currentLocation()).toContain('page=1')
  })

  it('the breadcrumb climbs back up the path', async () => {
    renderBrowse('/browse?path=34&path=04&path=01')
    await screen.findByText('340401MU4501')

    await userEvent.click(screen.getByRole('button', { name: /واحد/ }))
    expect(currentLocation()).toContain('path=34&path=04&')
    expect(currentLocation()).not.toContain('path=01')

    await userEvent.click(screen.getByRole('button', { name: 'همه‌ی اسناد' }))
    expect(currentLocation()).not.toContain('path=')
  })
})

describe('the rows', () => {
  it('shows the number, sheet, description, revision, size and contractor', async () => {
    list.mockReturnValue(page([doc(1, {
      sheet_number: '003', revision_count: 3, latest_revision_code: 'C', contractor: 'italimpianti',
      is_edited: true,
    })]) as never)
    renderBrowse()

    const row = (await screen.findByText('340401MU4501')).closest('tr')!
    // The sheet number has a column of its own.
    expect(within(row).getByText('003')).toBeInTheDocument()
    expect(row).toHaveTextContent('drawing 1')
    expect(within(row).getByText('C')).toBeInTheDocument()
    expect(within(row).getByTitle('3 revisions')).toBeInTheDocument()
    expect(row).toHaveTextContent('A1')
    // The scale column was dropped: the size stands on its own now.
    expect(row).not.toHaveTextContent('1:50')
    expect(row).toHaveTextContent('ITALIMPIANTI')
    expect(within(row).getByText('edited')).toBeInTheDocument()
  })

  it('titles a row by its file name, with the drawing number the OCR read beneath, without dashes', async () => {
    list.mockReturnValue(page([doc(1, {
      source_filename: '34-06-40-V-10-667.tif', drawing_number_core: '34-06-40-V-10-667',
      full_number: '34-06-40-V-10-667-001', sheet_number: '001',
    })]) as never)
    renderBrowse()

    const row = (await screen.findByText('34-06-40-V-10-667.tif')).closest('tr')!
    expect(within(row).getByText('340640V10667')).toBeInTheDocument()
    expect(within(row).getByText('001')).toBeInTheDocument()
    expect(row).not.toHaveTextContent('34-06-40-V-10-667-001')
  })

  it('coming back to the list brings the row that was opened into view', async () => {
    const scrolled = vi.spyOn(Element.prototype, 'scrollIntoView')
    list.mockReturnValue(page([doc(1), doc(2)]) as never)
    const { unmount } = renderBrowse('/browse?page=1')
    await userEvent.click(await screen.findByText('340401MU4502'))
    expect(currentLocation()).toBe('/documents/d2')
    unmount()

    renderBrowse('/browse?page=1')
    const row = (await screen.findByText('340401MU4502')).closest('tr')!
    await waitFor(() => expect(row).toHaveAttribute('data-returned'))
    expect(scrolled).toHaveBeenCalled()
    scrolled.mockRestore()
  })

  it('shows the format of each file as its extension', async () => {
    list.mockReturnValue(page([
      doc(1, { source_filename: '340401MU4501.TIF', source_format: 'image' }),
      doc(2, { source_filename: '340401MU4502.pdf', source_format: 'pdf' }),
      doc(3, { source_filename: '340401MU4503.png', source_format: 'image' }),
    ]) as never)
    renderBrowse()
    await screen.findByText('340401MU4501.TIF')

    expect(rows()[0]).toHaveTextContent('TIF')
    expect(rows()[1]).toHaveTextContent('PDF')
    expect(rows()[2]).toHaveTextContent('PNG')
  })

  it('a row has no delete button of its own: files are deleted by selecting them', async () => {
    renderBrowse()
    await screen.findByText('340401MU4501')

    expect(screen.queryByRole('button', { name: 'حذف سند' })).not.toBeInTheDocument()
    await userEvent.click(within(rows()[0]).getByRole('checkbox'))
    expect(screen.getByRole('button', { name: /حذف ۱ مورد/ })).toBeInTheDocument()
  })

  it('the table scrolls inside its own box, under a header that stays put', async () => {
    renderBrowse()
    await screen.findByText('340401MU4501')

    // The horizontal scrollbar belongs to a box no taller than the window, so it
    // is on screen without scrolling to the last row first.
    const box = screen.getByRole('table').closest('[data-slot=table-container]')!
    // The shared rule in index.css: every paged list on every page uses it.
    expect(box.parentElement).toHaveClass('list-scroll-host')
  })

  it('a sheet with no description says so', async () => {
    list.mockReturnValue(page([doc(1, { description: null, size: null, scale: null })]) as never)
    renderBrowse()

    const row = (await screen.findByText('340401MU4501')).closest('tr')!
    expect(row).not.toHaveTextContent('غیر استاندارد')
    expect(row).toHaveTextContent('No title')
  })

  it('an open-warning badge appears only on rows that have them', async () => {
    list.mockReturnValue(page([doc(1, { warning_count: 3 }), doc(2)]) as never)
    renderBrowse()
    await screen.findByText('340401MU4501')

    expect(within(rows()[0]).getByText('3')).toBeInTheDocument()
    expect(within(rows()[1]).queryByText('0')).not.toBeInTheDocument()
  })

  it('clicking a row opens the document', async () => {
    renderBrowse()
    await userEvent.click(await screen.findByText('drawing 2'))
    expect(currentLocation()).toBe('/documents/d2')
  })

  it('counts the results and names the search', async () => {
    list.mockReturnValue(page([doc(1)], 1234) as never)
    renderBrowse('/browse?q=pump')
    const count = await screen.findByText(/۱٬۲۳۴ نقشه/)
    expect(count).toHaveTextContent('مطابق «pump»')
  })

  it('pages through a long list', async () => {
    list.mockReturnValue(page([doc(1)], 120) as never)
    renderBrowse()
    await screen.findByText('340401MU4501')

    await userEvent.click(screen.getByRole('button', { name: '۲' }))

    expect(currentLocation()).toContain('page=2')
  })
})

describe('the keyboard', () => {
  it('arrow keys move a cursor and Enter opens the row under it', async () => {
    renderBrowse()
    await screen.findByText('340401MU4501')

    fireEvent.keyDown(window, { key: 'ArrowDown' })
    fireEvent.keyDown(window, { key: 'ArrowDown' })
    fireEvent.keyDown(window, { key: 'ArrowUp' })
    fireEvent.keyDown(window, { key: 'ArrowDown' })
    fireEvent.keyDown(window, { key: 'Enter' })

    expect(currentLocation()).toBe('/documents/d2')
  })

  it('the cursor stops at both ends of the list', async () => {
    renderBrowse()
    await screen.findByText('340401MU4501')

    for (let i = 0; i < 10; i++) fireEvent.keyDown(window, { key: 'ArrowDown' })
    fireEvent.keyDown(window, { key: 'Enter' })

    expect(currentLocation()).toBe('/documents/d3')
  })

  it('arrow keys in the search box move the caret, not the cursor', async () => {
    renderBrowse()
    await screen.findByText('340401MU4501')

    fireEvent.keyDown(screen.getByRole('textbox'), { key: 'ArrowDown' })

    expect(rows().some(r => r.className.includes('border-s-primary'))).toBe(false)
  })

  it('Enter on a focused button presses that button — it does not also open a row', async () => {
    renderBrowse()
    await screen.findByText('340401MU4501')
    // The pointer rests on a row, which moves the cursor there…
    await userEvent.hover(rows()[0])

    // …and the operator then uses the keyboard on an attention filter.
    const filter = screen.getByRole('button', { name: /نیازمند بررسی/ })
    filter.focus()
    await userEvent.keyboard('{Enter}')

    expect(currentLocation()).not.toContain('/documents/')
    expect(currentLocation()).toContain('attention=needs_review')
  })

  it('Enter with nothing under the cursor does nothing', async () => {
    renderBrowse()
    await screen.findByText('340401MU4501')

    fireEvent.keyDown(window, { key: 'Enter' })

    expect(currentLocation()).toBe('/browse')
  })
})

describe('loading, empty and failure', () => {
  it('shows skeleton rows while loading', () => {
    list.mockReturnValue(deferred<never>().promise as never)
    renderBrowse()
    expect(screen.getByText('در حال بارگذاری…')).toBeInTheDocument()
  })

  it('an empty branch offers an admin the import page', async () => {
    list.mockReturnValue(page([]) as never)
    renderBrowse()

    expect(await screen.findByText('در این شاخه سندی با این فیلترها نیست')).toBeInTheDocument()
    // The header no longer carries an import button; only the empty state does.
    const button = screen.getByRole('button', { name: 'ورود اسناد' })
    await userEvent.click(button)
    expect(currentLocation()).toBe('/ingest')
  })

  it('a viewer is not offered the import page', async () => {
    signIn('viewer')
    list.mockReturnValue(page([]) as never)
    renderBrowse()

    await screen.findByText('در این شاخه سندی با این فیلترها نیست')
    expect(screen.queryByRole('button', { name: 'ورود اسناد' })).not.toBeInTheDocument()
  })

  it('a search with no results offers to clear it', async () => {
    list.mockReturnValue(page([]) as never)
    renderBrowse('/browse?q=nothing')

    expect(await screen.findByText('سندی با این عبارت یافت نشد')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'پاک کردن جستجو' }))
    expect(currentLocation()).not.toContain('q=')
  })

  it('a page past the end of a shrunken list goes back to a page that has rows', async () => {
    list.mockImplementation(((params: { page?: number }) => params.page === 9
      ? page([], 60) : page([doc(1)], 60)) as never)
    renderBrowse('/browse?page=9')

    await waitFor(() => expect(currentLocation()).toContain('page=2'))
    expect(await screen.findByText('340401MU4501')).toBeInTheDocument()
  })

  it('a failed load says so', async () => {
    const { toast } = await import('sonner')
    list.mockReturnValue(fail(500) as never)
    renderBrowse()

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('دریافت فهرست اسناد ناموفق بود'))
  })

  it('an older answer never replaces the list for a newer query', async () => {
    const slow = deferred<unknown>()
    list.mockImplementation(((params: { q?: string }) => params.q === 'old'
      ? slow.promise : page([doc(9, { description: 'the new list' })])) as never)
    renderBrowse('/browse?q=old')
    await waitFor(() => expect(list).toHaveBeenCalled())

    const input = screen.getByRole('textbox')
    await userEvent.clear(input)
    await userEvent.type(input, 'new{Enter}')
    await screen.findByText('the new list')

    slow.resolve({ data: { total: 1, page: 1, page_size: 50, items: [doc(1, { description: 'stale' })] } })
    await new Promise(r => setTimeout(r, 0))

    expect(screen.getByText('the new list')).toBeInTheDocument()
    expect(screen.queryByText('stale')).not.toBeInTheDocument()
  })
})
