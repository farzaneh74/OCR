import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Route } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import Rail from './Rail'
import { documentsApi, systemApi } from '../services/api'
import { useAuthStore } from '../store/auth'
import { useShell } from '../store/shell'
import { signIn } from '../test/fixtures'
import { currentLocation, ok, renderAt } from '../test/render'

vi.mock('../services/api', () => ({
  systemApi: { stats: vi.fn(), services: vi.fn(), queue: vi.fn() },
  documentsApi: { removeRevision: vi.fn() },
}))

const stats = vi.mocked(systemApi.stats)
const services = vi.mocked(systemApi.services)
const queue = vi.mocked(systemApi.queue)

function servicesWith(...states: string[]) {
  return ok({ interval_seconds: 60, history_days: 30, checked_at: null,
    services: states.map((status, i) => ({ key: `s${i}`, label: `s${i}`, group: 'data', status })) })
}

function statsWith(revisions: Partial<Record<string, number>>) {
  return ok({
    documents: { total: 0, needs_review: 0 },
    revisions: { total: 0, pending: 0, processing: 0, ready: 0, dirty: 0, failed: 0, edited: 0, ...revisions },
    queue: { workers_online: 1, active_tasks: 0, reserved_tasks: 0 },
    graph: {},
  })
}

function renderRail(url = '/dashboard') {
  return renderAt(<Rail />, {
    url, path: '/*', routes: <Route path="/login" element={<div>login page</div>} />,
  })
}

const menu = () => screen.getByRole('navigation')
const navLabels = () => within(menu()).getAllByRole('link').map(a => a.textContent)

beforeEach(() => {
  vi.clearAllMocks()
  useShell.setState({ preferred: false, forced: false })
  stats.mockReturnValue(statsWith({}) as never)
  services.mockReturnValue(servicesWith('up', 'up') as never)
  queue.mockReturnValue(ok({ pending: 0, processing: 0, items: [] }) as never)
})

afterEach(() => vi.useRealTimers())

describe('Rail', () => {
  it('a viewer reads everything a technical expert does except ingest', () => {
    signIn('viewer')
    renderRail()

    expect(navLabels()).toEqual([
      'میز کار', 'آرشیو اسناد', 'اسناد بازنگری نهایی', 'کنارگذاشته‌شده',
      'وضعیت و هشدارها', 'تاریخچه فعالیت',
    ])
    expect(screen.queryByText('ورود اسناد')).not.toBeInTheDocument()
    expect(screen.queryByText('کاربران')).not.toBeInTheDocument()
    expect(screen.queryByText('پایش')).not.toBeInTheDocument()
  })

  it('an admin also runs the archive and manages its roster', () => {
    signIn('admin')
    renderRail()

    expect(navLabels()).toEqual([
      'میز کار', 'آرشیو اسناد', 'اسناد بازنگری نهایی', 'ورود اسناد', 'کنارگذاشته‌شده',
      'وضعیت و هشدارها', 'تاریخچه فعالیت', 'کاربران',
    ])
    expect(screen.queryByText('پایش')).not.toBeInTheDocument()
  })

  it('the IT expert also monitors the services', () => {
    signIn('superadmin')
    renderRail()

    expect(navLabels()).toEqual([
      'میز کار', 'آرشیو اسناد', 'اسناد بازنگری نهایی', 'ورود اسناد', 'کنارگذاشته‌شده',
      'وضعیت و هشدارها', 'تاریخچه فعالیت', 'کاربران', 'وضعیت سرویس‌ها',
    ])
  })

  it('marks the status page while a service is down, asking for states only', async () => {
    signIn('superadmin')
    services.mockReturnValue(servicesWith('up', 'down') as never)
    renderRail()

    expect(await screen.findByLabelText('۱ سرویس در دسترس نیست')).toBeInTheDocument()
    expect(services).toHaveBeenCalledWith(false)
  })

  it('an admin never asks for the service status', async () => {
    signIn('admin')
    renderRail()
    await waitFor(() => expect(stats).toHaveBeenCalled())
    expect(services).not.toHaveBeenCalled()
  })

  it('marks the current section, including on a page below it', () => {
    signIn('admin')
    renderRail('/browse')
    expect(screen.getByRole('link', { current: 'page' })).toHaveTextContent('آرشیو اسناد')
  })

  it('shows how many sheets were set aside, counting dirty and failed', async () => {
    signIn('admin')
    stats.mockReturnValue(statsWith({ dirty: 3, failed: 2 }) as never)
    renderRail()

    expect(await screen.findByText('۵')).toBeInTheDocument()
  })

  it('caps a huge count so the badge stays a badge', async () => {
    signIn('admin')
    stats.mockReturnValue(statsWith({ dirty: 5000 }) as never)
    renderRail()

    expect(await screen.findByText('۹۹۹+')).toBeInTheDocument()
  })

  it('shows the processing queue', async () => {
    signIn('viewer')
    stats.mockReturnValue(statsWith({ pending: 40, processing: 2, ready: 58, total: 100 }) as never)
    renderRail()

    expect(await screen.findByText('۴۲ برگه')).toBeInTheDocument()
    expect(screen.getByRole('progressbar', { name: 'پیشرفت پردازش' })).toHaveAttribute('aria-valuenow', '58')
  })

  it('opens the queue popup and lets an admin remove a pending sheet', async () => {
    signIn('admin')
    queue.mockReturnValue(ok({
      pending: 1, processing: 0,
      items: [{ uuid: 'r1', source_filename: 'a0-sheet.tif', status: 'pending',
                source: { kind: 'upload', label: '' }, display_number: null,
                created_at: new Date().toISOString() }],
    }) as never)
    vi.mocked(documentsApi.removeRevision).mockReturnValue(ok({ deleted: 'r1', document_deleted: false }) as never)
    renderRail()

    await userEvent.click(screen.getByRole('button', { name: 'نمایش و مدیریت صف پردازش' }))
    expect(await screen.findByText('صف پردازش')).toBeInTheDocument()
    expect(await screen.findByText('a0-sheet.tif')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'حذف از صف' }))
    expect(documentsApi.removeRevision).toHaveBeenCalledWith('r1')
  })

  it('a viewer sees the queue but is not offered a remove button', async () => {
    signIn('viewer')
    queue.mockReturnValue(ok({
      pending: 1, processing: 0,
      items: [{ uuid: 'r1', source_filename: 'a0-sheet.tif', status: 'pending',
                source: { kind: 'upload', label: '' }, display_number: null,
                created_at: new Date().toISOString() }],
    }) as never)
    renderRail()

    await userEvent.click(screen.getByRole('button', { name: 'نمایش و مدیریت صف پردازش' }))
    expect(await screen.findByText('a0-sheet.tif')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'حذف از صف' })).not.toBeInTheDocument()
  })

  it('a stats outage leaves the menu usable and silent', async () => {
    signIn('admin')
    stats.mockImplementation(() => Promise.reject(new Error('down')))
    renderRail()

    await waitFor(() => expect(stats).toHaveBeenCalled())
    expect(navLabels()).toHaveLength(8)
    expect(screen.getByText('۰ برگه')).toBeInTheDocument()
  })

  it('refreshes the numbers every ten seconds, and stops when it goes away', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    signIn('viewer')
    const { unmount } = renderRail()
    expect(stats).toHaveBeenCalledTimes(1)

    await act(async () => { vi.advanceTimersByTime(10_000) })
    expect(stats).toHaveBeenCalledTimes(2)

    unmount()
    await act(async () => { vi.advanceTimersByTime(30_000) })
    expect(stats).toHaveBeenCalledTimes(2)
  })

  it.each([
    ['superadmin', 'کارشناس آی‌تی'],
    ['admin', 'کارشناس فنی'],
  ] as const)('names a %s in Persian', (role, label) => {
    signIn(role)
    renderRail()
    expect(screen.getByText(label)).toBeInTheDocument()
  })

  it('shows the full name when there is one, and its initial', () => {
    signIn('viewer')
    useAuthStore.setState(s => ({ user: { ...s.user!, full_name: 'سارا رضایی' } }))
    renderRail()

    expect(screen.getByText('سارا رضایی')).toBeInTheDocument()
    expect(screen.getByText('س')).toBeInTheDocument()
  })

  it('the account menu leads to the profile', async () => {
    signIn('viewer')
    renderRail()

    await userEvent.click(screen.getByRole('button', { name: 'حساب کاربری' }))
    await userEvent.click(await screen.findByRole('menuitem', { name: /پروفایل/ }))
    expect(currentLocation()).toBe('/profile')
  })

  it('logging out clears the session and goes to the login page', async () => {
    signIn('viewer')
    renderRail()

    await userEvent.click(screen.getByRole('button', { name: 'حساب کاربری' }))
    await userEvent.click(await screen.findByRole('menuitem', { name: /خروج/ }))

    expect(useAuthStore.getState().token).toBeNull()
    expect(localStorage.getItem('token')).toBeNull()
    expect(currentLocation()).toBe('/login')
  })

  it('the theme switch changes the whole page', async () => {
    signIn('viewer')
    renderRail()

    await userEvent.click(screen.getByRole('button', { name: 'حساب کاربری' }))
    await userEvent.click(await screen.findByRole('menuitem', { name: /تم تاریک/ }))
    expect(document.documentElement).toHaveClass('dark')
  })

  it('collapses to icons and back, remembering the choice', async () => {
    signIn('viewer')
    renderRail()

    await userEvent.click(screen.getByRole('button', { name: 'جمع کردن منو' }))
    expect(screen.getByRole('complementary', { name: 'منوی اصلی' })).toHaveAttribute('data-collapsed')
    // Collapsed, each entry is still named for a screen reader.
    expect(screen.getByRole('link', { name: 'آرشیو اسناد' })).toBeInTheDocument()
    expect(localStorage.getItem('sidebar-collapsed')).toBe('1')

    await userEvent.click(screen.getAllByRole('button', { name: 'باز کردن منو' })[0])
    expect(screen.getByRole('complementary', { name: 'منوی اصلی' })).not.toHaveAttribute('data-collapsed')
  })

  it('the product mark goes to the workbench', async () => {
    signIn('viewer')
    renderRail('/browse')

    await userEvent.click(screen.getByRole('button', { name: 'میز کار' }))
    expect(currentLocation()).toBe('/dashboard')
  })
})
