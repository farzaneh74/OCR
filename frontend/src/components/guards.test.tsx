import { screen, waitFor } from '@testing-library/react'
import { Route } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import AppLayout from './AppLayout'
import RequireRole from './RequireRole'
import { authApi, systemApi } from '../services/api'
import { useAuthStore } from '../store/auth'
import { signIn } from '../test/fixtures'
import { currentLocation, deferred, fail, ok, renderAt } from '../test/render'

vi.mock('../services/api', () => ({
  authApi: { me: vi.fn() },
  systemApi: { stats: vi.fn(), services: vi.fn(() => new Promise(() => {})) },
  // The main menu's badges: new reports, monitoring warnings.
  reportsApi: { summary: vi.fn(() => new Promise(() => {})) },
  monitoringApi: { overview: vi.fn(() => new Promise(() => {})) },
}))

const me = vi.mocked(authApi.me)

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(systemApi.stats).mockReturnValue(new Promise(() => {}))
})

/* ─── RequireRole ─────────────────────────────────────────────────────────── */

function guarded(floor: 'admin' | 'superadmin', url = '/users') {
  return renderAt(<RequireRole atLeast={floor} />, {
    url, path: '/',
    routes: <>
      <Route element={<RequireRole atLeast={floor} />}>
        <Route path="/users" element={<div>the page</div>} />
      </Route>
      <Route path="/dashboard" element={<div>dashboard</div>} />
    </>,
  })
}

describe('RequireRole', () => {
  it('waits while the user is not known yet, rather than bouncing a superadmin', () => {
    useAuthStore.setState({ token: 't', user: null })
    guarded('admin')

    expect(screen.queryByText('the page')).not.toBeInTheDocument()
    expect(currentLocation()).toBe('/users')
  })

  it.each([['viewer', 'admin'], ['admin', 'superadmin'], ['viewer', 'superadmin']] as const)(
    'a %s is sent to the dashboard from an %s page',
    (role, floor) => {
      signIn(role)
      guarded(floor)

      expect(screen.getByText('dashboard')).toBeInTheDocument()
      expect(currentLocation()).toBe('/dashboard')
    },
  )

  it.each([['admin', 'admin'], ['superadmin', 'admin'], ['superadmin', 'superadmin']] as const)(
    'a %s may open an %s page',
    (role, floor) => {
      signIn(role)
      guarded(floor)

      expect(screen.getByText('the page')).toBeInTheDocument()
    },
  )
})

/* ─── AppLayout ───────────────────────────────────────────────────────────── */

function layout(url = '/dashboard') {
  return renderAt(<AppLayout />, {
    url, path: '/',
    routes: <>
      <Route element={<AppLayout />}>
        <Route path="/dashboard" element={<div>inside</div>} />
      </Route>
      <Route path="/login" element={<div>login page</div>} />
    </>,
  })
}

describe('AppLayout', () => {
  it('without a token, goes to the login page without asking the API', () => {
    layout()

    expect(screen.getByText('login page')).toBeInTheDocument()
    expect(me).not.toHaveBeenCalled()
  })

  it('shows nothing of the panel until the token is checked', () => {
    useAuthStore.setState({ token: 't' })
    me.mockReturnValue(deferred<never>().promise)

    layout()

    expect(screen.queryByText('inside')).not.toBeInTheDocument()
    expect(screen.queryByText('login page')).not.toBeInTheDocument()
  })

  it('a valid token loads the user and renders the page', async () => {
    useAuthStore.setState({ token: 't' })
    me.mockReturnValue(ok({ id: 1, username: 'op', role: 'admin' }) as never)

    layout()

    expect(await screen.findByText('inside')).toBeInTheDocument()
    expect(useAuthStore.getState().user?.username).toBe('op')
  })

  it('a stale token is dropped and the user lands on the login page', async () => {
    useAuthStore.setState({ token: 'stale' })
    localStorage.setItem('token', 'stale')
    me.mockReturnValue(fail(401) as never)

    layout()

    expect(await screen.findByText('login page')).toBeInTheDocument()
    expect(localStorage.getItem('token')).toBeNull()
  })

  it('marks the body while mounted, for the admin layout styles', async () => {
    useAuthStore.setState({ token: 't' })
    me.mockReturnValue(ok({ id: 1, username: 'op', role: 'admin' }) as never)
    const { unmount } = layout()
    await screen.findByText('inside')

    expect(document.body).toHaveClass('admin-layout')
    unmount()
    await waitFor(() => expect(document.body).not.toHaveClass('admin-layout'))
  })
})
