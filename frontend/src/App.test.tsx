import { render, screen, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import App from './App'
import { authApi } from './services/api'
import { ThemeProvider } from '@/components/theme-provider'
import { TooltipProvider } from '@/components/ui/tooltip'
import { useAuthStore } from './store/auth'
import { ok } from './test/render'

/* The whole application, from a URL, the way a bookmark or a typed address
   reaches it. Every page is real; only the API answers are canned. */

vi.mock('./services/api', () => {
  const pending = () => new Promise(() => {})
  return {
    authApi: { me: vi.fn(), login: vi.fn() },
    systemApi: {
      stats: vi.fn(pending), dashboard: vi.fn(pending), rejected: vi.fn(pending), services: vi.fn(pending),
      issues: vi.fn(pending),
    },
    documentsApi: { list: vi.fn(pending), facets: vi.fn(pending), get: vi.fn(pending) },
    treeApi: { root: vi.fn(pending), browse: vi.fn(pending), search: vi.fn(pending) },
    ingestApi: { batches: vi.fn(pending), browse: vi.fn(pending), recent: vi.fn(pending), modelStatus: vi.fn(pending) },
    usersApi: { list: vi.fn(pending), activity: vi.fn(pending) },
    reportsApi: { summary: vi.fn(pending), mine: vi.fn(pending), targets: vi.fn(pending), list: vi.fn(pending) },
    monitoringApi: { overview: vi.fn(pending) },
    runsApi: { list: vi.fn(pending), summary: vi.fn(pending) },
  }
})

function openAt(path: string) {
  window.history.pushState({}, '', path)
  return render(<ThemeProvider><TooltipProvider><App /></TooltipProvider></ThemeProvider>)
}

function signedInAs(role: 'viewer' | 'admin' | 'superadmin', over: Record<string, unknown> = {}) {
  localStorage.setItem('token', 't')
  useAuthStore.setState({ token: 't' })
  vi.mocked(authApi.me).mockReturnValue(ok({
    id: 1, username: `${role}_user`, full_name: null, email: null, role, is_active: true,
    created_at: '', updated_at: '', ...over,
  }) as never)
}

/* The workbench — the dashboard — shows its latest-documents panel to everyone. */
const workbench = () => screen.findByRole('heading', { name: 'آخرین اسناد' })

beforeEach(() => {
  vi.mocked(authApi.me).mockReset()
})

describe('routing', () => {
  it('the root goes to the login page — there is no landing page', async () => {
    openAt('/')
    expect(await screen.findByRole('heading', { name: 'ورود به حساب' })).toBeInTheDocument()
    await waitFor(() => expect(window.location.pathname).toBe('/login'))
    expect(authApi.me).not.toHaveBeenCalled()
  })

  it.each(['/dashboard', '/browse', '/documents/x', '/ingest', '/users'])(
    '%s without a session goes to the login page', async path => {
      openAt(path)
      expect(await screen.findByRole('heading', { name: 'ورود به حساب' })).toBeInTheDocument()
      expect(window.location.pathname).toBe('/login')
    },
  )

  it('an unknown address goes to the login page', async () => {
    openAt('/no/such/page')
    await waitFor(() => expect(window.location.pathname).toBe('/login'))
  })

  it.each(['/ingest', '/status'])(
    'a viewer who types %s lands on the workbench', async path => {
      signedInAs('viewer')
      openAt(path)
      await waitFor(() => expect(window.location.pathname).toBe('/dashboard'))
      expect(await workbench()).toBeInTheDocument()
    },
  )

  it.each([
    ['/profile', 'پروفایل'],
    ['/issues', 'وضعیت و هشدارهای اسناد'],
    ['/rejected', 'اسناد کنارگذاشته‌شده'],
  ])('anyone signed in may open %s', async (path, heading) => {
    signedInAs('viewer')
    openAt(path)
    expect(await screen.findByRole('heading', { name: heading })).toBeInTheDocument()
  })

  it('a viewer sees the roster, read-only, exactly as a technical expert does', async () => {
    signedInAs('viewer')
    openAt('/users')
    expect(await screen.findByText('فقط مشاهده')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /کاربر جدید/ })).not.toBeInTheDocument()
  })


  it('an account that owes a password change sees nothing but the change', async () => {
    signedInAs('viewer', { must_change_password: true })
    openAt('/dashboard')
    expect(await screen.findByRole('heading', { name: 'یک رمز تازه انتخاب کنید' })).toBeInTheDocument()
    expect(window.location.pathname).toBe('/change-password')
  })

  it.each([
    ['/ingest', 'ورود اسناد'],
    ['/rejected', 'اسناد کنارگذاشته‌شده'],
  ])('an admin may open %s', async (path, heading) => {
    signedInAs('admin')
    openAt(path)
    expect(await screen.findByRole('heading', { name: heading })).toBeInTheDocument()
    expect(window.location.pathname).toBe(path)
  })

  it('an admin may open the users page, read-only', async () => {
    signedInAs('admin')
    openAt('/users')
    expect(await screen.findByText('فقط مشاهده')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /کاربر جدید/ })).not.toBeInTheDocument()
  })

  it('an admin who types /status lands on the workbench', async () => {
    signedInAs('admin')
    openAt('/status')
    await waitFor(() => expect(window.location.pathname).toBe('/dashboard'))
  })

  it('the IT expert may open /status', async () => {
    signedInAs('superadmin')
    openAt('/status')
    expect(await screen.findByRole('heading', { name: 'وضعیت سرویس‌ها' })).toBeInTheDocument()
  })

  it('a signed-in operator who opens the login page goes to the dashboard', async () => {
    signedInAs('admin')
    openAt('/login')
    await waitFor(() => expect(window.location.pathname).toBe('/dashboard'))
  })

  it('the main menu shows every page inside the app shell', async () => {
    signedInAs('superadmin')
    openAt('/dashboard')
    expect(await screen.findByRole('link', { name: 'کاربران' })).toBeInTheDocument()
  })
})
