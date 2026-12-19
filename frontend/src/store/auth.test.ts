import { describe, expect, it } from 'vitest'
import { useAuthStore } from './auth'
import type { User } from '../types'

const user: User = {
  id: 1, username: 'u', full_name: null, email: null, role: 'admin', is_active: true,
  created_at: '', updated_at: '',
}

describe('auth store', () => {
  it('persists the token so a reload stays signed in', () => {
    useAuthStore.getState().setToken('abc')

    expect(useAuthStore.getState().token).toBe('abc')
    expect(localStorage.getItem('token')).toBe('abc')
  })

  it('keeps the user in memory only', () => {
    useAuthStore.getState().setUser(user)

    expect(useAuthStore.getState().user).toEqual(user)
    expect(Object.keys(localStorage)).not.toContain('user')
  })

  it('logout clears the token everywhere and forgets the user', () => {
    useAuthStore.getState().setToken('abc')
    useAuthStore.getState().setUser(user)

    useAuthStore.getState().logout()

    expect(useAuthStore.getState()).toMatchObject({ token: null, user: null })
    expect(localStorage.getItem('token')).toBeNull()
  })
})
