import type { ActivityEntry } from '../types'
import { fa, plainNumber } from './format'

/* ═══════════════════════════════════════════════════════════════════════════
   One line of the activity feed, in Persian: who, what they did, and to which
   sheet. Shared by the workbench (everybody's) and the profile (your own).
   ═══════════════════════════════════════════════════════════════════════════ */

export const FIELD_LABELS_FA: Record<string, string> = {
  drawing_number: 'شماره نقشه',
  sheet_number: 'شماره برگه',
  revision: 'بازنگری',
  size: 'اندازه',
  scale: 'مقیاس',
  description: 'عنوان',
  contractor: 'پیمانکار',
  issue: 'وضعیت صدور',
  item_number: 'شماره قطعه',
  revision_list: 'فهرست بازنگری',
  bill_of_material: 'فهرست مواد',
  bill_of_material_columns: 'ستون‌های فهرست مواد',
  reference_dwg: 'نقشه‌های مرجع',
  other_texts: 'متن‌های دیگر',
}

const EDIT_VERBS: Record<string, string> = {
  reset: 'خروجی اصلی را بازگرداند در',
  reject: 'یک تغییر را رد کرد در',
  unreject: 'تغییر ردشده را برگرداند در',
  reprocess: 'برگه را دوباره پردازش کرد:',
  delete: 'یک بازنگری را حذف کرد از',
}

const REVIEW_VERBS: Record<string, string> = {
  confirmed: 'هشدار را تأیید کرد در',
  rejected: 'هشدار را رد کرد در',
  corrected: 'هشدار را اصلاح‌شده علامت زد در',
  reopened: 'هشدار را دوباره باز کرد در',
}

export interface ActivityLine {
  who: string
  text: string
  /** The sheet, set apart because it is Latin and a link. A drawing number
      reads without its dashes, like everywhere else in the panel. */
  target: string | null
}

export function describeActivity(entry: ActivityEntry, { self = false } = {}): ActivityLine {
  const who = self ? '' : (entry.user_full_name || entry.username || 'کاربر حذف‌شده')
  if (entry.kind === 'ingest') {
    const n = fa(entry.count ?? 0)
    const text = entry.action === 'upload'
      ? `${n} برگه آپلود کرد`
      : entry.action === 'excel'
        ? `${n} برگه از فهرست Excel وارد کرد:`
        : `${n} برگه از پوشه وارد کرد:`
    return { who, text, target: entry.label || null }
  }
  if (entry.kind === 'review') {
    return { who, text: REVIEW_VERBS[entry.action] ?? 'هشداری را بررسی کرد در', target: plainNumber(entry.document_number) || null }
  }
  if (entry.action === 'edit') {
    const fields = entry.fields.map(f => FIELD_LABELS_FA[f] ?? f).filter((f, i, a) => a.indexOf(f) === i)
    const what = fields.length === 0 ? 'برگه' : fields.length > 2
      ? `${fields.slice(0, 2).join(' و ')} و …`
      : fields.join(' و ')
    return { who, text: `${what} را اصلاح کرد در`, target: plainNumber(entry.document_number) || null }
  }
  return { who, text: EDIT_VERBS[entry.action] ?? 'برگه را تغییر داد:', target: plainNumber(entry.document_number) || null }
}

/** «صبح بخیر» by the hour. */
export function greeting(now: Date = new Date()): string {
  const h = now.getHours()
  if (h >= 4 && h < 12) return 'صبح بخیر'
  if (h >= 12 && h < 16) return 'ظهر بخیر'
  if (h >= 16 && h < 20) return 'عصر بخیر'
  return 'شب بخیر'
}
