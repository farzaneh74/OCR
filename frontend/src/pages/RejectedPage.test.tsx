import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import RejectedPage from './RejectedPage'
import { documentsApi, systemApi } from '../services/api'
import { currentLocation, deferred, fail, ok, renderAt } from '../test/render'
import { signIn } from '../test/fixtures'
import type { RejectedItem } from '../types'

vi.mock('../services/api', () => ({
  systemApi: { rejected: vi.fn() },
  documentsApi: { retryRevision: vi.fn(), removeRevision: vi.fn() },
}))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn(), info: vi.fn() } }))

const rejected = vi.mocked(systemApi.rejected)
const retry = vi.mocked(documentsApi.retryRevision)

const item = (n: number, over: Partial<RejectedItem> = {}): RejectedItem => ({
  uuid: `r${n}`, source_filename: `scan_${n}.png`, source_path: `/archive/scan_${n}.png`,
  status: 'dirty', dirty_reason: 'no_title_block', dirty_detail: `detail ${n}`, error_message: null,
  created_at: '2026-09-01T00:00:00Z', image_url: `/api/v1/documents/revisions/r${n}/image`, ...over,
})

const BY_REASON = { no_title_block: 7, title_block_unreadable: 3 }

function answer(items: RejectedItem[], total = items.length,
                byReason: Record<string, number> = BY_REASON) {
  return ok({ total, page: 1, page_size: 50, by_reason: byReason, items })
}

const renderPage = () => renderAt(<RejectedPage />, { url: '/rejected', path: '/rejected' })
// The reason filters are chips (buttons that press on), not radios.
const filter = (name: RegExp) => screen.getByRole('button', { name })

beforeEach(() => {
  vi.clearAllMocks()
  // Every test below exercises re-running or deleting a sheet, which is the
  // technical expert's: sign in as one by default. Read-only, viewer-facing
  // behaviour has its own describe block below.
  signIn('admin')
  rejected.mockImplementation(((_page: number, _size: number,
    opts?: { reason?: string }) => opts?.reason
    ? answer([item(1)], 7) : answer([item(1), item(2)], 10)) as never)
  retry.mockReturnValue(ok({ status: 'queued' }) as never)
})

describe('the worklist', () => {
  it('lists each sheet with its reason, detail and the way to open it', async () => {
    renderPage()

    const row = (await screen.findByText('scan_1.png')).closest('tr')!
    expect(row).toHaveTextContent('کادر عنوان پیدا نشد')
    expect(row).toHaveTextContent('detail 1')
    expect(within(row).getByRole('button', { name: 'باز کردن' })).toBeInTheDocument()
    expect(within(row).getByRole('button', { name: 'پردازش مجدد' })).toBeInTheDocument()
  })

  it('does not offer the system-error tile any more', async () => {
    renderPage()
    await screen.findByText('scan_1.png')
    expect(screen.queryByText('خطای سامانه')).not.toBeInTheDocument()
  })

  it('an unknown reason is shown as written; a failure with no reason as a processing error', async () => {
    rejected.mockReturnValue(answer([
      item(1, { dirty_reason: 'brand_new_reason' }),
      item(2, { dirty_reason: null, status: 'failed', dirty_detail: null, error_message: 'Traceback…' }),
    ]) as never)
    renderPage()

    expect(await screen.findByText('brand_new_reason')).toBeInTheDocument()
    expect(screen.getByText('خطای پردازش')).toBeInTheDocument()
    expect(screen.getByText('Traceback…')).toBeInTheDocument()
  })

  it('nothing rejected is good news, not an error', async () => {
    rejected.mockReturnValue(answer([], 0, {}) as never)
    renderPage()
    expect(await screen.findByText('هیچ سندی کنار گذاشته نشده است')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'پردازش مجدد این صفحه' })).not.toBeInTheDocument()
  })

  it('a failed load is reported', async () => {
    const { toast } = await import('sonner')
    rejected.mockReturnValue(fail(500) as never)
    renderPage()
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('دریافت فهرست ناموفق بود'))
  })
})

describe('opening a sheet', () => {
  it('a row opens its per-file page', async () => {
    renderPage()
    await userEvent.click(await screen.findByText('scan_1.png'))
    expect(currentLocation()).toBe('/rejected/r1')
  })

  it('the open button opens it too', async () => {
    renderPage()
    const row = (await screen.findByText('scan_2.png')).closest('tr')!
    await userEvent.click(within(row).getByRole('button', { name: 'باز کردن' }))
    expect(currentLocation()).toBe('/rejected/r2')
  })
})

describe('the category row and the summary cards', () => {
  it('offers «عدم وجود نقشه مهندسی (PDF)» as a category and no longer a row of reasons', async () => {
    renderPage()
    await screen.findByText('scan_1.png')

    expect(screen.queryByRole('group', { name: 'دلیل' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /کادر عنوان پیدا نشد/ })).not.toBeInTheDocument()
    const category = screen.getByRole('group', { name: 'دسته' })
    expect(within(category).getAllByRole('button').map(b => b.textContent))
      .toEqual([expect.stringMatching(/همه/), expect.stringMatching(/مشکل کادر عنوان/),
                expect.stringMatching(/شماره یا فیلد ناخوانا/), expect.stringMatching(/کنار گذاشته شده/),
                expect.stringMatching(/خطا در پردازش/), expect.stringMatching(/عدم وجود نقشه مهندسی/)])
  })

  it('the PDF category filters by its reason, from page one, and «همه» clears it', async () => {
    rejected.mockImplementation(((_p: number, _s: number, opts?: { reason?: string }) =>
      answer([item(1, { dirty_reason: 'pdf_no_drawing' })], opts?.reason ? 4 : 10,
             { ...BY_REASON, pdf_no_drawing: 4 })) as never)
    renderPage()
    await screen.findByText('scan_1.png')
    expect(filter(/عدم وجود نقشه مهندسی/)).toHaveTextContent('۴')

    await userEvent.click(filter(/عدم وجود نقشه مهندسی/))
    await waitFor(() => expect(rejected).toHaveBeenLastCalledWith(
      1, 50, { reason: 'pdf_no_drawing', category: undefined, q: '' }))
    expect(filter(/عدم وجود نقشه مهندسی/)).toHaveAttribute('aria-pressed', 'true')

    await userEvent.click(filter(/همه/))
    await waitFor(() => expect(rejected).toHaveBeenLastCalledWith(
      1, 50, { reason: undefined, category: undefined, q: '' }))
  })

  it('«مشکل کادر عنوان» and «شماره یا فیلد ناخوانا» filter by their group, counted like their cards', async () => {
    renderPage()
    await screen.findByText('scan_1.png')
    const category = screen.getByRole('group', { name: 'دسته' })
    // BY_REASON: 7 sheets with no title block, 3 with an unreadable key field.
    expect(within(category).getByRole('button', { name: /مشکل کادر عنوان/ })).toHaveTextContent('۷')
    expect(within(category).getByRole('button', { name: /شماره یا فیلد ناخوانا/ })).toHaveTextContent('۳')

    await userEvent.click(within(category).getByRole('button', { name: /مشکل کادر عنوان/ }))
    await waitFor(() => expect(rejected).toHaveBeenLastCalledWith(
      1, 50, { reason: undefined, category: 'title_block', q: '' }))
    expect(currentLocation()).toContain('category=title_block')

    await userEvent.click(within(category).getByRole('button', { name: /شماره یا فیلد ناخوانا/ }))
    await waitFor(() => expect(rejected).toHaveBeenLastCalledWith(
      1, 50, { reason: undefined, category: 'unreadable', q: '' }))
  })

  it('choosing a bucket drops the PDF filter: one category at a time', async () => {
    renderPage()
    await screen.findByText('scan_1.png')

    await userEvent.click(filter(/عدم وجود نقشه مهندسی/))
    await userEvent.click(filter(/خطا در پردازش/))

    await waitFor(() => expect(rejected).toHaveBeenLastCalledWith(
      1, 50, { reason: undefined, category: 'processing_error', q: '' }))
  })

  it('shows five cards: همه، کادر عنوان، ناخوانا، کنار گذاشته شده‌ها، خطا در پردازش', async () => {
    rejected.mockReturnValue(ok({
      total: 10, page: 1, page_size: 50, items: [item(1)],
      by_reason: { no_title_block: 7, title_block_unreadable: 3 },
      categories: { set_aside: 8, processing_error: 2 },
    }) as never)
    renderPage()
    await screen.findByText('scan_1.png')

    const cards = screen.getByTestId('rejected-summary')
    expect(cards.children).toHaveLength(5)
    expect(cards).toHaveTextContent('همه')
    expect(cards).toHaveTextContent('مشکل کادر عنوان')
    expect(cards).toHaveTextContent('شماره یا فیلد ناخوانا')
    expect(cards).toHaveTextContent(/کنار گذاشته شده‌ها\s*۸/)
    expect(cards).toHaveTextContent(/خطا در پردازش\s*۲/)
  })
})

describe('filtering by category', () => {
  it('always offers the two buckets beside «همه», even with nothing set aside', async () => {
    rejected.mockReturnValue(answer([], 0, {}) as never)
    renderPage()
    await screen.findByText('هیچ سندی کنار گذاشته نشده است')

    expect(filter(/همه/)).toBeInTheDocument()
    expect(filter(/کنار گذاشته شده/)).toBeInTheDocument()
    expect(filter(/خطا در پردازش/)).toBeInTheDocument()
  })

  it('choosing a bucket applies it as the category, from page one', async () => {
    renderPage()
    await screen.findByText('scan_1.png')

    await userEvent.click(filter(/کنار گذاشته شده/))

    await waitFor(() => expect(rejected).toHaveBeenLastCalledWith(
      1, 50, { reason: undefined, category: 'set_aside', q: '' }))
    expect(currentLocation()).toContain('category=set_aside')
  })
})

describe('retrying', () => {
  it('one sheet: queued, removed from the list, counted down', async () => {
    const { toast } = await import('sonner')
    renderPage()
    const row = (await screen.findByText('scan_1.png')).closest('tr')!
    // Once the sheet is re-queued the worklist reloads without it, one lighter.
    rejected.mockReturnValue(answer([item(2)], 9, { no_title_block: 6, title_block_unreadable: 3 }) as never)

    await userEvent.click(within(row).getByRole('button', { name: 'پردازش مجدد' }))

    expect(retry).toHaveBeenCalledWith('r1')
    await waitFor(() => expect(screen.queryByText('scan_1.png')).not.toBeInTheDocument())
    expect(filter(/همه/)).toHaveTextContent('۹')
    expect(toast.success).toHaveBeenCalled()
  })

  it('the button is disabled while its retry is in flight', async () => {
    const pending = deferred<never>()
    retry.mockReturnValue(pending.promise as never)
    renderPage()
    const row = (await screen.findByText('scan_1.png')).closest('tr')!
    const button = within(row).getByRole('button', { name: 'پردازش مجدد' })

    await userEvent.click(button)

    expect(button).toBeDisabled()
    expect(within(screen.getByText('scan_2.png').closest('tr')!).getByRole('button', { name: 'پردازش مجدد' }))
      .toBeEnabled()
  })

  it('a failed retry keeps the sheet on the list', async () => {
    const { toast } = await import('sonner')
    retry.mockReturnValue(fail(500) as never)
    renderPage()
    const row = (await screen.findByText('scan_1.png')).closest('tr')!

    await userEvent.click(within(row).getByRole('button', { name: 'پردازش مجدد' }))

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('ارسال مجدد ۱ سند ناموفق بود'))
    expect(screen.getByText('scan_1.png')).toBeInTheDocument()
  })

  it('the whole page, then reloads', async () => {
    renderPage()
    await screen.findByText('scan_1.png')

    await userEvent.click(screen.getByRole('button', { name: 'پردازش مجدد این صفحه' }))

    await waitFor(() => expect(retry.mock.calls.map(c => c[0])).toEqual(['r1', 'r2']))
    await waitFor(() => expect(rejected).toHaveBeenCalledTimes(2))
  })

  it('retrying the page says how many failed, not just that it started', async () => {
    const { toast } = await import('sonner')
    retry.mockImplementation(((uuid: string) => uuid === 'r2' ? fail(500) : ok({})) as never)
    renderPage()
    await screen.findByText('scan_1.png')

    await userEvent.click(screen.getByRole('button', { name: 'پردازش مجدد این صفحه' }))

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('ارسال مجدد ۱ سند ناموفق بود'))
  })

  it('retrying the last sheet on a page does not claim nothing is rejected anywhere', async () => {
    rejected.mockImplementation(((page: number) => page === 1
      ? answer([item(1)], 1)
      : answer([], 1)) as never)
    renderPage()
    const row = (await screen.findByText('scan_1.png')).closest('tr')!
    rejected.mockReturnValue(answer([item(5)], 60) as never)

    await userEvent.click(within(row).getByRole('button', { name: 'پردازش مجدد' }))

    expect(await screen.findByText('scan_5.png')).toBeInTheDocument()
  })
})

describe('a viewer — read-only, same list as a technical expert', () => {
  beforeEach(() => signIn('viewer'))

  it('sees every sheet but no re-run, delete or selection control', async () => {
    renderPage()
    const row = (await screen.findByText('scan_1.png')).closest('tr')!

    expect(within(row).getByRole('button', { name: 'باز کردن' })).toBeInTheDocument()
    expect(within(row).queryByRole('button', { name: 'پردازش مجدد' })).not.toBeInTheDocument()
    expect(within(row).queryByRole('button', { name: 'حذف سند' })).not.toBeInTheDocument()
    expect(within(row).queryByRole('checkbox')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'پردازش مجدد این صفحه' })).not.toBeInTheDocument()
    expect(screen.queryByRole('checkbox', { name: 'انتخاب همه' })).not.toBeInTheDocument()
  })

  it('can still open a sheet and filter the list', async () => {
    renderPage()
    await userEvent.click(await screen.findByText('scan_1.png'))
    expect(currentLocation()).toBe('/rejected/r1')
  })
})
