import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import ActivityPage from './ActivityPage'
import { systemApi } from '../services/api'
import { ok, renderAt } from '../test/render'
import type { ActivityEntry, ActivityPage as ActivityPageData } from '../types'

vi.mock('../services/api', () => ({ systemApi: { activity: vi.fn() } }))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn(), info: vi.fn() } }))

const activity = vi.mocked(systemApi.activity)

const entry = (over: Partial<ActivityEntry> = {}): ActivityEntry => ({
  kind: 'edit', action: 'edit', fields: ['drawing_number'], warning_code: null,
  document_number: '34-04-01', document_uuid: 'doc-1',
  user_id: 1, username: 'sara', user_full_name: 'سارا رضایی',
  created_at: new Date().toISOString(), ...over,
})

function answer(items: ActivityEntry[], over: Partial<ActivityPageData> = {}) {
  return ok({
    total: items.length, page: 1, page_size: 40,
    counts: { edit: 5, review: 3, ingest: 2 }, items, ...over,
  })
}

const renderPage = () => renderAt(<ActivityPage />, { url: '/activity', path: '/activity' })

beforeEach(() => {
  vi.clearAllMocks()
  activity.mockReturnValue(answer([
    entry(),
    entry({ kind: 'ingest', action: 'upload', fields: [], count: 12, label: 'شب‌کاری',
            document_number: null, document_uuid: null, user_full_name: 'علی کریمی' }),
    entry({ kind: 'review', action: 'corrected', document_number: '34-04-02',
            user_full_name: 'رضا احمدی' }),
  ]) as never)
})

describe('the activity history', () => {
  it('shows the counts of each kind and lines for each entry', async () => {
    renderPage()

    expect(await screen.findByText('سارا رضایی')).toBeInTheDocument()
    expect(screen.getByText('۱۲ برگه آپلود کرد')).toBeInTheDocument()
    // The filter chips carry the per-kind counts.
    expect(screen.getByRole('button', { name: /اصلاح‌ها/ })).toHaveTextContent('۵')
    expect(screen.getByRole('button', { name: /بررسی‌ها/ })).toHaveTextContent('۳')
  })

  it('narrows to one kind when a chip is pressed', async () => {
    renderPage()
    await screen.findByText('سارا رضایی')

    await userEvent.click(screen.getByRole('button', { name: /ورود اسناد/ }))
    await waitFor(() => expect(activity).toHaveBeenLastCalledWith(
      expect.objectContaining({ kind: 'ingest' })))
  })

  it('searches by drawing number or person, debounced', async () => {
    renderPage()
    await screen.findByText('سارا رضایی')

    await userEvent.type(screen.getByRole('textbox', { name: 'جست‌وجوی تاریخچه' }), '34-04')
    await waitFor(() => expect(activity).toHaveBeenLastCalledWith(
      expect.objectContaining({ q: '34-04' })))
  })

  it('an empty result explains itself', async () => {
    activity.mockReturnValue(answer([], { counts: { edit: 0, review: 0, ingest: 0 } }) as never)
    renderPage()

    expect(await screen.findByText('فعالیتی یافت نشد')).toBeInTheDocument()
  })

  it('links an entry to its document when one still exists', async () => {
    renderPage()
    const line = (await screen.findByText('سارا رضایی')).closest('li')!
    expect(within(line).getByRole('link')).toHaveAttribute('href', '/documents/doc-1')
  })
})
