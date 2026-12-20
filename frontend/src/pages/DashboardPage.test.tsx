import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import DashboardPage from './DashboardPage'
import { documentsApi, systemApi } from '../services/api'
import { signIn } from '../test/fixtures'
import { currentLocation, fail, ok, renderAt } from '../test/render'
import type { DashboardData, DocumentListItem } from '../types'

vi.mock('../services/api', () => ({
  systemApi: { dashboard: vi.fn() },
  documentsApi: { list: vi.fn() },
}))

const dashboard = vi.mocked(systemApi.dashboard)
const list = vi.mocked(documentsApi.list)

function data(over: Partial<DashboardData> = {}): DashboardData {
  const days = Array.from({ length: 14 }, (_, i) => `2026-11-${String(i + 1).padStart(2, '0')}`)
  return {
    days,
    trend: { processed: days.map((_, i) => 100 + i), needs_review: days.map(() => 5), rejected: days.map(() => 1) },
    kpis: {
      documents_total: 4000, documents_week_ago: 3570, processed_today: 312, processed_yesterday: 289,
      needs_review: 50, needs_review_today: 4, needs_review_yesterday: 9,
      has_warning: 30, set_aside: 125, processing_error: 40, final_review: 3800,
      edited_week: 14, rejected: 165,
    },
    sparks: { documents_total: [1, 2, 3], processed: [1, 2, 3], needs_review: [3, 2, 1], edited: [0, 1, 2] },
    status: { ready: 3360, pending: 360, processing: 115, rejected: 165, set_aside: 125, processing_error: 40, total: 4000 },
    queue: { queued: 11, pending: 8, processing: 3, workers: 2, busy: 12, capacity: 16, eta_seconds: 240 },
    activity: [{
      kind: 'edit', action: 'edit', fields: ['description'], warning_code: null,
      document_number: '34-02-11-J-54-207', document_uuid: 'd9', user_id: 1, username: 'ali',
      user_full_name: 'علی رضایی', created_at: new Date(Date.now() - 12 * 60_000).toISOString(),
    }],
    ...over,
  }
}

const doc = (over: Partial<DocumentListItem> = {}): DocumentListItem => ({
  uuid: 'd1', full_number: '34-04-01-M-U4-501', sheet_number: '',
  description: 'PIPING ARRANGEMENT', size: 'A1', scale: '1:50', latest_revision_code: 'B',
  revision_count: 2, reference_count: 3, updated_at: new Date().toISOString(), warning_count: 0,
  status: 'ready', ...over,
})

const tile = (label: string) => screen.getByText(label).closest('div.rounded-2xl') as HTMLElement

// The five category cards sit in one grid; "کل اسناد" appears only there, so
// its grid parent scopes queries away from the donut legend and attention
// cards, which repeat the same labels and numbers.
const cards = () => within(tile('کل اسناد').parentElement as HTMLElement)
const card = (label: string) => cards().getByText(label).closest('div.rounded-2xl') as HTMLElement

function renderDashboard() {
  return renderAt(<DashboardPage />, { url: '/dashboard', path: '/dashboard' })
}

beforeEach(() => {
  vi.clearAllMocks()
  signIn('admin')
  dashboard.mockReturnValue(ok(data()) as never)
  list.mockReturnValue(ok({ total: 1, page: 1, page_size: 8, items: [doc()] }) as never)
})

afterEach(() => { vi.useRealTimers() })

describe('DashboardPage', () => {
  it('asks for fourteen days of history and the eight most recently changed documents', async () => {
    renderDashboard()
    await screen.findByText('340401MU4501')
    expect(dashboard).toHaveBeenCalledWith(14)
    expect(list).toHaveBeenCalledWith({ page: 1, page_size: 8, sort: 'updated_at', order: 'desc' })
  })

  it('shows the warning categories', async () => {
    renderDashboard()

    await screen.findByText('۴٬۰۰۰')
    // کل اسناد: the total, with its week-on-week change.
    expect(tile('کل اسناد')).toHaveTextContent('۱۲٪ نسبت به هفته‌ی قبل')
    // The five cards are read-only totals. Their labels/numbers repeat in the
    // status donut and the attention cards, so scope every lookup to the grid.
    const review = card('نیازمند بررسی')
    expect(review).toHaveTextContent('۵۰')
    expect(review).toHaveTextContent('۵ سند از دیروز')
    expect(card('هشداردارها')).toHaveTextContent('۳۰')
    expect(card('کنار گذاشته شده')).toHaveTextContent('۱۲۵')
    expect(card('خطا در پردازش')).toHaveTextContent('۴۰')
  })

  it('a first week, with nothing to compare against, says so rather than NaN', async () => {
    dashboard.mockReturnValue(ok(data({
      kpis: { ...data().kpis, documents_week_ago: 0, processed_yesterday: 0 },
    })) as never)
    renderDashboard()

    await screen.findByText('کل اسناد')
    expect(document.body.textContent).not.toMatch(/NaN|Infinity/)
    // With no week-ago base there is no percentage to show, so the tile falls
    // back to its plain caption rather than printing NaN٪.
    expect(tile('کل اسناد')).toHaveTextContent('همه‌ی اسناد بارگذاری‌شده')
  })

  it('the attention panel opens the documents that need review', async () => {
    renderDashboard()
    await screen.findByText('۴٬۰۰۰')
    await userEvent.click(screen.getByRole('link', { name: /سند نیازمند بررسی/ }))
    expect(currentLocation()).toBe('/browse?attention=needs_review')
  })

  it('where the sheets stand: the share complete and the queue', async () => {
    renderDashboard()
    await screen.findByText('۴٬۰۰۰')

    expect(screen.getByRole('img', { name: '۸۴٪ تکمیل' })).toBeInTheDocument()
    expect(screen.getByText('۱۱ برگه در صف')).toBeInTheDocument()
    // The busy-processor count is not shown on the dashboard.
    expect(screen.queryByText(/پردازشگر مشغول/)).not.toBeInTheDocument()
    expect(screen.getByText(/پایان حدود ۴ دقیقه دیگر/)).toBeInTheDocument()
  })

  it('a queue with nobody to take it says no processor answered', async () => {
    dashboard.mockReturnValue(ok(data({ queue: { ...data().queue, workers: 0, busy: 0, capacity: 0 } })) as never)
    renderDashboard()
    expect(await screen.findByText('هیچ پردازشگری پاسخ نداد')).toBeInTheDocument()
  })

  it('opens the set-aside worklist from the attention panel', async () => {
    renderDashboard()
    await screen.findByText('۴٬۰۰۰')
    await userEvent.click(screen.getByRole('link', { name: /برگه کنارگذاشته‌شده/ }))
    // The set-aside and processing-error buckets live on the dedicated rejected
    // page now, with the clicked bucket pre-applied.
    expect(currentLocation()).toBe('/rejected?category=set_aside')
  })

  it('opens the processing-error worklist from the attention panel', async () => {
    renderDashboard()
    await screen.findByText('۴٬۰۰۰')
    await userEvent.click(screen.getByRole('link', { name: /خطا در پردازش/ }))
    expect(currentLocation()).toBe('/rejected?category=processing_error')
  })

  it('shows the final-review count as a top card, not in the attention panel', async () => {
    renderDashboard()
    await screen.findByText('۴٬۰۰۰')
    expect(card('اسناد بازنگری نهایی')).toHaveTextContent('۳٬۸۰۰')
    expect(screen.queryByRole('link', { name: /اسناد بازنگری نهایی/ })).not.toBeInTheDocument()
  })

  it('a viewer sees the attention counts too', async () => {
    signIn('viewer')
    renderDashboard()
    await screen.findByText('۴٬۰۰۰')

    expect(screen.getByText('برگه کنارگذاشته‌شده')).toBeInTheDocument()
  })

  it('lists recent documents with their state, and opens one', async () => {
    list.mockReturnValue(ok({ total: 2, page: 1, page_size: 8, items: [
      doc(), doc({ uuid: 'd2', full_number: '34-01-07-I-BB-511', warning_count: 2 }),
    ] }) as never)
    renderDashboard()

    const second = (await screen.findByText('340107IBB511')).closest('a')!
    expect(within(second).getByText('نیازمند بررسی')).toBeInTheDocument()
    expect(within(screen.getByText('340401MU4501').closest('a')!).getByText('پردازش‌شده')).toBeInTheDocument()

    await userEvent.click(second)
    expect(currentLocation()).toBe('/documents/d2')
  })

  it('titles a recent document by its file name, with the drawing number read and its sheet beneath', async () => {
    list.mockReturnValue(ok({ total: 1, page: 1, page_size: 8, items: [doc({
      source_filename: '34-06-40-V-10-667.tif', drawing_number_core: '34-06-40-V-10-667',
      full_number: '34-06-40-V-10-667-001', sheet_number: '001',
    })] }) as never)
    renderDashboard()

    const row = (await screen.findByText('34-06-40-V-10-667.tif')).closest('a')!
    expect(row).toHaveAttribute('href', '/documents/d1')
    expect(within(row).getByText('340640V10667')).toBeInTheDocument()
    expect(within(row).getByText('001')).toBeInTheDocument()
  })

  it('the trend draws what came in, what was filed, held for review and set aside', async () => {
    const zeros = Array.from({ length: 14 }, () => 0)
    // Three uploads three days ago, every one set aside: not a flat line.
    const uploaded = zeros.map((_, i) => (i === 10 ? 3 : 0))
    dashboard.mockReturnValue(ok(data({
      trend: { uploaded, processed: zeros, needs_review: zeros, rejected: uploaded },
    })) as never)
    renderDashboard()

    const chart = await screen.findByRole('img', { name: 'روند پردازش' })
    const panel = chart.closest('section') ?? chart.parentElement!.parentElement!
    for (const label of ['بارگذاری‌شده', 'ثبت در آرشیو', 'نیازمند بررسی', 'کنارگذاشته / خطا']) {
      expect(within(panel as HTMLElement).getAllByText(label).length).toBeGreaterThan(0)
    }
    // One line per series.
    expect(chart.querySelectorAll('path').length).toBeGreaterThanOrEqual(4)
  })

  it('tells the story of recent work', async () => {
    renderDashboard()
    const entry = (await screen.findByText('علی رضایی')).closest('li')!
    expect(entry).toHaveTextContent('عنوان را اصلاح کرد در')
    expect(entry).toHaveTextContent('340211J54207')
    expect(entry).toHaveTextContent('۱۲ دقیقه پیش')
  })

  it('an empty archive invites an admin to start an import', async () => {
    list.mockReturnValue(ok({ total: 0, page: 1, page_size: 8, items: [] }) as never)
    renderDashboard()

    expect(await screen.findByText(/هنوز سندی وارد سامانه نشده است/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'شروع ورود اسناد' })).toHaveAttribute('href', '/ingest')
  })

  it('an unreachable API is reported as such, never as an empty archive', async () => {
    dashboard.mockReturnValue(fail(503) as never)
    renderDashboard()

    expect(await screen.findByText(/دریافت وضعیت سامانه ناموفق بود/)).toBeInTheDocument()
  })

  it('another range asks for that many days', async () => {
    renderDashboard()
    await screen.findByText('۴٬۰۰۰')
    await userEvent.click(screen.getByRole('radio', { name: '۳۰ روز' }))
    await waitFor(() => expect(dashboard).toHaveBeenLastCalledWith(30))
  })

  it('refreshes itself while open, and stops when left', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const { unmount } = renderDashboard()
    await waitFor(() => expect(dashboard).toHaveBeenCalledTimes(1))

    await act(async () => { vi.advanceTimersByTime(15_000) })
    expect(dashboard).toHaveBeenCalledTimes(2)

    unmount()
    await act(async () => { vi.advanceTimersByTime(60_000) })
    expect(dashboard).toHaveBeenCalledTimes(2)
  })
})
