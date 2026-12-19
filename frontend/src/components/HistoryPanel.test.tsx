import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import HistoryPanel from './HistoryPanel'
import { describeValue, mergeHistory } from '@/lib/history'
import { makeReview } from '../test/fixtures'
import type { RevisionEdit } from '../types'

function makeEdit(overrides: Partial<RevisionEdit> = {}): RevisionEdit {
  return {
    id: 1, action: 'edit', warning_id: null, warning_code: null,
    changes: [{ field: 'scale', before: '1:50', after: '1:100' }],
    user_id: 7, username: 'operator1', user_full_name: 'اپراتور یک', note: null,
    created_at: '2026-09-16T09:00:00Z',
    ...overrides,
  }
}

async function open() {
  await userEvent.click(screen.getByRole('button', { name: /History/ }))
  return within(screen.getByRole('list', { name: 'History' }))
}

describe('the history', () => {
  it('renders nothing when nobody has touched the sheet', () => {
    const { container } = render(<HistoryPanel reviews={[]} edits={[]} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('lists edits and reviews together, newest first', async () => {
    render(<HistoryPanel
      reviews={[makeReview({ id: 1, action: 'confirmed', created_at: '2026-09-16T08:30:00Z' })]}
      edits={[makeEdit({ created_at: '2026-09-16T09:00:00Z', username: 'boss', user_full_name: null })]}
    />)

    const entries = (await open()).getAllByRole('listitem')
    expect(entries[0]).toHaveTextContent('boss edited: Scale')
    expect(entries[1]).toHaveTextContent('اپراتور یک confirmed — Sheet number filled by the final model')
  })

  it('an edit shows each field before and after', async () => {
    render(<HistoryPanel reviews={[]} edits={[makeEdit({
      changes: [
        { field: 'drawing_number', before: '34-04-01-M-U4-5O1', after: '34-04-01-M-U4-501' },
        { field: 'bill_of_material', before: [{ A: '1' }], after: [{ A: '1' }, { A: '2' }] },
      ],
    })]} />)

    const list = await open()
    await userEvent.click(list.getByRole('button', { name: 'Changes' }))

    expect(screen.getByText(/Drawing number:/).closest('li')).toHaveTextContent(
      'Drawing number: before: 34-04-01-M-U4-5O1 → , after: 34-04-01-M-U4-501')
    expect(screen.getByText(/Bill of material:/).closest('li')).toHaveTextContent(
      'Bill of material: before: 1 row → , after: 2 rows')
  })

  it('a rejection names the warning whose change it took back', async () => {
    render(<HistoryPanel reviews={[]} edits={[makeEdit({
      action: 'reject', warning_id: 'w1', warning_code: 'contractor_canonicalized',
      changes: [{ field: 'contractor', before: 'italimpianti', after: 'italimpianti genova' }],
      note: 'a different firm',
    })]} />)

    const [entry] = (await open()).getAllByRole('listitem')
    expect(entry).toHaveTextContent('rejected a change')
    expect(entry).toHaveTextContent('a different firm')
  })

  it('marks review entries about a previous run of the sheet', async () => {
    render(<HistoryPanel reviews={[makeReview({ current: false })]} edits={[]} />)

    await open()

    expect(screen.getByText(/from an earlier processing of this sheet/)).toBeInTheDocument()
  })

  it('names a deleted user as such rather than leaving a blank', async () => {
    render(<HistoryPanel reviews={[]} edits={[makeEdit({ username: null, user_full_name: null })]} />)

    await open()

    expect(screen.getByText('Deleted user')).toBeInTheDocument()
  })
})

describe('mergeHistory', () => {
  it('puts an edit before the warnings it closed in the same moment', () => {
    const at = '2026-09-16T09:00:00Z'
    const merged = mergeHistory(
      [makeReview({ id: 5, action: 'corrected', created_at: at })],
      [makeEdit({ id: 3, created_at: at })])

    expect(merged.map(e => e.kind)).toEqual(['edit', 'review'])
  })
})

describe('describeValue', () => {
  it.each([
    [null, '—'],
    ['', '—'],
    ['1:50', '1:50'],
    [['02.M.02', '02.M.07'], '02.M.02, 02.M.07'],
    [[{ A: 1 }], '1 row'],
    [[], '—'],
    [[3, 4], '3, 4'],
  ])('%j reads as %s', (value, text) => {
    expect(describeValue(value)).toBe(text)
  })

  it('a table whose row count did not change says its cells did', () => {
    expect(describeValue([{ A: 1 }], [{ A: 2 }])).toBe('1 row (cells changed)')
  })

  it('free text blocks keep their breaks', () => {
    expect(describeValue(['NOTES\n1. A', 'B'])).toBe('NOTES\n1. A\n\nB')
  })
})
