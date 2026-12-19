import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'

/**
 * Read-only rendering of a revision's "other texts".
 *
 * Two things were wrong with showing these as one `\n\n`-joined string.
 *
 * The blank lines. OCR does not return one essay per sheet; it returns many
 * short entries — a heading, then each numbered note as its own string. Joining
 * them with a blank line separator put an empty line between every single line
 * of a notes list. The separator is an *edit* convention (the textarea needs one
 * unambiguous way to mark where a block ends); it was never meant to be the
 * display.
 *
 * The tables. dots.mocr hands back `category="Table"` content as raw HTML, and
 * anything the structuring pass did not claim as a bill of material, revision
 * list or reference table lands here still wrapped in `<table>` markup — which
 * was then printed as literal angle brackets.
 *
 * The markup is parsed into rows and rendered as real elements rather than
 * pushed through `dangerouslySetInnerHTML`. This text is model output that an
 * operator can then edit by hand, so it is exactly the kind of content that
 * should never be injected as HTML: a `<script>` or an `onerror=` that survived
 * OCR would run with the panel's session.
 *
 * Everything that is NOT a table is Markdown, which is what dots.mocr emits for
 * it, and is rendered as such - headings, lists, emphasis, pipe tables. The
 * renderer is left at its default of ignoring embedded HTML rather than being
 * given rehype-raw, for the same reason the tables are parsed by hand.
 */

/** Rows of cells, or null when the block is not a table. */
function parseHtmlTable(block: string): string[][] | null {
  if (!/<table[\s>]/i.test(block)) return null

  let doc: Document
  try {
    doc = new DOMParser().parseFromString(block, 'text/html')
  } catch {
    return null
  }

  const table = doc.querySelector('table')
  if (!table) return null

  const rows = Array.from(table.querySelectorAll('tr'))
    .map(tr => Array.from(tr.querySelectorAll('th,td'))
      .map(cell => (cell.textContent ?? '').trim()))
    .filter(cells => cells.some(c => c !== ''))

  return rows.length ? rows : null
}

function BlockTable({ rows }: { rows: string[][] }) {
  // A table whose first row is entirely non-numeric is a header row far more
  // often than not; treating a data row as a header only costs one bold line,
  // whereas losing a real header loses what the columns mean.
  const [first, ...rest] = rows
  const headerLooksReal = rest.length > 0 && first.every(c => !/^[\d.,\-\s]*$/.test(c) || c === '')
  const body = headerLooksReal ? rest : rows

  return (
    <div className="overflow-x-auto rounded-md border border-border bg-card">
      <Table>
        {headerLooksReal && (
          <TableHeader>
            <TableRow>
              {first.map((cell, i) => <TableHead key={i}>{cell}</TableHead>)}
            </TableRow>
          </TableHeader>
        )}
        <TableBody>
          {body.map((cells, r) => (
            <TableRow key={r}>
              {cells.map((cell, c) => <TableCell key={c}>{cell}</TableCell>)}
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </div>
  )
}

/* The panel sets its own type scale and the defaults would fight it — an <h1>
   inside a notes block should read as a heading within that block, not compete
   with the page title. Tailwind's preflight also strips list markers, so ul/ol
   need them putting back explicitly or a numbered note list renders unnumbered.
   dir="auto" per block: these notes mix Persian and English freely, and letting
   the browser decide per element is what keeps a run of Latin text from
   reversing inside an RTL paragraph. */
const MARKDOWN_COMPONENTS = {
  h1: (p: any) => <h3 className="mb-1 mt-2 text-[14px] font-bold first:mt-0" {...p} />,
  h2: (p: any) => <h4 className="mb-1 mt-2 text-[13.5px] font-bold first:mt-0" {...p} />,
  h3: (p: any) => <h5 className="mb-1 mt-2 text-[13px] font-bold first:mt-0" {...p} />,
  p:  (p: any) => <p dir="auto" className="my-1.5 first:mt-0 last:mb-0" {...p} />,
  ul: (p: any) => <ul dir="auto" className="my-1.5 list-disc space-y-0.5 ps-5" {...p} />,
  ol: (p: any) => <ol dir="auto" className="my-1.5 list-decimal space-y-0.5 ps-5" {...p} />,
  li: (p: any) => <li className="marker:text-muted-foreground" {...p} />,
  strong: (p: any) => <strong className="font-bold text-foreground" {...p} />,
  code: (p: any) => (
    <code dir="ltr" className="rounded bg-muted px-1 py-px font-mono text-[11.5px]" {...p} />
  ),
  pre: (p: any) => (
    <pre dir="ltr" className="my-2 overflow-x-auto rounded bg-muted p-2 text-[11.5px]" {...p} />
  ),
  blockquote: (p: any) => (
    <blockquote className="my-2 border-s-2 border-border ps-3 text-muted-foreground" {...p} />
  ),
  hr: () => <hr className="my-2.5 border-border" />,
  /* A markdown pipe-table, as opposed to the HTML ones handled above. */
  table: (p: any) => (
    <div className="my-2 overflow-x-auto rounded-md border border-border">
      <table className="w-full text-[12.5px]" {...p} />
    </div>
  ),
  th: (p: any) => <th className="border-b border-border px-2.5 py-1.5 text-start font-bold" {...p} />,
  td: (p: any) => <td className="border-b border-border px-2.5 py-1.5" {...p} />,
  a: (p: any) => <a className="text-primary underline underline-offset-2" {...p} />,
}

export default function OtherTextBlocks({ blocks }: { blocks: string[] }) {
  return (
    <div className="flex flex-col gap-2.5">
      {blocks.map((block, i) => {
        const rows = parseHtmlTable(block)
        if (rows) return <BlockTable key={i} rows={rows} />
        return (
          <div
            key={i}
            className="rounded-md border border-border bg-card px-4 py-3 text-[13px] leading-[1.9]"
          >
            <Markdown
              remarkPlugins={[remarkGfm]}
              /* No rehype-raw. react-markdown ignores embedded HTML by default
                 and it stays that way: this is model output an operator can
                 then edit by hand, which is exactly the content that must never
                 be injected as HTML. Blocks that ARE tables were split off
                 above and parsed into real elements instead. */
              components={MARKDOWN_COMPONENTS}
            >
              {block}
            </Markdown>
          </div>
        )
      })}
    </div>
  )
}
