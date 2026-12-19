import { useAuthStore } from '../store/auth'
import type {
  DocumentDetail, RevisionDetail, RevisionWarning, User, UserRole, WarningReview,
} from '../types'

export function signIn(role: UserRole) {
  const user: User = {
    id: 1, username: `${role}_user`, full_name: null, email: null, role,
    is_active: true, created_at: '2026-01-01T00:00:00Z', updated_at: '2026-01-01T00:00:00Z',
  }
  useAuthStore.setState({ token: 't', user })
}

export function makeWarning(overrides: Partial<RevisionWarning> = {}): RevisionWarning {
  return {
    id: 'w-sheet', code: 'refine_sheet_number_filled', severity: 'warning',
    message: "the title block carried no sheet number, so the final pass read it from the sheet's text: '032'",
    params: { sheet_number: '032' }, status: 'open',
    ...overrides,
  }
}

export const SHEET_WARNING = makeWarning()
export const ITEM_WARNING = makeWarning({
  id: 'w-items', code: 'item_number_off_format', message: 'item number(s) ... NOTES',
  params: { items: ['NOTES'] },
})
export const VLM_INFO = makeWarning({
  id: 'i-vlm', code: 'title_block_vlm_fallback', severity: 'info',
  message: 'title block was read by the VLM fallback after OCR failed: 500', params: {},
})

export function makeReview(overrides: Partial<WarningReview> = {}): WarningReview {
  return {
    id: 1, warning_id: 'w-sheet', warning_code: 'refine_sheet_number_filled',
    warning_message: 'filled 032', action: 'confirmed', user_id: 7, username: 'operator1',
    user_full_name: 'اپراتور یک', note: null, created_at: '2026-09-16T08:30:00Z', current: true,
    ...overrides,
  }
}

export function makeRevision(overrides: Partial<RevisionDetail> = {}): RevisionDetail {
  return {
    uuid: 'rev-1', revision_code: 'A', is_latest: true, status: 'ready', is_edited: false,
    source_filename: 'sheet.png', created_at: '2026-09-01T00:00:00Z', updated_at: '2026-09-01T00:00:00Z',
    document_uuid: 'doc-1', document_number: '34-04-01-M-U4-501-032',
    title_block: {
      drawing_number: '34-04-01-M-U4-501-032', drawing_number_core: '34-04-01-M-U4-501',
      sheet_number: '032', revision: 'A', size: 'A1', scale: '1:50',
      description: 'PIPING LAYOUT SHEET 32 OF 33', contractor: 'ITALIMPIANTI', issue: 'AS BUILT',
      item_number: ['02.M.02'],
    },
    text_structured: { bill_of_material: [], revision_list: [], reference_dwg: [], other_texts: [] },
    warnings: [SHEET_WARNING, ITEM_WARNING, VLM_INFO],
    open_warning_count: 2,
    warning_log: [],
    dirty_reason: null, dirty_detail: null, error_message: null,
    image_width: null, image_height: null, rotated_degrees_cw: null, duration_seconds: null,
    image_url: null,
    ...overrides,
  }
}

export function makeDocument(latest: RevisionDetail = makeRevision()): DocumentDetail {
  return {
    uuid: 'doc-1', full_number: '34-04-01-M-U4-501-032', sheet_number: '032',
    description: 'PIPING LAYOUT SHEET 32 OF 33', size: 'A1', scale: '1:50',
    latest_revision_code: 'A', revision_count: 1, reference_count: 0,
    updated_at: '2026-09-01T00:00:00Z', warning_count: latest.open_warning_count,
    drawing_number_core: '34-04-01-M-U4-501', contractor: 'ITALIMPIANTI',
    item_numbers: ['02.M.02'], tree_path: [],
    revisions: [{
      uuid: latest.uuid, revision_code: 'A', is_latest: true, status: 'ready', is_edited: false,
      source_filename: 'sheet.png', created_at: '2026-09-01T00:00:00Z',
    }],
    latest, created_at: '2026-09-01T00:00:00Z',
  }
}
