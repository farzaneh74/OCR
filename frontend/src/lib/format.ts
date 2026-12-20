/**
 * Number and date formatting.
 *
 * Persian digits for the panel's own chrome - counts on the dashboard, the
 * pager, file sizes. Latin digits for anything that belongs to a drawing, and
 * for every number in the left-to-right document lists and on the (English)
 * document page: a drawing number is 34-04-01 wherever it appears, and a list
 * set left to right reads wrong with ۳ beside 34.
 */
export const fa = (n: number) => n.toLocaleString('fa-IR')

/**
 * A drawing number as the panel shows it: its groups run together, with no
 * dashes - "34-06-40-V-10-667" reads "340640V10667".
 *
 * Display only. The archive stores the number with its separators (it is the
 * documents' natural key, the graph's and object storage's too), the server's
 * searches match either form, and a corrected number typed without dashes is
 * regrouped by the server - so nothing but the shown text changes here.
 */
export const plainNumber = (value: string | null | undefined): string =>
  (value ?? '').replace(/[-‐-―−]/g, '')

/** Latin digits, grouped - for drawing content and the left-to-right views. */
export const num = (n: number) => n.toLocaleString('en-US')

/** Latin percentage, e.g. `94%` - for the English document page. */
export const numPercent = (n: number) => `${num(n)}%`

/** The Persian (Jalali) calendar written in Latin digits - for the
    left-to-right document lists, whose every other number is Latin. */
export const latinDate = (iso: string) =>
  new Date(iso).toLocaleDateString('fa-IR-u-nu-latn')

/** English date, e.g. `23 Sept 2026` - the document page is English. */
export const enDate = (iso: string) =>
  new Date(iso).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' })

/** English date and time - for the review log on the document page. */
export const enDateTime = (iso: string) =>
  new Date(iso).toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'short' })

/** Human-readable file size with Persian digits. */
export function faBytes(bytes: number) {
  const units = ['بایت', 'کیلوبایت', 'مگابایت', 'گیگابایت']
  let value = bytes
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit++
  }
  const rounded = unit === 0 ? Math.round(value) : Math.round(value * 10) / 10
  return `${fa(rounded)} ${units[unit]}`
}

/* ── Jalali dates and relative times, for the Persian chrome ──────────────── */
const asDate = (iso: string | Date) => (iso instanceof Date ? iso : new Date(iso))

/** «۲۶ آبان ۱۴۰۵» */
export const faDate = (iso: string | Date) =>
  asDate(iso).toLocaleDateString('fa-IR', { day: 'numeric', month: 'long', year: 'numeric' })

/** «دوشنبه، ۲۶ آبان ۱۴۰۵» - the workbench's date line. */
export const faLongDate = (iso: string | Date) =>
  asDate(iso).toLocaleDateString('fa-IR', {
    weekday: 'long', day: 'numeric', month: 'long', year: 'numeric',
  })

/** «مهر ۱۴۰۵» - when an account was made. */
export const faMonthYear = (iso: string | Date) =>
  asDate(iso).toLocaleDateString('fa-IR', { month: 'long', year: 'numeric' })

/** «۱۴:۵۱» */
export const faTime = (iso: string | Date) =>
  asDate(iso).toLocaleTimeString('fa-IR', { hour: '2-digit', minute: '2-digit', hour12: false })

/** «۲۰ آبان ۱۴۰۵، ۱۴:۵۱» */
export const faDateTime = (iso: string | Date) => `${faDate(iso)}، ${faTime(iso)}`

/** «همین الان», «۱۲ دقیقه پیش», «دیروز», «۳ روز پیش», «۲ هفته پیش», «۳ ماه پیش». */
export function faAgo(iso: string | Date, now: Date = new Date()): string {
  const seconds = Math.max(0, (now.getTime() - asDate(iso).getTime()) / 1000)
  if (seconds < 60) return 'همین الان'
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${fa(minutes)} دقیقه پیش`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${fa(hours)} ساعت پیش`
  const days = Math.floor(hours / 24)
  if (days === 1) return 'دیروز'
  if (days < 7) return `${fa(days)} روز پیش`
  if (days < 30) return `${fa(Math.floor(days / 7))} هفته پیش`
  if (days < 365) return `${fa(Math.floor(days / 30))} ماه پیش`
  return `${fa(Math.floor(days / 365))} سال پیش`
}

/** «now», «2 min», «1 h», «3 d» - the compact times in a left-to-right list. */
export function shortAgo(iso: string | Date, now: Date = new Date()): string {
  const seconds = Math.max(0, (now.getTime() - asDate(iso).getTime()) / 1000)
  if (seconds < 60) return 'now'
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min`
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} h`
  return `${Math.floor(seconds / 86400)} d`
}

/** «2 hours ago», «yesterday» - for the English document page. */
export function enAgo(iso: string | Date, now: Date = new Date()): string {
  const seconds = Math.max(0, (now.getTime() - asDate(iso).getTime()) / 1000)
  if (seconds < 60) return 'just now'
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes} min ago`
  const hours = Math.floor(minutes / 60)
  if (hours < 24) return `${hours} hour${hours === 1 ? '' : 's'} ago`
  const days = Math.floor(hours / 24)
  if (days === 1) return 'yesterday'
  return `${days} days ago`
}

/** A duration in seconds, Persian: «۳٫۵ ث», «۴ دقیقه», «۲ ساعت», «۹ روز». */
export function faDuration(seconds: number | null | undefined): string {
  if (seconds == null) return '—'
  if (seconds < 60) return `${fa(Math.round(seconds * 10) / 10)} ث`
  if (seconds < 3600) return `${fa(Math.round(seconds / 60))} دقیقه`
  if (seconds < 86400) return `${fa(Math.round(seconds / 3600))} ساعت`
  return `${fa(Math.round(seconds / 86400))} روز`
}

/** Milliseconds, Latin: «916 ms», «18.2 s», «2.1 min». */
export function msLabel(ms: number | null | undefined): string {
  if (ms == null) return '—'
  if (ms < 1000) return `${Math.round(ms)} ms`
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`
  return `${(ms / 60_000).toFixed(1)} min`
}

/** Persian percentage of a 0–100 value: «۸۴٪». */
export const faPercent = (value: number | null | undefined, digits = 0) =>
  value == null ? '—'
    : `${value.toLocaleString('fa-IR', { maximumFractionDigits: digits })}٪`

/** «3.1k», «12.4M» - token counts and the like. */
export function compact(n: number | null | undefined): string {
  if (n == null) return '—'
  if (Math.abs(n) >= 1e6) return `${(n / 1e6).toFixed(1)}M`
  if (Math.abs(n) >= 1e3) return `${(n / 1e3).toFixed(1)}k`
  return String(Math.round(n))
}

/** Bytes, Latin: «6.1 GB». */
export function bytesLabel(bytes: number | null | undefined): string {
  if (bytes == null) return '—'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let value = bytes
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) { value /= 1024; unit++ }
  return `${unit === 0 ? Math.round(value) : value.toFixed(value >= 10 ? 0 : 1)} ${units[unit]}`
}
