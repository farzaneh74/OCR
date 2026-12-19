import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { Route } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import LoginPage from './LoginPage'
import { authApi } from '../services/api'
import { useAuthStore } from '../store/auth'
import { currentLocation, deferred, fail, ok, renderAt } from '../test/render'

vi.mock('../services/api', () => ({ authApi: { login: vi.fn(), me: vi.fn() } }))

const api = vi.mocked(authApi)
const USER = { id: 1, username: 'op', full_name: null, email: null, role: 'admin', is_active: true }

function renderLogin() {
  return renderAt(<LoginPage />, {
    url: '/login', path: '/login',
    routes: <>
      <Route path="/dashboard" element={<div>dashboard</div>} />
      <Route path="/" element={<div>landing</div>} />
    </>,
  })
}

const username = () => screen.getByLabelText('نام کاربری')
const password = () => screen.getByLabelText('رمز عبور')
const submit = () => screen.getByRole('button', { name: /ورود به سامانه/ })

beforeEach(() => {
  vi.clearAllMocks()
  api.login.mockReturnValue(ok({ access_token: 'tok', refresh_token: '', token_type: 'bearer', expires_in: 1 }) as never)
  api.me.mockReturnValue(ok(USER) as never)
})

describe('LoginPage', () => {
  it('an operator already signed in goes straight to the dashboard', () => {
    useAuthStore.setState({ token: 'existing' })
    renderLogin()
    expect(screen.getByText('dashboard')).toBeInTheDocument()
  })

  it('signs in, stores the session and goes to the dashboard', async () => {
    renderLogin()

    await userEvent.type(username(), 'op')
    await userEvent.type(password(), 'secret-123')
    await userEvent.click(submit())

    await waitFor(() => expect(currentLocation()).toBe('/dashboard'))
    expect(api.login).toHaveBeenCalledWith('op', 'secret-123')
    expect(localStorage.getItem('token')).toBe('tok')
    expect(useAuthStore.getState().user).toEqual(USER)
  })

  it('Enter in either field submits', async () => {
    renderLogin()

    await userEvent.type(username(), 'op')
    await userEvent.type(password(), 'secret-123{Enter}')

    await waitFor(() => expect(api.login).toHaveBeenCalledTimes(1))
  })

  it('both fields are required, and nothing is sent without them', async () => {
    renderLogin()

    await userEvent.type(username(), 'op')
    await userEvent.click(submit())

    expect(screen.getByText('نام کاربری و رمز عبور الزامی است')).toBeInTheDocument()
    expect(api.login).not.toHaveBeenCalled()
  })

  it("shows the server's reason when it gives one", async () => {
    api.login.mockReturnValue(fail(403, 'User is inactive') as never)
    renderLogin()

    await userEvent.type(username(), 'op')
    await userEvent.type(password(), 'x{Enter}')

    expect(await screen.findByText('User is inactive')).toBeInTheDocument()
    expect(useAuthStore.getState().token).toBeNull()
  })

  it('a failure with no reason reads as a wrong password, in Persian', async () => {
    api.login.mockImplementation(() => Promise.reject({}) as never)
    renderLogin()

    await userEvent.type(username(), 'op')
    await userEvent.type(password(), 'x{Enter}')

    expect(await screen.findByText('نام کاربری یا رمز عبور اشتباه است')).toBeInTheDocument()
  })

  it('a 422 does not crash the page', async () => {
    api.login.mockReturnValue(fail(422, [{ loc: ['body', 'password'], msg: 'too short' }]) as never)
    renderLogin()

    await userEvent.type(username(), 'op')
    await userEvent.type(password(), 'x{Enter}')

    expect(await screen.findByText('رمز عبور: too short')).toBeInTheDocument()
  })

  it('a correct password with a failing profile lookup does not leave a half-signed-in session', async () => {
    api.me.mockReturnValue(fail(500, 'boom') as never)
    renderLogin()

    await userEvent.type(username(), 'op')
    await userEvent.type(password(), 'x{Enter}')

    expect(await screen.findByText('boom')).toBeInTheDocument()
    expect(useAuthStore.getState().token).toBeNull()
    expect(localStorage.getItem('token')).toBeNull()
    expect(currentLocation()).toBe('/login')
  })

  it('a second Enter while signing in does not send a second login', async () => {
    const pending = deferred<never>()
    api.login.mockReturnValue(pending.promise as never)
    renderLogin()

    await userEvent.type(username(), 'op')
    await userEvent.type(password(), 'x{Enter}{Enter}{Enter}')

    expect(api.login).toHaveBeenCalledTimes(1)
    expect(submit()).toBeDisabled()
  })

  it('a new attempt clears the previous error', async () => {
    api.login.mockReturnValueOnce(fail(401, 'Invalid credentials') as never)
    renderLogin()
    await userEvent.type(username(), 'op')
    await userEvent.type(password(), 'x{Enter}')
    await screen.findByText('Invalid credentials')

    const pending = deferred<never>()
    api.login.mockReturnValue(pending.promise as never)
    await userEvent.click(submit())

    expect(screen.queryByText('Invalid credentials')).not.toBeInTheDocument()
  })

  it('the eye button reveals and hides the password', async () => {
    renderLogin()
    expect(password()).toHaveAttribute('type', 'password')

    await userEvent.click(screen.getByRole('button', { name: 'نمایش رمز عبور' }))
    expect(password()).toHaveAttribute('type', 'text')

    await userEvent.click(screen.getByRole('button', { name: 'پنهان کردن رمز عبور' }))
    expect(password()).toHaveAttribute('type', 'password')
  })
})
