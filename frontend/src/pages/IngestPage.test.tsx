import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import IngestPage from './IngestPage'
import { ingestApi } from '../services/api'
import { deferred, fail, ok, renderAt } from '../test/render'
import type { RecentFile } from '../types'

vi.mock('../services/api', () => ({
  ingestApi: {
    recent: vi.fn(),
    modelStatus: vi.fn(() => Promise.resolve({ data: { ready: true, ocr: { up: true }, llm: { up: true }, message: null } })),
    browse: vi.fn(), selection: vi.fn(), upload: vi.fn(),
    excelInspect: vi.fn(), excelPreview: vi.fn(), excelStart: vi.fn(),
  },
}))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn(), warning: vi.fn() } }))

const api = vi.mocked(ingestApi)
const list = api.recent

const file = (over: Partial<RecentFile> = {}): RecentFile => ({
  uuid: 'r1', document_uuid: 'd1', full_number: '34-04-01-M-U4-501', drawing_number: '34-04-01-M-U4-501',
  sheet_number: '', display_number: null, source_filename: '34-04-01-M-U4-501.tif',
  description: 'PIPING ARRANGEMENT', revision_code: 'A', status: 'ready', dirty_reason: null,
  is_edited: false, warning_count: 0,
  created_at: '2026-09-01T00:00:00Z', updated_at: '2026-09-01T00:00:00Z', ...over,
})

const recent = (items: RecentFile[]) => ok({ items })

const TREE: Record<string, {
  root: string; relative_path: string
  folders: { name: string; relative_path: string }[]
  file_count: number
  files: { name: string; relative_path: string; size: number | null; modified_at: string | null; ingested: boolean }[]
}> = {
  '': {
    root: '/archive', relative_path: '',
    folders: [{ name: 'unit-34', relative_path: 'unit-34' }, { name: 'unit-35', relative_path: 'unit-35' }],
    file_count: 2,
    files: [
      { name: 'a.tif', relative_path: 'a.tif', size: 1024, modified_at: null, ingested: false },
      { name: 'b.tif', relative_path: 'b.tif', size: 2048, modified_at: null, ingested: true },
    ],
  },
  'unit-34': {
    root: '/archive', relative_path: 'unit-34',
    folders: [{ name: 'mech', relative_path: 'unit-34/mech' }],
    file_count: 0, files: [],
  },
}

const toast = async () => (await import('sonner')).toast
const renderPage = () => renderAt(<IngestPage />, { url: '/ingest', path: '/ingest' })

beforeEach(() => {
  vi.clearAllMocks()
  list.mockReturnValue(recent([]) as never)
  api.browse.mockImplementation(((path?: string) => TREE[path ?? '']
    ? ok(TREE[path ?? '']) : fail(404)) as never)
  api.selection.mockReturnValue(ok({ queued: 1 }) as never)
  api.upload.mockReturnValue(ok({ accepted: 2, duplicates: 0, revisions: [], skipped_empty: 0 }) as never)
})

describe('the latest files', () => {
  it('says there is nothing yet on a fresh install', async () => {
    renderPage()
    expect(await screen.findByText(/هنوز فایلی وارد نشده است/)).toBeInTheDocument()
  })

  it('asks for the twenty most recently added files', async () => {
    renderPage()
    await screen.findByText(/هنوز فایلی وارد نشده است/)
    expect(list).toHaveBeenCalledWith(20)
  })

  it('a processed file opens in the archive; one still processing does not', async () => {
    list.mockReturnValue(recent([
      file({ uuid: 'r-ready', document_uuid: 'ready-1', source_filename: 'ready.tif', status: 'ready' }),
      file({ uuid: 'r-busy', document_uuid: null, source_filename: 'busy.tif', drawing_number: null,
        status: 'processing', description: null }),
    ]) as never)
    renderPage()

    const readyRow = (await screen.findByText('ready.tif')).closest('a')
    expect(readyRow).toHaveAttribute('href', '/documents/ready-1?revision=A')

    // The one still being read is shown with its state, but is not a link.
    const busy = (await screen.findByText('busy.tif'))
    expect(busy.closest('a')).toBeNull()
    expect(within(busy.closest('li')!).getByText('در حال پردازش')).toBeInTheDocument()
  })

  it('a file the pipeline set aside is listed too, and opens in the set-aside worklist', async () => {
    list.mockReturnValue(recent([
      file({ uuid: 'r-aside', document_uuid: null, full_number: null, drawing_number: null,
        source_filename: 'aside.tif', status: 'dirty', dirty_reason: 'no_title_block', description: null }),
      file({ uuid: 'r-failed', document_uuid: null, full_number: null, drawing_number: null,
        source_filename: 'failed.tif', status: 'failed', description: null }),
    ]) as never)
    renderPage()

    const aside = await screen.findByText('aside.tif')
    expect(aside.closest('a')).toHaveAttribute('href', '/rejected/r-aside')
    expect(within(aside.closest('li')!).getByText('کنارگذاشته‌شده')).toBeInTheDocument()
    const failed = screen.getByText('failed.tif')
    expect(failed.closest('a')).toHaveAttribute('href', '/rejected/r-failed')
    expect(within(failed.closest('li')!).getByText('خطا در پردازش')).toBeInTheDocument()
  })

  it('titles a file by its name, with the drawing number read from it, without dashes', async () => {
    list.mockReturnValue(recent([
      file({ source_filename: '34-06-40-V-10-667.tif', drawing_number: '34-06-40-V-10-667', sheet_number: '001' }),
    ]) as never)
    renderPage()

    const name = await screen.findByText('34-06-40-V-10-667.tif')
    const row = within(name.closest('li')!)
    expect(row.getByText('340640V10667')).toBeInTheDocument()
    expect(row.getByText('001')).toBeInTheDocument()
  })

  it('keeps polling while open, and stops when left', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const { unmount } = renderPage()
    await waitFor(() => expect(list).toHaveBeenCalledTimes(1))

    await act(async () => { vi.advanceTimersByTime(8000) })
    expect(list).toHaveBeenCalledTimes(2)

    unmount()
    await act(async () => { vi.advanceTimersByTime(30_000) })
    expect(list).toHaveBeenCalledTimes(2)
    vi.useRealTimers()
  })
})

describe('picking from the archive', () => {
  it('lists the archive folders at the root', async () => {
    renderPage()
    expect(await screen.findByRole('button', { name: 'unit-34' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'unit-35' })).toBeInTheDocument()
  })

  it('walks into a folder and back out with ".." and the breadcrumb', async () => {
    renderPage()

    await userEvent.click(await screen.findByRole('button', { name: 'unit-34' }))
    expect(await screen.findByRole('button', { name: 'mech' })).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: '..' }))
    expect(await screen.findByRole('button', { name: 'unit-35' })).toBeInTheDocument()
    expect(api.browse.mock.calls.map(c => c[0])).toEqual(['', 'unit-34', ''])
  })

  it('starts processing the files that were ticked', async () => {
    renderPage()
    await screen.findByRole('button', { name: 'unit-34' })

    await userEvent.click(screen.getByRole('checkbox', { name: 'a.tif' }))
    await userEvent.click(screen.getByRole('button', { name: /شروع پردازش/ }))

    expect(api.selection).toHaveBeenCalledWith({ folders: [], files: ['a.tif'] })
    // The newly queued files refresh the list below.
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2))
  })

  it('a whole folder picked sends the folder, not its files', async () => {
    renderPage()
    await screen.findByRole('button', { name: 'unit-34' })

    await userEvent.click(screen.getByRole('checkbox', { name: 'انتخاب کل پوشه unit-34' }))
    await userEvent.click(screen.getByRole('button', { name: /شروع پردازش/ }))

    expect(api.selection).toHaveBeenCalledWith({ folders: ['unit-34'], files: [] })
  })

  it('nothing selected means the start button is disabled', async () => {
    renderPage()
    await screen.findByRole('button', { name: 'unit-34' })
    expect(screen.getByRole('button', { name: /شروع پردازش/ })).toBeDisabled()
  })

  it('lists a file the pipeline cannot read, and leaves it out of a run', async () => {
    api.browse.mockReturnValue(ok({
      root: '/archive', relative_path: '', folders: [], file_count: 2,
      files: [
        { name: 'a.tif', relative_path: 'a.tif', size: 1024, modified_at: null, ingested: false },
        { name: 'plan.dwg', relative_path: 'plan.dwg', size: 4096, modified_at: null, ingested: false, processable: false },
      ],
    }) as never)
    renderPage()

    // It is shown, marked as not processable.
    expect(await screen.findByText('plan.dwg')).toBeInTheDocument()
    expect(screen.getByText('قابل پردازش نیست')).toBeInTheDocument()

    // Ticking only it and starting queues nothing and tells the operator why.
    await userEvent.click(screen.getByRole('checkbox', { name: 'plan.dwg' }))
    await userEvent.click(screen.getByRole('button', { name: /شروع پردازش/ }))
    expect(api.selection).not.toHaveBeenCalled()
    expect((await toast()).warning).toHaveBeenCalled()
  })

  it('an unmounted archive explains itself', async () => {
    api.browse.mockReturnValue(fail(404) as never)
    renderPage()
    expect(await screen.findByText(/INGEST_ROOT/)).toBeInTheDocument()
  })
})

describe('uploading by hand', () => {
  async function openUpload() {
    renderPage()
    await userEvent.click(screen.getByRole('radio', { name: 'آپلود دستی' }))
    return document.querySelector('input[type="file"]') as HTMLInputElement
  }

  const png = (name: string, bytes = 2048) =>
    new File([new Uint8Array(bytes)], name, { type: 'image/png' })

  it('lists the chosen files with their total size', async () => {
    const input = await openUpload()

    await userEvent.upload(input, [png('a.png', 1024), png('b.png', 1024)])

    expect(await screen.findByText('۲ فایل انتخاب شده — ۲ کیلوبایت')).toBeInTheDocument()
    expect(screen.getByText('a.png')).toHaveAttribute('dir', 'ltr')
  })

  it('a file chosen twice is listed once', async () => {
    const input = await openUpload()

    await userEvent.upload(input, [png('a.png')])
    await userEvent.upload(input, [png('a.png')])

    expect(await screen.findByText(/^۱ فایل انتخاب شده/)).toBeInTheDocument()
  })

  it('a file the pipeline cannot read is shown as excluded, not queued', async () => {
    const input = await openUpload()

    // A PDF is readable, so it is kept; a DWG is not, so it is set aside.
    fireEvent.change(input, { target: { files: [
      new File(['%PDF'], 'spec.pdf', { type: 'application/pdf' }),
      new File(['x'], 'plan.dwg', { type: '' }),
    ] } })

    // The DWG is named in the excluded notice, but not in the send list (whose
    // names carry the `code` class); the PDF is in the send list.
    expect(await screen.findByText(/plan\.dwg/)).toBeInTheDocument()
    expect(screen.queryByText('plan.dwg', { selector: 'span.code' })).not.toBeInTheDocument()
    expect(screen.getByText('spec.pdf', { selector: 'span.code' })).toBeInTheDocument()
  })

  it('with nothing readable to send, the send button stays disabled', async () => {
    const input = await openUpload()

    fireEvent.change(input, { target: { files: [new File(['x'], 'plan.dwg', { type: '' })] } })

    expect(await screen.findByText(/plan\.dwg/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'ارسال و شروع پردازش' })).toBeDisabled()
  })

  it('sends the files, reports accepted and duplicate counts, and clears the list', async () => {
    api.upload.mockReturnValue(ok({ accepted: 1, duplicates: 1, revisions: [], skipped_empty: 0 }) as never)
    const input = await openUpload()
    await userEvent.upload(input, [png('a.png'), png('b.png')])

    await userEvent.click(await screen.findByRole('button', { name: 'ارسال و شروع پردازش' }))

    expect(api.upload.mock.calls[0][0].map(f => f.name)).toEqual(['a.png', 'b.png'])
    await waitFor(async () => expect((await toast()).success).toHaveBeenCalledWith(
      '۱ سند در صف پردازش قرار گرفت — ۱ فایل تکراری نادیده گرفته شد'))
    expect(screen.queryByText('a.png')).not.toBeInTheDocument()
  })

  it('keeps the files if sending fails', async () => {
    const pending = deferred<never>()
    api.upload.mockReturnValue(pending.promise as never)
    const input = await openUpload()
    await userEvent.upload(input, [png('a.png')])

    await userEvent.click(await screen.findByRole('button', { name: 'ارسال و شروع پردازش' }))
    await act(async () => { pending.reject(new Error('network')) })

    // errorMessage passes a plain Error's own message through (lib/errors.ts).
    await waitFor(async () => expect((await toast()).error).toHaveBeenCalledWith('network'))
    expect(screen.getByText('a.png')).toBeInTheDocument()
  })
})
