import { useState } from 'react'
import { ChevronLeft, ChevronRight, Pencil, Plus, Trash2 } from 'lucide-react'

import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Input } from '@/components/ui/input'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { cn } from '@/lib/utils'

export interface Column {
  /** Key in the row object — for BOM tables this is the drawing's own header. */
  key: string
  /** Header shown to the user. For the BOM this is the drawing's own header,
      exactly as extracted - never translated. */
  label: string
  width?: number | string
  mono?: boolean
}

interface Props {
  columns: Column[]
  rows: Record<string, unknown>[]
  editing: boolean
  onChange: (rows: Record<string, unknown>[]) => void
  emptyText?: string
  /** Extra note rendered under a cell, e.g. a reference that failed validation. */
  rowWarning?: (row: Record<string, unknown>) => string | null
  /**
   * Lets the user add, rename and remove columns.
   *
   * On for the bill of material only: its columns come from whatever the
   * draughtsman drew on the sheet, so no fixed schema can cover the archive —
   * one drawing has WEIGHT, the next has SURFACE TREATMENT. The revision and
   * reference tables have a defined shape and stay fixed.
   */
  columnsEditable?: boolean
  onColumnsChange?: (columns: Column[]) => void
  /** No frame of its own - for a table that sits inside a card. */
  bare?: boolean
}

/* shadcn's cell defaults assume one short line per cell. These tables carry
   wrapped descriptions and a warning note under the first column, so the text
   has to wrap and every cell in a row hangs from the top edge.

   The table lives on the document page, which is English and left to right, so
   "left" and "right" below mean what they say: column 0 is the left-most. */
const cellBase = 'align-top whitespace-normal px-4 py-2.5 text-[13px]'
const headBase = 'align-top whitespace-nowrap bg-muted/60 px-4 py-2.5 text-[12px] font-medium text-muted-foreground'

/* The one place a style attribute survives: the width comes from the column
   schema at runtime — BOM columns are whatever the drawing had — so there is no
   static utility class that could carry it. */
const widthStyle = (c: Column) =>
  c.width === undefined ? undefined : { width: c.width }

export default function EditableTable({
  columns, rows, editing, onChange, emptyText = 'Nothing recorded',
  rowWarning, columnsEditable, onColumnsChange, bare = false,
}: Props) {
  const [renaming, setRenaming] = useState<string | null>(null)
  const [draftName, setDraftName] = useState('')

  const update = (index: number, key: string, value: string) =>
    onChange(rows.map((row, i) => (i === index ? { ...row, [key]: value } : row)))

  const removeRow = (index: number) => onChange(rows.filter((_, i) => i !== index))

  const addRow = () => {
    const blank: Record<string, unknown> = {}
    columns.forEach(c => { blank[c.key] = '' })
    onChange([...rows, blank])
  }

  /* ── Column operations ──────────────────────────────────────────────────
     Columns live on the rows, so adding one has to touch every row; leaving
     the key absent would make the cell render as undefined rather than blank. */
  const addColumn = () => {
    let key = 'column'
    let n = 1
    while (columns.some(c => c.key === key)) key = `column_${++n}`
    onColumnsChange?.([...columns, { key, label: `Column ${n === 1 ? '' : n}`.trim() }])
    onChange(rows.map(row => ({ ...row, [key]: '' })))
    setRenaming(key)
    setDraftName('')
  }

  const removeColumn = (key: string) => {
    onColumnsChange?.(columns.filter(c => c.key !== key))
    onChange(rows.map(row => {
      const next = { ...row }
      delete next[key]
      return next
    }))
  }

  const commitRename = (key: string) => {
    const label = draftName.trim()
    setRenaming(null)
    if (!label) return
    // The key is what the data is stored under, so renaming a column has to
    // move every row's value across to the new key.
    const nextKey = label
    if (nextKey !== key && columns.some(c => c.key === nextKey)) return
    onColumnsChange?.(columns.map(c => (c.key === key ? { ...c, key: nextKey, label } : c)))
    if (nextKey !== key) {
      onChange(rows.map(row => {
        const next = { ...row, [nextKey]: row[key] ?? '' }
        delete next[key]
        return next
      }))
    }
  }

  const moveColumn = (key: string, direction: -1 | 1) => {
    const index = columns.findIndex(c => c.key === key)
    const target = index + direction
    if (index < 0 || target < 0 || target >= columns.length) return
    const next = [...columns]
    ;[next[index], next[target]] = [next[target], next[index]]
    onColumnsChange?.(next)
  }

  if (!rows.length && !editing) {
    return (
      <div className="rounded-md border border-dashed border-border bg-secondary px-4 py-6 text-center text-xs text-muted-foreground">
        {emptyText}
      </div>
    )
  }

  const showColumnTools = editing && columnsEditable && onColumnsChange

  return (
    <div>
      <div className={cn('overflow-hidden bg-card', !bare && 'rounded-md border border-border')}>
        <Table className="min-w-[520px]">
          <TableHeader>
            <TableRow className="hover:bg-transparent">
              {columns.map((c, ci) => (
                <TableHead
                  key={c.key}
                  className={cn(headBase, 'text-start', showColumnTools && 'px-2 py-1')}
                  style={widthStyle(c)}
                >
                  {showColumnTools ? (
                    renaming === c.key ? (
                      /* The rename field sits outside the menu on purpose: inside
                         it, the menu's typeahead would swallow every keystroke. */
                      <Input
                        autoFocus
                        value={draftName}
                        placeholder={c.label}
                        onChange={e => setDraftName(e.target.value)}
                        onBlur={() => commitRename(c.key)}
                        onKeyDown={e => {
                          if (e.key === 'Enter') commitRename(c.key)
                          if (e.key === 'Escape') setRenaming(null)
                        }}
                        className="h-6 min-w-[90px] border-ring font-bold"
                      />
                    ) : (
                      <DropdownMenu>
                        <DropdownMenuTrigger asChild>
                          <Button variant="ghost" size="sm" className="-mx-1 font-bold text-muted-foreground">
                            {c.label}
                            <Pencil className="opacity-50" />
                          </Button>
                        </DropdownMenuTrigger>
                        {/* The default content width tracks the trigger, which here
                            is a header cell as narrow as its label. */}
                        <DropdownMenuContent align="start" className="w-auto min-w-44">
                          <DropdownMenuItem
                            onSelect={() => { setRenaming(c.key); setDraftName(c.label) }}
                          >
                            <Pencil />
                            Rename column
                          </DropdownMenuItem>
                          <DropdownMenuItem
                            disabled={ci === 0}
                            onSelect={() => moveColumn(c.key, -1)}
                          >
                            <ChevronLeft />
                            Move left
                          </DropdownMenuItem>
                          <DropdownMenuItem
                            disabled={ci === columns.length - 1}
                            onSelect={() => moveColumn(c.key, 1)}
                          >
                            <ChevronRight />
                            Move right
                          </DropdownMenuItem>
                          <DropdownMenuSeparator />
                          <DropdownMenuItem
                            variant="destructive"
                            disabled={columns.length <= 1}
                            onSelect={() => removeColumn(c.key)}
                          >
                            <Trash2 />
                            Delete column
                          </DropdownMenuItem>
                        </DropdownMenuContent>
                      </DropdownMenu>
                    )
                  ) : c.label}
                </TableHead>
              ))}
              {showColumnTools && (
                <TableHead className={cn(headBase, 'w-10 px-2 py-1')}>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    onClick={addColumn}
                    title="Add column"
                    aria-label="Add column"
                    className="text-primary"
                  >
                    <Plus />
                  </Button>
                </TableHead>
              )}
              {editing && <TableHead className={cn(headBase, 'w-11')} />}
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.map((row, index) => {
              const warning = rowWarning?.(row)
              return (
                <TableRow key={index} className={editing ? 'hover:bg-transparent' : undefined}>
                  {columns.map(c => (
                    <TableCell
                      key={c.key}
                      /* The page is left to right, so a drawing number needs no
                         bidi context of its own any more. A Persian value in a
                         cell - a description on an older sheet - still reads
                         correctly: `dir="auto"` takes its direction from its
                         first strong character. */
                      dir="auto"
                      className={cn(cellBase, 'text-start', c.mono && 'code')}
                    >
                      {editing ? (
                        <Input
                          value={String(row[c.key] ?? '')}
                          onChange={e => update(index, c.key, e.target.value)}
                          dir="auto"
                          className="h-6"
                        />
                      ) : (
                        <>
                          {String(row[c.key] ?? '') || <span className="text-muted-foreground">—</span>}
                          {warning && c.key === columns[0].key && (
                            <div dir="ltr" className="mt-1 text-[10.5px] text-chart-4">
                              {warning}
                            </div>
                          )}
                        </>
                      )}
                    </TableCell>
                  ))}
                  {showColumnTools && <TableCell className={cellBase} />}
                  {editing && (
                    <TableCell className={cn(cellBase, 'text-center')}>
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        onClick={() => removeRow(index)}
                        title="Delete row"
                        aria-label="Delete row"
                        className="text-destructive hover:text-destructive"
                      >
                        <Trash2 />
                      </Button>
                    </TableCell>
                  )}
                </TableRow>
              )
            })}
            {!rows.length && (
              <TableRow className="hover:bg-transparent">
                <TableCell
                  colSpan={columns.length + 2}
                  className={cn(cellBase, 'px-3 py-5 text-center text-muted-foreground')}
                >
                  {emptyText}
                </TableCell>
              </TableRow>
            )}
          </TableBody>
        </Table>
      </div>

      {editing && (
        <div className="mt-2.5 flex flex-wrap gap-2">
          <Button variant="ghost" onClick={addRow}
            className="border-dashed border-border text-muted-foreground">
            <Plus />
            Add row
          </Button>
          {showColumnTools && (
            <>
              <Button variant="ghost" onClick={addColumn}
                className="border-dashed border-border text-muted-foreground">
                <Plus />
                Add column
              </Button>
              <span className="self-center text-xs text-muted-foreground">
                Click a column's header to rename it
              </span>
            </>
          )}
        </div>
      )}
    </div>
  )
}
