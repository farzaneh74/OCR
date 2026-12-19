import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { describe, expect, it } from 'vitest'
import EditableTable, { type Column } from './EditableTable'
import { Providers } from '../test/render'

type Row = Record<string, unknown>

const COLUMNS: Column[] = [
  { key: 'drawing_number', label: 'Drawing number', mono: true },
  { key: 'description', label: 'Description' },
]

/** A stateful host, so edits round-trip the way DocumentPage wires them. */
function Host({ initialRows, initialColumns = COLUMNS, editing = true, columnsEditable = false,
               rowWarning, spy }: {
  initialRows: Row[]; initialColumns?: Column[]; editing?: boolean; columnsEditable?: boolean
  rowWarning?: (row: Row) => string | null
  spy?: (state: { rows: Row[]; columns: Column[] }) => void
}) {
  const [rows, setRows] = useState(initialRows)
  const [columns, setColumns] = useState(initialColumns)
  spy?.({ rows, columns })
  return (
    <EditableTable columns={columns} rows={rows} editing={editing} onChange={setRows}
      columnsEditable={columnsEditable} onColumnsChange={setColumns} rowWarning={rowWarning} />
  )
}

function renderHost(props: Parameters<typeof Host>[0]) {
  let latest = { rows: props.initialRows, columns: props.initialColumns ?? COLUMNS }
  render(<Providers><Host {...props} spy={s => { latest = s }} /></Providers>)
  return () => latest
}

describe('reading', () => {
  it('shows the empty text instead of an empty table', () => {
    render(<EditableTable columns={COLUMNS} rows={[]} editing={false} onChange={() => {}}
      emptyText="No reference list was found" />)
    expect(screen.getByText('No reference list was found')).toBeInTheDocument()
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
  })

  it('renders a missing value as a dash, not "undefined"', () => {
    render(<EditableTable columns={COLUMNS} rows={[{ drawing_number: '34-04' }]}
      editing={false} onChange={() => {}} />)
    expect(screen.getByText('—')).toBeInTheDocument()
    expect(screen.queryByText('undefined')).not.toBeInTheDocument()
  })

  it('every cell takes its direction from its own text, inside the left to right page', () => {
    render(<EditableTable columns={COLUMNS} rows={[{ drawing_number: '34-04-01', description: 'شرح' }]}
      editing={false} onChange={() => {}} />)
    expect(screen.getByText('34-04-01').closest('td')).toHaveAttribute('dir', 'auto')
    expect(screen.getByText('شرح').closest('td')).toHaveAttribute('dir', 'auto')
  })

  it('a row warning shows under the first column only', () => {
    render(<EditableTable columns={COLUMNS} editing={false} onChange={() => {}}
      rows={[{ drawing_number: 'BAD', description: 'x', drawing_number_status: 'invalid' },
             { drawing_number: 'GOOD', description: 'y' }]}
      rowWarning={row => row.drawing_number_status === 'invalid' ? 'Does not match' : null} />)

    const note = screen.getByText('Does not match')
    expect(note).toHaveAttribute('dir', 'ltr')
    expect(note.closest('td')).toHaveTextContent('BAD')
    expect(screen.getAllByText('Does not match')).toHaveLength(1)
  })

  it('offers no editing controls while reading', () => {
    render(<Providers><EditableTable columns={COLUMNS} rows={[{ description: 'x' }]}
      editing={false} onChange={() => {}} columnsEditable onColumnsChange={() => {}} /></Providers>)
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument()
  })
})

describe('editing rows', () => {
  it('typing into a cell changes that cell only', async () => {
    const state = renderHost({ initialRows: [
      { drawing_number: 'A', description: 'one' }, { drawing_number: 'B', description: 'two' },
    ] })

    const cell = screen.getAllByRole('textbox')[3]
    await userEvent.clear(cell)
    await userEvent.type(cell, 'دو')

    expect(state().rows).toEqual([
      { drawing_number: 'A', description: 'one' }, { drawing_number: 'B', description: 'دو' },
    ])
  })

  it('keeps keys the table does not show, such as the validation status', async () => {
    const state = renderHost({ initialRows: [
      { drawing_number: 'A', description: 'x', drawing_number_status: 'invalid' },
    ] })

    await userEvent.type(screen.getAllByRole('textbox')[1], '!')

    expect(state().rows[0]).toMatchObject({ drawing_number_status: 'invalid', description: 'x!' })
  })

  it('a new row has every column, blank', async () => {
    const state = renderHost({ initialRows: [] })

    await userEvent.click(screen.getByRole('button', { name: /Add row/ }))

    expect(state().rows).toEqual([{ drawing_number: '', description: '' }])
  })

  it('removes exactly the row asked for', async () => {
    const state = renderHost({ initialRows: [
      { drawing_number: 'A' }, { drawing_number: 'B' }, { drawing_number: 'C' },
    ] })

    await userEvent.click(screen.getAllByRole('button', { name: 'Delete row' })[1])

    expect(state().rows.map(r => r.drawing_number)).toEqual(['A', 'C'])
  })

  it('after removing a row, the inputs show the rows that remain', async () => {
    renderHost({ initialRows: [{ drawing_number: 'A' }, { drawing_number: 'B' }] })

    await userEvent.click(screen.getAllByRole('button', { name: 'Delete row' })[0])

    expect(screen.getAllByRole('textbox')[0]).toHaveValue('B')
  })

  it('an empty table in edit mode still says it is empty and offers a row', () => {
    render(<Providers><EditableTable columns={COLUMNS} rows={[]} editing onChange={() => {}}
      emptyText="Empty" /></Providers>)
    expect(screen.getByText('Empty')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Add row/ })).toBeInTheDocument()
  })

  it('offers no column tools on a fixed-shape table', () => {
    renderHost({ initialRows: [{ drawing_number: 'A' }] })
    expect(screen.queryByRole('button', { name: 'Add column' })).not.toBeInTheDocument()
  })
})

describe('editing the columns of a bill of material', () => {
  const BOM: Column[] = [{ key: 'ITEM', label: 'ITEM NO' }, { key: 'OTY', label: 'OTY' }]
  const bom = (extra = {}) => ({
    initialRows: [{ ITEM: '1', OTY: '24' }, { ITEM: '2', OTY: '6' }],
    initialColumns: BOM, columnsEditable: true, ...extra,
  })

  async function openMenu(label: string) {
    await userEvent.click(screen.getByRole('button', { name: new RegExp(`^${label}`) }))
  }

  it('adding a column adds its key to every row and asks for a name', async () => {
    const state = renderHost(bom())

    await userEvent.click(screen.getAllByRole('button', { name: 'Add column' })[0])

    expect(state().columns.map(c => c.key)).toEqual(['ITEM', 'OTY', 'column'])
    expect(state().rows.every(r => r.column === '')).toBe(true)
    expect(screen.getByPlaceholderText('Column')).toHaveFocus()
  })

  it('two new columns get distinct keys', async () => {
    const state = renderHost(bom())

    await userEvent.click(screen.getAllByRole('button', { name: 'Add column' })[0])
    await userEvent.keyboard('{Escape}')
    await userEvent.click(screen.getAllByRole('button', { name: 'Add column' })[0])

    const keys = state().columns.map(c => c.key)
    expect(new Set(keys).size).toBe(keys.length)
  })

  it('renaming a column moves every value to the new key', async () => {
    const state = renderHost(bom())

    await openMenu('OTY')
    await userEvent.click(await screen.findByRole('menuitem', { name: /Rename column/ }))
    const input = screen.getByDisplayValue('OTY')
    await userEvent.clear(input)
    await userEvent.type(input, 'QTY{Enter}')

    expect(state().columns.map(c => c.key)).toEqual(['ITEM', 'QTY'])
    expect(state().rows).toEqual([{ ITEM: '1', QTY: '24' }, { ITEM: '2', QTY: '6' }])
  })

  it('renaming to a name another column already has does not merge them', async () => {
    const state = renderHost(bom())

    await openMenu('OTY')
    await userEvent.click(await screen.findByRole('menuitem', { name: /Rename column/ }))
    const input = screen.getByDisplayValue('OTY')
    await userEvent.clear(input)
    await userEvent.type(input, 'ITEM{Enter}')

    expect(state().rows).toEqual([{ ITEM: '1', OTY: '24' }, { ITEM: '2', OTY: '6' }])
  })

  it('Escape abandons a rename', async () => {
    const state = renderHost(bom())

    await openMenu('OTY')
    await userEvent.click(await screen.findByRole('menuitem', { name: /Rename column/ }))
    await userEvent.type(screen.getByDisplayValue('OTY'), 'XX{Escape}')

    expect(state().columns.map(c => c.label)).toEqual(['ITEM NO', 'OTY'])
  })

  it('a blank name leaves the column as it was', async () => {
    const state = renderHost(bom())

    await openMenu('OTY')
    await userEvent.click(await screen.findByRole('menuitem', { name: /Rename column/ }))
    await userEvent.clear(screen.getByDisplayValue('OTY'))
    await userEvent.keyboard('{Enter}')

    expect(state().columns.map(c => c.key)).toEqual(['ITEM', 'OTY'])
    expect(state().rows[0]).toEqual({ ITEM: '1', OTY: '24' })
  })

  it('moves a column, and cannot move the first one further', async () => {
    const state = renderHost(bom())

    await openMenu('OTY')
    await userEvent.click(await screen.findByRole('menuitem', { name: /Move left/ }))
    expect(state().columns.map(c => c.key)).toEqual(['OTY', 'ITEM'])

    await openMenu('OTY')
    expect(await screen.findByRole('menuitem', { name: /Move left/ }))
      .toHaveAttribute('data-disabled')
  })

  it('removing a column removes its values from every row', async () => {
    const state = renderHost(bom())

    await openMenu('OTY')
    await userEvent.click(await screen.findByRole('menuitem', { name: /Delete column/ }))

    expect(state().columns.map(c => c.key)).toEqual(['ITEM'])
    expect(state().rows).toEqual([{ ITEM: '1' }, { ITEM: '2' }])
  })

  it('the last column cannot be removed', async () => {
    renderHost(bom({ initialColumns: [{ key: 'ITEM', label: 'ITEM NO' }] }))

    await openMenu('ITEM NO')

    expect(await screen.findByRole('menuitem', { name: /Delete column/ })).toHaveAttribute('data-disabled')
  })

  it('column headers are the menu triggers, one per column', () => {
    renderHost(bom())
    const row = screen.getAllByRole('row')[0]
    expect(within(row).getAllByRole('button', { name: /ITEM NO|OTY/ })).toHaveLength(2)
  })

  it('a value typed after adding a column lands under that column', async () => {
    const state = renderHost(bom())
    await userEvent.click(screen.getAllByRole('button', { name: 'Add column' })[0])
    await userEvent.type(screen.getByPlaceholderText('Column'), 'WEIGHT{Enter}')

    const weight = screen.getAllByRole('textbox')[2]
    await userEvent.type(weight, '12')

    expect(state().rows[0]).toEqual({ ITEM: '1', OTY: '24', WEIGHT: '12' })
  })
})
