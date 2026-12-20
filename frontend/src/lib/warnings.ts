import type { RevisionWarning, WarningReviewAction } from '../types'
import { num, plainNumber } from './format'

/* ═══════════════════════════════════════════════════════════════════════════
   What each warning code means, in English.

   Warnings are shown on the document page, and that page is English: the
   drawings are, the extracted tables are, and a Persian sentence around a Latin
   drawing number was the bidi tangle the page used to be. The API sends a code
   and its params; the `message` is the pipeline's own wording, kept for the log
   and for superadmins. Every code the backend can write is listed here — a
   parity test in the Python suite reads this file and fails when
   app/pipeline/warnings.py grows a code nobody wrote a title for.
   ═══════════════════════════════════════════════════════════════════════════ */

type Params = Record<string, unknown>

const list = (value: unknown): string =>
  Array.isArray(value) ? value.map(String).join(', ') : String(value ?? '')

/* Drawing numbers in a message read the way they do everywhere else in the
   panel: without their dashes. */
const dn = (value: unknown): string => plainNumber(String(value ?? ''))
const numbers = (value: unknown): string =>
  Array.isArray(value) ? value.map(dn).join(', ') : dn(value)

const count = (value: unknown): string => num(Array.isArray(value) ? value.length : 0)

const rows = (p: Params): string =>
  typeof p.before_rows === 'number' && typeof p.after_rows === 'number'
    ? ` (${num(p.before_rows)} → ${num(p.after_rows)} rows)` : ''

const TITLES: Record<string, (p: Params) => string> = {
  // ── A key field could not be read (needs review) ──────────────────────────
  key_field_missing: p =>
    `Key field(s) not found and left for you to check: ${list(p.fields)}`,

  // ── The final correction pass changed the sheet ──────────────────────────
  refine_references_corrected: p =>
    `The final model corrected the reference list (${count(p.changes)} row(s))`,
  refine_items_added: p =>
    `The final model found item numbers the earlier passes missed: ${list(p.added)}`,
  refine_bom_corrected: p =>
    `The final model corrected the bill of material${rows(p)}: ${list(p.after_headers)}`,
  refine_revision_list_corrected: p =>
    `The final model corrected the revision list${rows(p)}`,
  // No longer written: kept so warnings on older sheets still read properly.
  refine_revision_filled: p =>
    `The revision box was empty and the final model filled it with "${p.revision}"`,
  refine_sheet_number_filled: p =>
    `The title block had no sheet number and the final model read "${p.sheet_number}" from the drawing's text`,

  // ── A deterministic repair rewrote a value ───────────────────────────────
  item_number_repaired: p =>
    `Item number(s) rewritten into the standard format: ${list(p.repairs)}`,
  contractor_canonicalized: p =>
    `Contractor "${p.from}" was stored as the archive's spelling "${p.to}"`,

  // ── A rule the output still fails ────────────────────────────────────────
  title_block_invalid: () =>
    'The title block still breaks a rule after every retry',
  item_number_off_format: p =>
    `Item number(s) in neither known format, kept as read: ${list(p.items)}`,
  reference_invalid: p =>
    `Reference(s) that could not be matched to the numbering standard: ${numbers(p.references)}`,
  revision_list_code_invalid: p =>
    `Revision list code(s) that are not revision codes, left blank: ${list(p.codes)}`,
  title_block_fields_illegible: p =>
    `Printed but not legible, so left for you to fill in: ${list(p.fields)}`
    + (p.contractor ? ` (contractor given as the closest known firm, "${p.contractor}")` : ''),
  conflicting_title_blocks: () =>
    'Two title blocks were detected that do not overlap; the larger one was read',
  filename_mismatch: p =>
    `The file name names drawing ${dn(p.filename_number)}, but the title block reads ${dn(p.read_number)}`,
  drawing_number_off_standard: p =>
    `The drawing number ${dn(p.number)} does not follow the numbering standard; it was filed by its own groups, exactly as printed`,
  revision_conflict: p =>
    `Another sheet already holds revision ${p.revision || '—'} of ${dn(p.document)} with different content; this sheet was filed separately as ${dn(p.filed_as)}`,

  // ── Info: the pipeline's own run ─────────────────────────────────────────
  title_block_vlm_fallback: () => 'Title block OCR failed; it was read by the VLM instead',
  text_region_vlm_fallback: p => `Text region ${p.region ?? ''} OCR failed; it was read by the VLM instead`,
  neighbour_region_ocr_failed: p => `OCR of the band beside the title block (${p.region ?? ''}) failed`,
  text_region_ocr_failed: p => `Text region ${p.region ?? ''} OCR failed`,
  text_structuring_failed: () => 'Text structuring failed; this sheet\'s tables may be empty',
  refine_failed: () => 'The final correction pass failed; the first extraction stands unchanged',
  title_recovered_from_body: p => `The title block had no title; it was read from the drawing body: "${p.title}"`,
  title_missing: () => 'The title block had no title, and none was found on the drawing body',
  self_reference_removed: p => `The sheet listed itself among its references; removed: ${numbers(p.references)}`,
  title_block_ocr_failed: () => 'Title block OCR read nothing; the title block was read from its image',
  sideways_text_read: p =>
    `Sideways text (${p.region ?? ''}) was read turned ${p.direction === 'cw' ? 'clockwise' : 'counter-clockwise'}`
    + (Array.isArray(p.items) && p.items.length ? `; item numbers: ${list(p.items)}` : ''),
  refine_texts_corrected: p =>
    `The final model corrected the spelling of ${count(p.changes)} note(s)`,
  // No longer written - see refine_revision_filled.
  revision_from_revision_table: p =>
    `The revision box was empty and "${p.revision}" was taken from the revision list`,
}

export const WARNING_CODES = Object.keys(TITLES)

/** An English one-liner for a warning, falling back to the pipeline's own text
    for a code this build does not know. */
export function warningTitle(warning: Pick<RevisionWarning, 'code' | 'params' | 'message'>): string {
  const title = TITLES[warning.code]
  return title ? title(warning.params ?? {}) : warning.message
}

/* A short name per code for the review log, where the warning itself may be
   gone (the sheet was reprocessed) and only its code and text were kept. */
const LABELS: Record<string, string> = {
  key_field_missing: 'Key field not found',
  refine_revision_filled: 'Revision filled by the final model',
  refine_sheet_number_filled: 'Sheet number filled by the final model',
  refine_references_corrected: 'References corrected by the final model',
  refine_items_added: 'Item numbers added by the final model',
  refine_bom_corrected: 'Bill of material corrected by the final model',
  refine_revision_list_corrected: 'Revision list corrected by the final model',
  item_number_repaired: 'Item number format repaired',
  contractor_canonicalized: 'Contractor spelling unified',
  title_block_invalid: 'Title block breaks a rule',
  item_number_off_format: 'Item number in an unknown format',
  reference_invalid: 'Unmatched reference',
  revision_list_code_invalid: 'Invalid revision list code',
  title_block_fields_illegible: 'Illegible title block field',
  conflicting_title_blocks: 'Conflicting title blocks',
  filename_mismatch: 'File name names another drawing',
  drawing_number_off_standard: 'Drawing number off the standard',
  revision_conflict: 'Revision held by another sheet',
  title_recovered_from_body: 'Title read from the drawing body',
}

export function warningLabel(code: string, message?: string | null): string {
  return LABELS[code] ?? message ?? code
}

/** Which section of the document page a warning is about, so "Show on page"
    can take the operator straight there. */
const SECTION: Record<string, string> = {
  key_field_missing: 'metadata',
  refine_revision_filled: 'metadata',
  refine_sheet_number_filled: 'metadata',
  refine_items_added: 'metadata',
  item_number_repaired: 'metadata',
  contractor_canonicalized: 'metadata',
  title_block_invalid: 'metadata',
  item_number_off_format: 'metadata',
  title_block_fields_illegible: 'metadata',
  conflicting_title_blocks: 'drawing',
  filename_mismatch: 'metadata',
  drawing_number_off_standard: 'metadata',
  revision_conflict: 'metadata',
  title_recovered_from_body: 'metadata',
  refine_references_corrected: 'references',
  reference_invalid: 'references',
  refine_bom_corrected: 'materials',
  refine_revision_list_corrected: 'revisions',
  revision_list_code_invalid: 'revisions',
}

export const warningSection = (code: string): string => SECTION[code] ?? 'metadata'

export const ACTION_LABELS: Record<WarningReviewAction, string> = {
  confirmed: 'confirmed',
  corrected: 'corrected and confirmed',
  rejected: 'rejected',
  reopened: 'reopened',
}

export const STATUS_LABELS: Record<RevisionWarning['status'], string> = {
  open: 'Awaiting review',
  confirmed: 'Confirmed',
  corrected: 'Corrected and confirmed',
  rejected: 'Rejected — the change was taken back',
}
