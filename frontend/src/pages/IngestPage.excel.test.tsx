import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import IngestPage from './IngestPage'
import { ingestApi } from '../services/api'
import { ok, renderAt } from '../test/render'
import type { ExcelPreview, ExcelSheet } from '../types'

/* The Excel import: a list of paths, optionally with a priority column (1-3),
   of which only the chosen priorities are read. */

vi.mock('../services/api', () => ({
  ingestApi: {
    // The page's recent-files panel asks for the latest files on mount, and
    // its banner whether the models are up.
    recent: vi.fn(() => Promise.resolve({ data: { items: [] } })),
    modelStatus: vi.fn(() => Promise.resolve({ data: { ready: true, ocr: { up: true }, llm: { up: true }, message: null } })),
    browse: vi.fn(),
    excelInspect: vi.fn(), excelPreview: vi.fn(), excelStart: vi.fn(),
  },
}))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }))

const api = vi.mocked(ingestApi)

const sheet = (over: Partial<ExcelSheet> = {}): ExcelSheet => ({
  name: 'Unit-34', rows: 6, path_column: 'C', priority_column: 'D',
  columns: [
    { letter: 'A', header: 'DrawingNo' }, { letter: 'B', header: 'Title' },
    { letter: 'C', header: 'FilePath' }, { letter: 'D', header: 'Priority' },
  ],
  ...over,
})

const preview = (over: Partial<ExcelPreview> = {}): ExcelPreview => ({
  columns: sheet().columns,
  rows: [
    { row: 2, cells: ['501', 'PIPING', 'a.tif', '1'], path: 'a.tif', found: true, priority: 1, skipped: false, unsupported: false },
    { row: 3, cells: ['502', 'DETAILS', 'b.tif', '2'], path: 'b.tif', found: false, priority: 2, skipped: true, unsupported: false },
  ],
  found: 1, missing: 0, skipped: 1, unsupported: 0, missing_paths: [],
  priority_counts: { '1': 2, '2': 1, '3': 1, none: 1 },
  ...over,
})

const workbook = () => new File(['x'], 'sheets.xlsx', {
  type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
})

async function openWorkbook() {
  renderAt(<IngestPage />, { url: '/ingest', path: '/ingest' })
  await userEvent.click(screen.getByRole('radio', { name: /از فایل Excel/ }))
  await userEvent.upload(document.querySelector('input[type=file]') as HTMLInputElement, workbook())
  await screen.findByText('ردیف‌هایی که خوانده شوند')
}

const lastPreviewPriority = () => api.excelPreview.mock.lastCall![4]

beforeEach(() => {
  vi.clearAllMocks()
  api.browse.mockReturnValue(ok({ root: '/archive', relative_path: '', folders: [], file_count: 0 }) as never)
  api.excelInspect.mockReturnValue(ok({ filename: 'sheets.xlsx', size: 1, sheets: [sheet()] }) as never)
  api.excelPreview.mockReturnValue(ok(preview()) as never)
  api.excelStart.mockReturnValue(ok({ uuid: 'b1' }) as never)
})

describe('Excel import by priority', () => {
  it('takes the priority column from its heading and reads priority 1 only', async () => {
    await openWorkbook()

    expect(screen.getByRole('radio', { name: 'انتخاب بر اساس اولویت' })).toBeChecked()
    expect(screen.getByRole('combobox', { name: 'ستون اولویت' })).toHaveValue('D')
    expect(screen.getByRole('checkbox', { name: 'اولویت ۱' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'اولویت ۲' })).not.toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'اولویت ۳' })).not.toBeChecked()
    await waitFor(() => expect(lastPreviewPriority()).toEqual({ column: 'D', levels: [1] }))
  })

  it('shows how many rows carry each priority, and what was left out', async () => {
    await openWorkbook()

    expect(await screen.findByText('(۲)')).toBeInTheDocument()   // priority 1
    expect(screen.getByText(/ردیف با اولویت دیگر کنار گذاشته شد/).closest('span'))
      .toHaveTextContent('۱ مسیر پیدا شد · ۰ پیدا نشد · ۱ ردیف با اولویت دیگر کنار گذاشته شد')
    expect(screen.getByText(/۱ ردیف اولویت نامعتبر یا خالی دارد/)).toBeInTheDocument()
    expect(screen.getByText('skipped')).toBeInTheDocument()
  })

  it('choosing more priorities asks again with all of them', async () => {
    await openWorkbook()
    await userEvent.click(screen.getByRole('checkbox', { name: 'اولویت ۲' }))

    await waitFor(() => expect(lastPreviewPriority()).toEqual({ column: 'D', levels: [1, 2] }))
  })

  it('a list with bare file names reads them inside the folder column the server found', async () => {
    api.excelInspect.mockReturnValue(ok({ filename: 'Priority1-PU05.xlsx', size: 10, sheets: [sheet({
      path_column: 'B', folder_column: 'Q', priority_column: null,
      columns: [{ letter: 'B', header: 'filename' }, { letter: 'Q', header: 'folder_name' },
                { letter: 'T', header: 'device_id' }],
    })] }) as never)
    await openWorkbook()

    expect(screen.getByRole('combobox', { name: 'ستون پوشه' })).toHaveValue('Q')
    await waitFor(() => expect(api.excelPreview.mock.lastCall![5]).toBe('Q'))
    await userEvent.click(await screen.findByRole('button', { name: /شروع پردازش ۱ فایل/ }))
    expect(api.excelStart.mock.lastCall![6]).toBe('Q')
  })

  it('the folder column can be turned off, and then is not sent', async () => {
    api.excelInspect.mockReturnValue(ok({ filename: 'l.xlsx', size: 10, sheets: [sheet({ folder_column: 'B' })] }) as never)
    await openWorkbook()

    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'ستون پوشه' }), '')
    await waitFor(() => expect(api.excelPreview.mock.lastCall![5]).toBeUndefined())
  })

  it('starts the import with the column and the priorities chosen', async () => {
    await openWorkbook()
    await userEvent.click(await screen.findByRole('button', { name: /شروع پردازش ۱ فایل/ }))

    expect(api.excelStart).toHaveBeenCalledWith(
      expect.any(File), 'Unit-34', 'C', true, undefined, { column: 'D', levels: [1] }, undefined)
  })

  it('"all rows" reads every row, and the priority choices go away', async () => {
    await openWorkbook()
    await userEvent.click(screen.getByRole('radio', { name: 'همه‌ی ردیف‌ها' }))

    await waitFor(() => expect(lastPreviewPriority()).toEqual({ column: '', levels: [1] }))
    expect(screen.queryByRole('checkbox', { name: /اولویت/ })).not.toBeInTheDocument()
  })

  it('a workbook with no priority column starts with no filter', async () => {
    api.excelInspect.mockReturnValue(ok({
      filename: 'sheets.xlsx', size: 1, sheets: [sheet({ priority_column: null })],
    }) as never)
    api.excelPreview.mockReturnValue(ok(preview({ skipped: 0, priority_counts: null })) as never)
    await openWorkbook()

    expect(screen.getByRole('radio', { name: 'همه‌ی ردیف‌ها' })).toBeChecked()
    expect(screen.queryByRole('checkbox', { name: /اولویت/ })).not.toBeInTheDocument()
    expect(screen.queryByText(/کنار گذاشته شد/)).not.toBeInTheDocument()
  })

  it('selective mode can be switched on by hand, on the first other column', async () => {
    api.excelInspect.mockReturnValue(ok({
      filename: 'sheets.xlsx', size: 1, sheets: [sheet({ priority_column: null })],
    }) as never)
    await openWorkbook()
    await userEvent.click(screen.getByRole('radio', { name: 'انتخاب بر اساس اولویت' }))

    expect(screen.getByRole('combobox', { name: 'ستون اولویت' })).toHaveValue('A')
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'ستون اولویت' }), 'D')
    await waitFor(() => expect(lastPreviewPriority()).toEqual({ column: 'D', levels: [1] }))
  })

  it('a priority column with no priority chosen cannot be started', async () => {
    await openWorkbook()
    await userEvent.click(screen.getByRole('checkbox', { name: 'اولویت ۱' }))

    expect(screen.getByText(/یک اولویت را انتخاب کنید/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /شروع پردازش/ })).toBeDisabled()
  })

  it('marks the priority column in the preview', async () => {
    await openWorkbook()
    const header = await screen.findByRole('columnheader', { name: /D — Priority ✓/ })
    expect(within(header.closest('table')!).getByRole('columnheader', { name: /C — FilePath ✓/ })).toBeInTheDocument()
  })
})
