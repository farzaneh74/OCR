import { num } from '@/lib/format'
import type { RevisionEdit, WarningReview } from '../types'

/* ═══════════════════════════════════════════════════════════════════════════
   The document page's fields by name, and the two logs read as one history.
   Kept out of the components so the page's error messages can name a field
   the way the History panel does.
   ═══════════════════════════════════════════════════════════════════════════ */

/** A document field as the (English) document page labels it. */
export const DOCUMENT_FIELD_LABELS: Record<string, string> = {
  drawing_number: 'Drawing number',
  sheet_number: 'Sheet number',
  revision: 'Revision',
  description: 'Title',
  contractor: 'Contractor',
  size: 'Size',
  scale: 'Scale',
  issue: 'Issue',
  item_number: 'Item numbers',
  bill_of_material: 'Bill of material',
  bill_of_material_columns: 'Bill of material columns',
  revision_list: 'Revision list',
  reference_dwg: 'Reference drawings',
  other_texts: 'Other texts',
}

export type HistoryEntry =
  | { kind: 'edit'; at: string; key: string; edit: RevisionEdit }
  | { kind: 'review'; at: string; key: string; review: WarningReview }

/** Newest first. An edit and the warnings it closed share a timestamp; the
    edit is listed first, so it reads as the cause. */
export function mergeHistory(reviews: WarningReview[], edits: RevisionEdit[]): HistoryEntry[] {
  const entries: HistoryEntry[] = [
    ...edits.map(edit => ({ kind: 'edit' as const, at: edit.created_at, key: `e${edit.id}`, edit })),
    ...reviews.map(review => ({ kind: 'review' as const, at: review.created_at, key: `r${review.id}`, review })),
  ]
  return entries.sort((a, b) => {
    const byTime = Date.parse(b.at) - Date.parse(a.at)
    if (byTime) return byTime
    if (a.kind !== b.kind) return a.kind === 'edit' ? -1 : 1
    return 0
  })
}

const rows = (n: number) => `${num(n)} row${n === 1 ? '' : 's'}`

/** A value as one line. A list of words is its items; a table is its rows,
    and a table whose row count did not change says its cells did. */
export function describeValue(value: unknown, other?: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  if (Array.isArray(value)) {
    if (!value.length) return '—'
    if (value.every(v => typeof v === 'string' || typeof v === 'number')) {
      return value.join(value.some(v => String(v).includes('\n')) ? '\n\n' : ', ')
    }
    const same = Array.isArray(other) && other.length === value.length
    return same ? `${rows(value.length)} (cells changed)` : rows(value.length)
  }
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}
