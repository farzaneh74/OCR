/* ═══════════════════════════════════════════════════════════════════════════
   The password policy, as the panel ticks it off while a password is typed.

   The API holds the same rules (app/core/security.py `password_problems`) and
   is the one that counts; this copy is so the operator sees which rule is
   still unmet before they press save, not after. A symbol is recommended -
   it raises the strength - but not required, exactly as on the server.
   ═══════════════════════════════════════════════════════════════════════════ */

export const PASSWORD_MIN_LENGTH = 5

export interface PasswordRule {
  key: string
  label: string
  met: boolean
  /** Required by the server; the others only raise the strength. */
  required: boolean
}

export function passwordRules(password: string, username?: string | null, current?: string): PasswordRule[] {
  const rules: PasswordRule[] = [
    { key: 'length', label: `حداقل ${PASSWORD_MIN_LENGTH.toLocaleString('fa-IR')} کاراکتر`,
      met: password.length >= PASSWORD_MIN_LENGTH, required: true },
    { key: 'letter', label: 'یک حرف', met: /[A-Za-z]/.test(password), required: true },
    { key: 'digit', label: 'یک عدد', met: /\d/.test(password), required: true },
    { key: 'symbol', label: 'یک علامت، مثل ! @ # _', met: /[^A-Za-z0-9\s]/.test(password), required: false },
    { key: 'username', label: 'بدون نام کاربری',
      met: !!password && !(username && username.length >= 3 && password.toLowerCase().includes(username.toLowerCase())),
      required: false },
  ]
  if (current !== undefined) {
    rules.push({ key: 'differs', label: 'با رمز فعلی فرق داشته باشد',
      met: !!password && password !== current, required: true })
  }
  return rules
}

export const passwordAcceptable = (rules: PasswordRule[]) => rules.every(r => r.met || !r.required)

/** 0–4 bars, and what to call them. */
export function passwordStrength(rules: PasswordRule[]): { bars: number; label: string; tone: 'danger' | 'orange' | 'success' } {
  const met = rules.filter(r => r.met && r.key !== 'differs').length
  if (!passwordAcceptable(rules)) {
    return met <= 2 ? { bars: 1, label: 'ضعیف', tone: 'danger' } : { bars: 2, label: 'متوسط', tone: 'orange' }
  }
  return rules.find(r => r.key === 'symbol')?.met
    ? { bars: 4, label: 'قوی', tone: 'success' }
    : { bars: 3, label: 'خوب', tone: 'success' }
}
