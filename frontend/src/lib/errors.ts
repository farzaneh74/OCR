/* ═══════════════════════════════════════════════════════════════════════════
   Turning an API error into something a person can read.

   Every caller used to do this inline:

       show(e?.response?.data?.detail || 'خطا', 'error')

   which is correct for the errors this API raises deliberately — those carry a
   string `detail`. It is wrong for the one FastAPI raises on its own: a 422
   validation error's `detail` is an ARRAY of objects. Passing that to a toast
   hands React an object as a child, React throws, and the whole page unmounts
   to white. The operator sees no error, no form, and nothing to click.

   So the shape is handled in one place. The cost of getting this wrong is not
   a bad message, it is a blank screen.
   ═══════════════════════════════════════════════════════════════════════════ */

/** Field names as the panel labels them, so a 422 names something the operator
    recognises rather than the JSON key it happens to be stored under. */
const FIELD_LABELS: Record<string, string> = {
  username: 'نام کاربری',
  password: 'رمز عبور',
  new_password: 'رمز جدید',
  current_password: 'رمز فعلی',
  email: 'ایمیل',
  full_name: 'نام و نام خانوادگی',
  role: 'نقش',
  is_active: 'وضعیت',
  relative_path: 'مسیر',
  drawing_number: 'شماره نقشه',
  revision: 'ویرایش',
}

interface ValidationItem {
  loc?: unknown[]
  msg?: string
}

/** The field a 422 item is about: the last string in `loc`, since `loc` is
    ("body", "email") and the first element only says where it came from. */
function fieldOf(item: ValidationItem): string | null {
  const loc = Array.isArray(item.loc) ? item.loc : []
  for (let i = loc.length - 1; i >= 0; i--) {
    const part = loc[i]
    if (typeof part === 'string' && part !== 'body' && part !== 'query') return part
  }
  return null
}

/**
 * A displayable message for any error this API can produce.
 *
 * @param error    whatever was thrown — an Axios error, or anything else
 * @param fallback shown when the error carries nothing useful
 * @param labels   what a 422 calls each field - the English document page
 *                 passes its own, so an error there is not half in Persian
 */
export function errorMessage(error: unknown, fallback = 'خطای غیرمنتظره',
                             labels: Record<string, string> = FIELD_LABELS): string {
  const detail = (error as { response?: { data?: { detail?: unknown } } })
    ?.response?.data?.detail

  // The normal case: this API raises its errors with a string detail.
  if (typeof detail === 'string' && detail.trim()) return detail

  // A 422 from FastAPI's own validation.
  if (Array.isArray(detail)) {
    const parts = detail
      .map(item => {
        const field = fieldOf(item as ValidationItem)
        const message = (item as ValidationItem)?.msg ?? ''
        if (!field) return message
        return `${labels[field] ?? field}: ${message}`
      })
      .filter(Boolean)
    if (parts.length) return parts.join(' · ')
  }

  // Anything else that happens to be an object — never returned as-is, because
  // that is the crash this module exists to prevent.
  // Arrays are excluded: a validation list that yielded nothing readable above
  // would otherwise reach the operator as "[]" or a wall of JSON.
  if (detail && typeof detail === 'object' && !Array.isArray(detail)) {
    try {
      return JSON.stringify(detail)
    } catch {
      return fallback
    }
  }

  const message = (error as { message?: unknown })?.message
  return typeof message === 'string' && message.trim() ? message : fallback
}
