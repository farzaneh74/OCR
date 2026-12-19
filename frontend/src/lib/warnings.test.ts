import { describe, expect, it } from 'vitest'
import {
  ACTION_LABELS, WARNING_CODES, warningLabel, warningSection, warningTitle,
} from './warnings'

describe('warningTitle', () => {
  it('fills the params into the text', () => {
    expect(warningTitle({ code: 'refine_revision_filled', params: { revision: 'B' }, message: '' }))
      .toContain('"B"')
    expect(warningTitle({ code: 'item_number_off_format', params: { items: ['NOTES', '02'] }, message: '' }))
      .toContain('NOTES, 02')
  })

  it('names both sides of a contractor substitution', () => {
    const title = warningTitle({
      code: 'contractor_canonicalized', message: '',
      params: { from: 'ITALIMPIANTIC', to: 'ITALIMPIANTI' },
    })
    expect(title).toContain('ITALIMPIANTIC')
    expect(title).toContain('ITALIMPIANTI')
  })

  it('lists every item number the repair rewrote', () => {
    expect(warningTitle({
      code: 'item_number_repaired', message: '',
      params: { repairs: ['02V02 -> 02.V.02', 'KSAB12 -> KS-AB12'] },
    })).toContain('02V02 -> 02.V.02, KSAB12 -> KS-AB12')
  })

  it('counts corrected references in Latin digits', () => {
    const title = warningTitle({
      code: 'refine_references_corrected', message: '',
      params: { changes: [{}, {}, {}] },
    })
    expect(title).toContain('3 row(s)')
  })

  it("falls back to the pipeline's own text for a code it does not know", () => {
    expect(warningTitle({ code: 'something_new', params: {}, message: 'raw english' }))
      .toBe('raw english')
  })

  it('survives params that are missing', () => {
    expect(() => warningTitle({ code: 'refine_items_added', params: {}, message: '' })).not.toThrow()
  })
})

describe('the code list', () => {
  it('covers every code the backend writes', () => {
    // The Python suite checks this same list against app/pipeline/warnings.py;
    // this pins the ones the review flow depends on.
    for (const code of [
      'refine_revision_filled', 'refine_sheet_number_filled', 'refine_references_corrected',
      'refine_items_added', 'refine_bom_corrected', 'title_block_invalid',
      'item_number_off_format', 'reference_invalid', 'revision_list_code_invalid',
      'item_number_repaired', 'contractor_canonicalized',
    ]) {
      expect(WARNING_CODES).toContain(code)
    }
  })
})

describe('warningSection', () => {
  it.each([
    ['refine_sheet_number_filled', 'metadata'],
    ['reference_invalid', 'references'],
    ['refine_bom_corrected', 'materials'],
    ['revision_list_code_invalid', 'revisions'],
    ['unknown', 'metadata'],
  ])('%s is fixed in %s', (code, section) => {
    expect(warningSection(code)).toBe(section)
  })
})

describe('the log', () => {
  it('names a warning by its code, even after it is gone from the sheet', () => {
    expect(warningLabel('reference_invalid', 'english')).toBe('Unmatched reference')
    expect(warningLabel('something_new', 'english')).toBe('english')
  })

  it('has a label for every action', () => {
    expect(Object.keys(ACTION_LABELS).sort()).toEqual(['confirmed', 'corrected', 'rejected', 'reopened'])
  })
})
