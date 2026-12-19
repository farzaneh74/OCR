import { useThemeContext } from '@/components/theme-provider'

/**
 * Compatibility shim for the pre-migration `{ dark, toggleDark }` API.
 *
 * The real implementation now lives in components/theme-provider.tsx, which is
 * a single shared context rather than the three independent useState copies
 * this hook used to hand out. Consumers (Rail, LoginPage, LandingPage) move to
 * useThemeContext directly as they are migrated; this file is deleted once the
 * last one has.
 */
export function useTheme() {
  const { resolvedTheme, toggle } = useThemeContext()
  return { dark: resolvedTheme === 'dark', toggleDark: toggle }
}
