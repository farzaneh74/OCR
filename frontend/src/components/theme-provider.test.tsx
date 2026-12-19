import { act, render, renderHook, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ThemeProvider, useThemeContext } from './theme-provider'
import { toast } from 'sonner'
import { Toaster } from './ui/sonner'
import { useTheme } from '../hooks/useTheme'

const wrapper = ({ children }: { children: ReactNode }) =>
  <ThemeProvider>{children}</ThemeProvider>

function mockSystemDark(dark: boolean) {
  const listeners: (() => void)[] = []
  const query = {
    matches: dark,
    addEventListener: (_: string, fn: () => void) => listeners.push(fn),
    removeEventListener: vi.fn(),
  }
  vi.spyOn(window, 'matchMedia').mockReturnValue(query as unknown as MediaQueryList)
  return {
    change(next: boolean) { query.matches = next; listeners.forEach(fn => fn()) },
    query,
  }
}

afterEach(() => vi.restoreAllMocks())

describe('ThemeProvider', () => {
  it('opens light by default — the operators asked for it', () => {
    const { result } = renderHook(() => useThemeContext(), { wrapper })

    expect(result.current.theme).toBe('light')
    expect(result.current.resolvedTheme).toBe('light')
    expect(document.documentElement).not.toHaveClass('dark')
  })

  it('toggle switches the page and remembers the choice', () => {
    const { result } = renderHook(() => useThemeContext(), { wrapper })

    act(() => result.current.toggle())

    expect(result.current.resolvedTheme).toBe('dark')
    expect(document.documentElement).toHaveClass('dark')
    expect(localStorage.getItem('theme')).toBe('dark')

    act(() => result.current.toggle())
    expect(document.documentElement).not.toHaveClass('dark')
  })

  it('a stored choice survives a reload', () => {
    localStorage.setItem('theme', 'dark')
    const { result } = renderHook(() => useThemeContext(), { wrapper })
    expect(result.current.resolvedTheme).toBe('dark')
  })

  it('a garbage stored value is ignored rather than trusted', () => {
    localStorage.setItem('theme', 'purple')
    const { result } = renderHook(() => useThemeContext(), { wrapper })
    expect(result.current.theme).toBe('light')
  })

  it("'system' follows the OS, including a change while the page is open", () => {
    const os = mockSystemDark(true)
    localStorage.setItem('theme', 'system')

    const { result } = renderHook(() => useThemeContext(), { wrapper })
    expect(result.current.resolvedTheme).toBe('dark')

    act(() => os.change(false))
    expect(result.current.resolvedTheme).toBe('light')
    expect(document.documentElement).not.toHaveClass('dark')
  })

  it('an explicit choice ignores the OS', () => {
    const os = mockSystemDark(true)
    const { result } = renderHook(() => useThemeContext(), { wrapper })

    act(() => os.change(true))

    expect(result.current.resolvedTheme).toBe('light')
  })

  it('storage that throws (private mode) does not break the toggle', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('quota') })
    const { result } = renderHook(() => useThemeContext(), { wrapper })

    act(() => result.current.toggle())

    expect(result.current.resolvedTheme).toBe('dark')
  })

  it('using the context outside the provider fails loudly', () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    expect(() => renderHook(() => useThemeContext())).toThrow(/ThemeProvider/)
  })

  it('the legacy useTheme shim reports the same state', () => {
    const { result } = renderHook(() => useTheme(), { wrapper })
    expect(result.current.dark).toBe(false)
    act(() => result.current.toggleDark())
    expect(result.current.dark).toBe(true)
  })
})

describe('Toaster', () => {
  it('follows the panel theme, not the OS', async () => {
    mockSystemDark(true)
    function Toggle() {
      const { toggle } = useThemeContext()
      return <button onClick={toggle}>toggle</button>
    }
    render(<ThemeProvider><Toaster /><Toggle /></ThemeProvider>)
    act(() => { toast('saved') })
    await screen.findByText('saved')

    // The panel is light while the OS is dark: a toast must be light too.
    const theme = () => document.querySelector('[data-sonner-toaster]')?.getAttribute('data-sonner-theme')
    expect(theme()).toBe('light')

    await userEvent.click(screen.getByText('toggle'))
    expect(theme()).toBe('dark')
  })
})
