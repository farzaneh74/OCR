import { renderHook } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { atLeast, useIsAdmin, useIsSuperadmin } from './roles'
import { signIn } from '../test/fixtures'

describe('atLeast', () => {
  it.each([
    ['viewer', 'viewer', true], ['viewer', 'admin', false], ['viewer', 'superadmin', false],
    ['admin', 'viewer', true], ['admin', 'admin', true], ['admin', 'superadmin', false],
    ['superadmin', 'viewer', true], ['superadmin', 'admin', true], ['superadmin', 'superadmin', true],
  ] as const)('%s at least %s → %s', (role, floor, expected) => {
    expect(atLeast(role, floor)).toBe(expected)
  })

  it.each([undefined, '', 'root', 'ADMIN'])('an unknown role %s meets no floor', role => {
    expect(atLeast(role, 'viewer')).toBe(false)
  })
})

describe('role hooks', () => {
  it('nobody signed in is neither', () => {
    expect(renderHook(() => useIsAdmin()).result.current).toBe(false)
    expect(renderHook(() => useIsSuperadmin()).result.current).toBe(false)
  })

  it.each([
    ['viewer', false, false], ['admin', true, false], ['superadmin', true, true],
  ] as const)('%s: admin=%s superadmin=%s', (role, admin, superadmin) => {
    signIn(role)
    expect(renderHook(() => useIsAdmin()).result.current).toBe(admin)
    expect(renderHook(() => useIsSuperadmin()).result.current).toBe(superadmin)
  })
})
