import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import UsersPage from './UsersPage'
import { authApi, usersApi } from '../services/api'
import { useAuthStore } from '../store/auth'
import { deferred, fail, ok, renderAt } from '../test/render'
import type { User } from '../types'

vi.mock('../services/api', () => ({
  usersApi: { list: vi.fn(), create: vi.fn(), update: vi.fn(), delete: vi.fn() },
  authApi: { changePassword: vi.fn() },
}))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn() } }))

const api = vi.mocked(usersApi)


const user = (id: number, over: Partial<User> = {}): User => ({
  id, username: `user${id}`, full_name: null, email: null, role: 'admin', is_active: true,
  created_at: '', updated_at: '', ...over,
})

const ME = user(1, { username: 'boss', full_name: 'مدیر', role: 'superadmin' })
const OTHERS = [user(2, { full_name: 'علی رضایی', email: 'ali@x.ir' }), user(3, { role: 'viewer', is_active: false })]

function signInAs(me: User) {
  useAuthStore.setState({ token: 't', user: me })
}

const renderPage = () => renderAt(<UsersPage />, { url: '/users', path: '/users' })
const rowOf = async (name: string) => (await screen.findAllByText(name))[0].closest('tr')!
/* Radix dialogs are found by their title text rather than by role: a role query
   walks the accessibility tree of the whole page, which with the roster behind
   the overlay takes seconds per query in jsdom. */
const confirmDialog = async (title: RegExp) =>
  (await screen.findByText(title)).closest('[role="alertdialog"]') as HTMLElement
const toast = async () => (await import('sonner')).toast

beforeEach(() => {
  vi.clearAllMocks()
  signInAs(ME)
  api.list.mockReturnValue(ok([ME, ...OTHERS]) as never)
  api.create.mockReturnValue(ok(user(9)) as never)
  api.update.mockReturnValue(ok(user(2)) as never)
  api.delete.mockReturnValue(ok(undefined) as never)
  vi.mocked(authApi.changePassword).mockReturnValue(ok({}) as never)
})

describe('the roster', () => {
  it('lists users with their role, status, email and initial', async () => {
    renderPage()

    const ali = await rowOf('علی رضایی')
    expect(ali).toHaveTextContent('ali@x.ir')
    expect(ali).toHaveTextContent('کارشناس فنی')
    expect(ali).toHaveTextContent('فعال')
    expect(ali).toHaveTextContent('ع')

    const three = await rowOf('user3')
    expect(within(three).getAllByText('user3')).toHaveLength(2)
    expect(three).toHaveTextContent('کاربر')
    expect(three).toHaveTextContent('غیرفعال')
  })

  it('marks the signed-in user', async () => {
    renderPage()
    expect(await rowOf('مدیر')).toHaveTextContent('شما')
  })

  it('a failure to load the roster is reported, with the reason', async () => {
    api.list.mockReturnValue(fail(403, 'Admin role required') as never)
    renderPage()
    await waitFor(async () => expect((await toast()).error).toHaveBeenCalledWith('Admin role required'))
  })
})

describe('what an admin (not superadmin) may do', () => {
  beforeEach(() => signInAs(user(2, { role: 'admin' })))

  it('reads the roster but is offered no management at all', async () => {
    renderPage()
    await screen.findByText('علی رضایی')

    expect(screen.getByText('کاربران')).toBeInTheDocument()
    expect(screen.getByText('فقط مشاهده')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /کاربر جدید/ })).not.toBeInTheDocument()
    expect(screen.queryByText('عملیات')).not.toBeInTheDocument()
  })

  it('can still change their own password', async () => {
    renderPage()
    expect(await screen.findByRole('button', { name: 'تغییر رمز عبور' })).toBeInTheDocument()
  })
})

describe('adding a user', () => {
  async function openForm() {
    renderPage()
    await screen.findByText('علی رضایی')
    await userEvent.click(screen.getByRole('button', { name: /کاربر جدید/ }))
    return screen.findByRole('dialog')
  }

  it('sends the form, omitting optional fields left blank, and reloads', async () => {
    const dialog = await openForm()
    await userEvent.type(within(dialog).getByLabelText('نام کاربری'), '  sara  ')
    await userEvent.type(within(dialog).getByLabelText('رمز عبور'), 'long-password')
    await userEvent.selectOptions(within(dialog).getByLabelText('نقش'), 'viewer')

    await userEvent.click(within(dialog).getByRole('button', { name: 'افزودن کاربر' }))

    expect(api.create).toHaveBeenCalledWith({
      username: 'sara', password: 'long-password', role: 'viewer', is_active: true,
    })
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(api.list).toHaveBeenCalledTimes(2)
  })

  it('sends the optional fields when given', async () => {
    const dialog = await openForm()
    await userEvent.type(within(dialog).getByLabelText('نام کاربری'), 'sara')
    await userEvent.type(within(dialog).getByLabelText('رمز عبور'), 'long-password')
    await userEvent.type(within(dialog).getByLabelText('نام کامل (اختیاری)'), ' سارا ')
    await userEvent.type(within(dialog).getByLabelText('ایمیل (اختیاری)'), 'sara@x.ir')

    await userEvent.click(within(dialog).getByRole('button', { name: 'افزودن کاربر' }))

    expect(api.create).toHaveBeenCalledWith(expect.objectContaining({ full_name: 'سارا', email: 'sara@x.ir' }))
  })

  it('requires a username and password before sending anything', async () => {
    const dialog = await openForm()
    await userEvent.click(within(dialog).getByRole('button', { name: 'افزودن کاربر' }))

    expect(api.create).not.toHaveBeenCalled()
    expect((await toast()).error).toHaveBeenCalledWith('نام کاربری و رمز الزامی است')
  })

  it('shows a validation error from the server without crashing', async () => {
    api.create.mockReturnValue(fail(422, [{ loc: ['body', 'email'], msg: 'bad email' }]) as never)
    const dialog = await openForm()
    await userEvent.type(within(dialog).getByLabelText('نام کاربری'), 'sara')
    await userEvent.type(within(dialog).getByLabelText('رمز عبور'), 'long-password')

    await userEvent.click(within(dialog).getByRole('button', { name: 'افزودن کاربر' }))

    await waitFor(async () => expect((await toast()).error).toHaveBeenCalledWith('ایمیل: bad email'))
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('cancelling does not leave the typed password in the form for next time', async () => {
    const dialog = await openForm()
    await userEvent.type(within(dialog).getByLabelText('رمز عبور'), 'secret-typed')
    await userEvent.click(within(dialog).getByRole('button', { name: 'انصراف' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())

    await userEvent.click(screen.getByRole('button', { name: /کاربر جدید/ }))

    expect(within(await screen.findByRole('dialog')).getByLabelText('رمز عبور')).toHaveValue('')
  })

  it('a second click while the request is in flight does not create the user twice', async () => {
    api.create.mockReturnValue(deferred<never>().promise as never)
    const dialog = await openForm()
    await userEvent.type(within(dialog).getByLabelText('نام کاربری'), 'sara')
    await userEvent.type(within(dialog).getByLabelText('رمز عبور'), 'long-password')

    const add = within(dialog).getByRole('button', { name: 'افزودن کاربر' })
    await userEvent.click(add)
    await userEvent.click(add)

    expect(api.create).toHaveBeenCalledTimes(1)
  })
})

describe('deactivating, activating and deleting', () => {
  const actions = (row: HTMLElement) => within(row).getAllByRole('button')

  it('deactivating asks first', async () => {
    renderPage()
    const [toggle] = actions(await rowOf('علی رضایی'))

    await userEvent.click(toggle)
    const confirm = await confirmDialog(/آیا از غیرفعال کردن/)
    expect(confirm).toHaveTextContent('user2')
    expect(api.update).not.toHaveBeenCalled()

    fireEvent.click(within(confirm).getByText('غیرفعال کردن'))
    expect(api.update).toHaveBeenCalledWith(2, { is_active: false })
  })

  it('cancelling a deactivation changes nothing', async () => {
    renderPage()
    await userEvent.click(actions(await rowOf('علی رضایی'))[0])
    fireEvent.click(within(await confirmDialog(/آیا از غیرفعال کردن/)).getByText('انصراف'))
    expect(api.update).not.toHaveBeenCalled()
  })

  it('activating needs no confirmation', async () => {
    renderPage()
    await userEvent.click(actions(await rowOf('user3'))[0])
    expect(api.update).toHaveBeenCalledWith(3, { is_active: true })
    expect(screen.queryByText(/آیا از غیرفعال کردن/)).not.toBeInTheDocument()
  })

  it("a refused change shows the server's reason, not just 'error'", async () => {
    api.update.mockReturnValue(fail(403, 'Cannot remove the last active superadmin') as never)
    renderPage()
    await userEvent.click(actions(await rowOf('user3'))[0])

    await waitFor(async () => expect((await toast()).error)
      .toHaveBeenCalledWith('Cannot remove the last active superadmin'))
  })

  it('deleting asks first, then deletes and reloads', async () => {
    renderPage()
    await userEvent.click(actions(await rowOf('علی رضایی'))[1])

    const confirm = await confirmDialog(/آیا از حذف کاربر/)
    fireEvent.click(within(confirm).getByText('حذف کاربر'))

    expect(api.delete).toHaveBeenCalledWith(2)
    await waitFor(() => expect(api.list).toHaveBeenCalledTimes(2))
  })

  it('nobody can deactivate or delete their own account from here', async () => {
    renderPage()
    const own = actions(await rowOf('مدیر'))
    expect(own.every(b => (b as HTMLButtonElement).disabled)).toBe(true)
  })
})

describe('changing your own password', () => {
  async function openForm() {
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'تغییر رمز عبور' }))
    return screen.findByRole('dialog')
  }

  it('sends both passwords and closes', async () => {
    const dialog = await openForm()
    await userEvent.type(within(dialog).getByLabelText('رمز فعلی'), 'old-password')
    await userEvent.type(within(dialog).getByLabelText('رمز جدید'), 'new-password')

    await userEvent.click(within(dialog).getByRole('button', { name: 'ذخیره' }))

    expect(authApi.changePassword).toHaveBeenCalledWith('old-password', 'new-password')
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  })

  it('refuses a new password shorter than eight characters before asking the server', async () => {
    const dialog = await openForm()
    await userEvent.type(within(dialog).getByLabelText('رمز فعلی'), 'old-password')
    await userEvent.type(within(dialog).getByLabelText('رمز جدید'), 'short')

    await userEvent.click(within(dialog).getByRole('button', { name: 'ذخیره' }))

    expect(authApi.changePassword).not.toHaveBeenCalled()
    expect((await toast()).error).toHaveBeenCalledWith('رمز جدید باید حداقل ۸ کاراکتر باشد')
  })

  it('a wrong current password keeps the dialog open with the reason', async () => {
    vi.mocked(authApi.changePassword).mockReturnValue(fail(400, 'Current password is incorrect') as never)
    const dialog = await openForm()
    await userEvent.type(within(dialog).getByLabelText('رمز فعلی'), 'wrong-password')
    await userEvent.type(within(dialog).getByLabelText('رمز جدید'), 'new-password')

    await userEvent.click(within(dialog).getByRole('button', { name: 'ذخیره' }))

    await waitFor(async () => expect((await toast()).error).toHaveBeenCalledWith('Current password is incorrect'))
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })
})
