import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import StatusPage, { bucketColour, describe as describeService } from './StatusPage'
import { systemApi } from '../services/api'
import { signIn } from '../test/fixtures'
import { fail, ok, renderAt } from '../test/render'
import type { ServiceStatus, ServicesSummary } from '../types'

vi.mock('../services/api', () => ({
  systemApi: { services: vi.fn(), checkServices: vi.fn() },
}))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }))

const services = vi.mocked(systemApi.services)
const checkServices = vi.mocked(systemApi.checkServices)

const hours = Array.from({ length: 24 }, (_, i) => ({
  start: `2026-09-27T${String(i).padStart(2, '0')}:00:00Z`, checks: 60, up: 60,
}))
const days = Array.from({ length: 30 }, (_, i) => ({
  start: new Date(Date.UTC(2026, 7, 29 + i)).toISOString(), checks: 1440, up: i === 29 ? 1400 : 1440,
}))

const service = (over: Partial<ServiceStatus>): ServiceStatus => ({
  key: 'ocr_model', label: 'مدل OCR', group: 'models', status: 'up', latency_ms: 42,
  last_checked_at: '2026-09-27T12:00:00Z', last_error: null, detail: null, since: '2026-09-20T08:00:00Z',
  uptime_24h: 100, uptime_30d: 99.9, hours, days, ...over,
})

function summary(list: ServiceStatus[]): ServicesSummary {
  return { interval_seconds: 60, history_days: 30, checked_at: '2026-09-27T12:00:00Z', services: list }
}

const ALL_UP = summary([
  service({}),
  service({ key: 'language_model', label: 'مدل زبانی' }),
  service({ key: 'database', label: 'پایگاه داده', group: 'data' }),
])

const renderPage = () => renderAt(<StatusPage />, { url: '/status', path: '/status' })

beforeEach(() => {
  vi.clearAllMocks()
  signIn('superadmin')
  services.mockReturnValue(ok(ALL_UP) as never)
})

describe('the status page', () => {
  it('says everything is up and lists each service under its group', async () => {
    renderPage()

    expect(await screen.findByText('همه‌ی سرویس‌ها در دسترس‌اند')).toBeInTheDocument()
    const models = screen.getByRole('region', { name: 'مدل‌های هوش مصنوعی' })
    expect(within(models).getAllByRole('article').map(a => a.getAttribute('aria-label')))
      .toEqual(['مدل OCR', 'مدل زبانی'])
    expect(screen.queryByRole('region', { name: 'برنامه و پردازش' })).not.toBeInTheDocument()
    const data = screen.getByRole('region', { name: 'داده و صف' })
    expect(within(data).getByRole('article', { name: 'پایگاه داده' })).toHaveTextContent('در دسترس')
  })

  it('names the services that are down, with the reason', async () => {
    services.mockReturnValue(ok(summary([
      service({ status: 'down', last_error: 'ConnectError: connection refused', uptime_24h: 50 }),
      service({ key: 'database', label: 'پایگاه داده', group: 'data' }),
    ])) as never)
    renderPage()

    expect(await screen.findByText('۱ سرویس در دسترس نیست')).toBeInTheDocument()
    const card = screen.getByRole('article', { name: 'مدل OCR' })
    expect(card).toHaveTextContent('در دسترس نیست')
    expect(card).toHaveTextContent('ConnectError: connection refused')
  })

  it('draws a bar per day and per hour, each read out in words', async () => {
    renderPage()

    const card = await screen.findByRole('article', { name: 'مدل OCR' })
    const [month, day] = within(card).getAllByRole('list')
    expect(within(month).getAllByRole('listitem')).toHaveLength(30)
    expect(within(day).getAllByRole('listitem')).toHaveLength(24)
    expect(within(month).getAllByRole('listitem')[29].getAttribute('aria-label')).toContain('۹۷٫۲۲٪')

    await userEvent.hover(within(month).getAllByRole('listitem')[29])
    expect(card).toHaveTextContent('۱٬۴۴۰ بررسی')
  })

  it('checks now on request and shows the fresh answer', async () => {
    checkServices.mockReturnValue(ok(summary([service({ status: 'down', last_error: 'boom' })])) as never)
    renderPage()
    await screen.findByText('همه‌ی سرویس‌ها در دسترس‌اند')

    await userEvent.click(screen.getByRole('button', { name: /بررسی اکنون/ }))

    expect(checkServices).toHaveBeenCalledOnce()
    expect(await screen.findByText('۱ سرویس در دسترس نیست')).toBeInTheDocument()
  })

  it('says so when the status cannot be fetched', async () => {
    services.mockReturnValue(fail(500) as never)
    renderPage()

    expect(await screen.findByText('دریافت وضعیت سرویس‌ها ناموفق بود')).toBeInTheDocument()
  })
})

describe('the line under a service', () => {
  it('a worker says how many replicas answered, not how long the ping took', () => {
    expect(describeService(service({ key: 'worker', group: 'app', detail: '16 replicas', latency_ms: 1500 })))
      .toBe('۱۶ replica فعال')
    expect(describeService(service({ key: 'graph_worker', group: 'app', detail: '1 replica' })))
      .toBe('۱ replica فعال')
  })

  it('a model says how fast it answered; the API, checking itself, says nothing', () => {
    expect(describeService(service({ latency_ms: 42 }))).toBe('پاسخ در ۴۲ میلی‌ثانیه')
    expect(describeService(service({ key: 'api', group: 'app', latency_ms: 0 }))).toBeNull()
  })
})

describe('bucketColour', () => {
  it('tells no data from all down', () => {
    expect(bucketColour({ start: '', checks: 0, up: 0 })).toBe('var(--border)')
    // The NeginDS status hues: danger, success, warning, orange.
    expect(bucketColour({ start: '', checks: 10, up: 0 })).toBe('var(--danger)')
    expect(bucketColour({ start: '', checks: 10, up: 10 })).toBe('var(--success)')
    expect(bucketColour({ start: '', checks: 10, up: 9 })).toBe('var(--warning)')
    expect(bucketColour({ start: '', checks: 10, up: 5 })).toBe('var(--orange)')
  })
})
