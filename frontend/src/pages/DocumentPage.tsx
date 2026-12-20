import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import {
  ChevronLeftIcon, CircleAlertIcon, FileCode2, FileTextIcon,
  HistoryIcon, ImageIcon, InfoIcon, LayersIcon, LinkIcon, ListIcon,
  RotateCwIcon, SaveIcon, SquarePenIcon, TriangleAlertIcon,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent,
  AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import { DirectionProvider } from '@/components/ui/direction'
import {
  Empty, EmptyContent, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle,
} from '@/components/ui/empty'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { Spinner } from '@/components/ui/spinner'
import { Textarea } from '@/components/ui/textarea'
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { DrawingNumber } from '@/components/drawing-number'
import { Pill } from '@/components/pill'
import { enDate, num, plainNumber } from '@/lib/format'
import { errorMessage } from '@/lib/errors'
import { DOCUMENT_FIELD_LABELS, mergeHistory } from '@/lib/history'
import { useIsAdmin, useIsSuperadmin } from '@/lib/roles'
import { cn } from '@/lib/utils'
import { documentsApi } from '../services/api'
import { useCollapseMenu } from '../store/shell'
import EditableTable, { type Column } from '../components/EditableTable'
import DrawingViewer from '../components/DrawingViewer'
import HistoryPanel from '../components/HistoryPanel'
import WarningsPanel from '../components/WarningsPanel'
import type {
  BomRow, DocumentDetail, ReferenceRow, RevisionDetail, RevisionRow,
} from '../types'

/* Lazy: react-markdown and its remark/micromark chain, ~50 kB gzipped for one
   section of one page. */
const OtherTextBlocks = lazy(() => import('../components/OtherTextBlocks'))

/* ═══════════════════════════════════════════════════════════════════════════
   One document, one long page.

   No tabs and no sub-pages: the drawing, its metadata and its tables are parts
   of a single sheet, and reading them side by side is the whole point. The
   column on the left goes to sections of THIS page; under it are the totals
   and the form to report a problem.

   English and left to right, inside a Persian panel: everything on this page
   is the drawing's - Latin numbers, English titles, tables with English and
   Italian headers. The page sets its own direction (`dir="ltr"` for the
   markup, the DirectionProvider for Radix), and the menu around it stays
   Persian - collapsed, so the drawing has the width.
   ═══════════════════════════════════════════════════════════════════════════ */

const SECTIONS = [
  { id: 'report', label: 'Processing report', Icon: FileCode2 },
  { id: 'warnings', label: 'Warnings', Icon: TriangleAlertIcon },
  { id: 'history', label: 'History', Icon: HistoryIcon },
  { id: 'drawing', label: 'Drawing', Icon: ImageIcon },
  { id: 'metadata', label: 'Drawing information', Icon: InfoIcon },
  { id: 'revisions', label: 'Revision list', Icon: LayersIcon },
  { id: 'materials', label: 'Bill of material', Icon: ListIcon },
  { id: 'references', label: 'Reference drawings', Icon: LinkIcon },
  { id: 'texts', label: 'Other texts', Icon: FileTextIcon },
] as const

/* The tree levels arrive from the API labelled in Persian; this page names them
   by their key instead. */
const TREE_LABELS: Record<string, string> = {
  group: 'Group', unit: 'Unit', section: 'Section', dept: 'Department', subdept: 'Sub-department',
}

const REVISION_COLUMNS: Column[] = [
  { key: 'revision', label: 'Rev.', width: 70, mono: true },
  { key: 'date', label: 'Date', width: 110 },
  { key: 'description', label: 'Description' },
  { key: 'by', label: 'By', width: 90 },
]

const REFERENCE_COLUMNS: Column[] = [
  { key: 'drawing_number', label: 'Drawing number', width: 200, mono: true },
  { key: 'drawing_number_raw', label: 'As printed', width: 160, mono: true },
  { key: 'description', label: 'Description' },
]

/* The document with one of its revisions replaced by what the server answered. */
function withRevision(doc: DocumentDetail, next: RevisionDetail): DocumentDetail {
  const tb = next.title_block
  return {
    ...doc,
    latest: next,
    warning_count: next.is_latest ? next.open_warning_count : doc.warning_count,
    ...(next.is_latest && tb ? {
      description: tb.description || null,
      item_numbers: tb.item_number ?? [],
      contractor: tb.contractor || null,
    } : {}),
    revisions: doc.revisions.map(r => r.uuid === next.uuid
      ? { ...r, is_edited: next.is_edited, revision_code: next.revision_code }
      : r),
  }
}

/* The editable content of a revision, as the page holds it. */
interface Draft {
  meta: Record<string, string>
  items: string
  revisionRows: RevisionRow[]
  bomRows: BomRow[]
  bomColumns: string[]
  referenceRows: ReferenceRow[]
  otherTexts: string
}

/* BOM columns in the order the sheet prints them, then any key a row carries
   that the list lacks, so a table with ragged rows still renders in full. */
function bomColumnOrder(rows: BomRow[], order: string[]): string[] {
  const keys: string[] = order.filter(k => rows.some(row => k in row))
  rows.forEach(row => Object.keys(row).forEach(k => { if (!keys.includes(k)) keys.push(k) }))
  return keys.length ? keys : ['DESCRIPTION']
}

/* The reference rows as they are sent back: the archive lookups the API adds
   on every read are not part of the sheet. */
const stripLookups = (rows: ReferenceRow[]) =>
  rows.map(({ in_archive: _in, document_uuid: _uuid, ...row }) => row as ReferenceRow)

const META_FIELDS: { key: string; label: string; mono?: boolean; wide?: boolean }[] = [
  { key: 'drawing_number', label: 'Drawing number', mono: true },
  { key: 'sheet_number', label: 'Sheet number', mono: true },
  { key: 'revision', label: 'Revision', mono: true },
  { key: 'size', label: 'Size', mono: true },
  { key: 'scale', label: 'Scale', mono: true },
  { key: 'contractor', label: 'Contractor' },
  // The purpose the sheet was issued for — AS BUILT, FOR CONSTRUCTION, and so on.
  { key: 'issue', label: 'Issue' },
  { key: 'description', label: 'Title', wide: true },
]

export default function DocumentPage() {
  const { uuid = '' } = useParams()
  const [params, setParams] = useSearchParams()
  const navigate = useNavigate()
  /* Correcting and resetting are `require_admin_or_above`. */
  const canEdit = useIsAdmin()
  const isSuperadmin = useIsSuperadmin()
  useCollapseMenu()

  const [doc, setDoc] = useState<DocumentDetail | null>(null)
  const [loading, setLoading] = useState(true)
  const [editing, setEditing] = useState(false)
  const [saving, setSaving] = useState(false)
  const [active, setActive] = useState('drawing')
  const [confirmReset, setConfirmReset] = useState(false)

  const [meta, setMeta] = useState<Record<string, string>>({})
  const [items, setItems] = useState('')
  const [revisionRows, setRevisionRows] = useState<RevisionRow[]>([])
  const [bomRows, setBomRows] = useState<BomRow[]>([])
  const [referenceRows, setReferenceRows] = useState<ReferenceRow[]>([])
  const [otherTexts, setOtherTexts] = useState('')
  const [otherTextBlocks, setOtherTextBlocks] = useState<string[]>([])
  /* The draft as it was seeded from the server. A save sends only what differs
     from it: an unchanged save is not an edit. */
  const seeded = useRef<Draft | null>(null)
  /* A review is in flight; an edit started meanwhile would be thrown away. */
  const [reviewBusy, setReviewBusy] = useState(false)
  const editingRef = useRef(false)
  editingRef.current = editing
  const scrollRef = useRef<HTMLDivElement>(null)
  const selectedRevision = params.get('revision')

  const load = useCallback(async () => {
    setLoading(true)
    try {
      const { data } = await documentsApi.get(uuid, selectedRevision ?? undefined)
      setDoc(data)
      resetDraft(data)
    } catch {
      setDoc(null)
      toast.error('Document not found')
    } finally {
      setLoading(false)
    }
  }, [uuid, selectedRevision])

  useEffect(() => { load() }, [load])

  function resetDraft(data: DocumentDetail) {
    const tb = data.latest?.title_block
    const ts = data.latest?.text_structured
    const draft: Draft = {
      /* The drawing number is shown - and edited - without its dashes, like
         everywhere else in the panel. The server puts the separators back in
         place whichever way it is typed (normalize_drawing_number), so an
         untouched number is not a change and a corrected one files the same. */
      meta: Object.fromEntries(META_FIELDS.map(f => [f.key,
        f.key === 'drawing_number' ? plainNumber(String(tb?.[f.key] ?? '')) : String(tb?.[f.key] ?? '')])),
      items: (tb?.item_number ?? []).join(', '),
      revisionRows: [...(ts?.revision_list ?? [])],
      bomRows: [...(ts?.bill_of_material ?? [])],
      bomColumns: bomColumnOrder(ts?.bill_of_material ?? [], ts?.bill_of_material_columns ?? []),
      referenceRows: stripLookups([...(ts?.reference_dwg ?? [])]),
      otherTexts: (ts?.other_texts ?? []).join('\n\n'),
    }
    seeded.current = draft
    setMeta(draft.meta)
    setItems(draft.items)
    setRevisionRows(draft.revisionRows)
    setBomRows(draft.bomRows)
    setBomColumns(draft.bomColumns.map(k => ({ key: k, label: k })))
    setReferenceRows(draft.referenceRows)
    // Two shapes on purpose: the blocks as stored, for display, and the joined
    // string the textarea edits.
    setOtherTextBlocks([...(ts?.other_texts ?? [])])
    setOtherTexts(draft.otherTexts)
    setEditing(false)
  }

  /* A review changes the warnings and the logs - and a rejection, or reopening
     one, changes the content too. An open draft is never re-seeded. */
  function applyReview(next: RevisionDetail) {
    if (!doc) return
    const updated = withRevision(doc, next)
    setDoc(updated)
    if (!editingRef.current) resetDraft(updated)
  }

  /* Scroll-spy across the page's own sections. */
  useEffect(() => {
    const container = scrollRef.current
    if (!container) return
    let frame = 0
    const measure = () => {
      let current: string = SECTIONS[0].id
      for (const s of SECTIONS) {
        const el = document.getElementById(`sec-${s.id}`)
        if (el && el.getBoundingClientRect().top <= 170) current = s.id
      }
      setActive(current)
    }
    const onScroll = () => { cancelAnimationFrame(frame); frame = requestAnimationFrame(measure) }
    container.addEventListener('scroll', onScroll, { passive: true })
    measure()
    return () => { container.removeEventListener('scroll', onScroll); cancelAnimationFrame(frame) }
  }, [doc])

  /* Leaving mid-edit loses work, so the browser asks first. */
  useEffect(() => {
    if (!editing) return
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [editing])

  /* BOM columns are state: the user can add, rename, reorder and remove them. */
  const [bomColumns, setBomColumns] = useState<Column[]>([])

  /* Only what differs from the seeded draft. */
  function changedSections(): Record<string, unknown> {
    const seed = seeded.current
    if (!seed) return {}
    const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b)
    const payload: Record<string, unknown> = {}
    const titleBlock: Record<string, unknown> = {}
    for (const f of META_FIELDS) {
      if (meta[f.key] !== seed.meta[f.key]) titleBlock[f.key] = meta[f.key]
    }
    const itemList = (text: string) => text.split(/[،,\n]/).map(s => s.trim()).filter(Boolean)
    if (!same(itemList(items), itemList(seed.items))) titleBlock.item_number = itemList(items)
    if (Object.keys(titleBlock).length) payload.title_block = titleBlock
    if (!same(revisionRows, seed.revisionRows)) payload.revision_list = revisionRows
    const columns = bomColumns.map(c => c.key)
    if (!same(bomRows, seed.bomRows) || !same(columns, seed.bomColumns)) {
      payload.bill_of_material = bomRows
      payload.bill_of_material_columns = columns
    }
    if (!same(referenceRows, seed.referenceRows)) payload.reference_dwg = referenceRows
    if (otherTexts !== seed.otherTexts) payload.other_texts_raw = otherTexts
    return payload
  }

  async function save() {
    if (!doc?.latest) return
    const payload = changedSections()
    if (!Object.keys(payload).length) {
      // Nothing to save is not a save: no request, no warnings closed.
      toast.info('Nothing was changed')
      setEditing(false)
      return
    }
    setSaving(true)
    try {
      const { data } = await documentsApi.updateRevision(doc.latest.uuid, payload)
      toast.success('Changes saved')

      /* A corrected drawing number can move the sheet to another document.
         Follow the sheet. */
      if (data.document_uuid && data.document_uuid !== uuid) {
        const query = selectedRevision !== null
          ? `?revision=${encodeURIComponent(data.revision_code)}` : ''
        navigate(`/documents/${data.document_uuid}${query}`, { replace: true })
        return
      }

      // Re-seed from what the server actually stored: reference rows come back
      // expanded and de-duplicated.
      const next = withRevision(doc, data)
      setDoc(next)
      editingRef.current = false
      resetDraft(next)

      /* Opened by revision code, and the code itself was corrected. */
      if (selectedRevision !== null && data.revision_code !== selectedRevision) {
        const params2 = new URLSearchParams(params)
        params2.set('revision', data.revision_code)
        setParams(params2, { replace: true })
        return
      }
    } catch (e) {
      // A 409 names the document that already holds this revision.
      const reason = errorMessage(e, '', DOCUMENT_FIELD_LABELS)
      toast.error(reason ? `The changes could not be saved: ${reason}` : 'The changes could not be saved')
    } finally {
      setSaving(false)
    }
  }

  async function restore() {
    if (!doc?.latest) return
    try {
      const response = await documentsApi.resetRevision(doc.latest.uuid)
      toast.success('The original output was restored')
      const data = response?.data
      if (data?.document_uuid && data.document_uuid !== uuid) {
        navigate(`/documents/${data.document_uuid}`, { replace: true })
        return
      }
      load()
    } catch {
      toast.error('The original output could not be restored')
    } finally {
      setConfirmReset(false)
    }
  }

  if (loading) return <DocumentSkeleton />

  if (!doc) {
    return (
      <DirectionProvider dir="ltr">
        <Empty dir="ltr" lang="en" className="h-full">
          <EmptyHeader>
            <EmptyMedia variant="icon"><CircleAlertIcon /></EmptyMedia>
            <EmptyTitle>Document not found</EmptyTitle>
            <EmptyDescription>It may have been deleted, or the address may be wrong.</EmptyDescription>
          </EmptyHeader>
          <EmptyContent>
            <Button variant="outline" onClick={() => navigate('/browse')}>Back to the archive</Button>
          </EmptyContent>
        </Empty>
      </DirectionProvider>
    )
  }

  const rev = doc.latest
  const openWarnings = rev?.open_warning_count ?? 0
  /* The first row is the sheet's identity; the second starts with the file name,
     so the name the scan was uploaded under sits right under the drawing number
     the OCR read from it. Contractor moved to where the file name was. */
  const SECOND_ROW = ['issue', 'contractor']
  const firstRowFields = META_FIELDS.filter(f => !f.wide && !SECOND_ROW.includes(f.key))
  const secondRowFields = SECOND_ROW.map(k => META_FIELDS.find(f => f.key === k)!)
  const wideFields = META_FIELDS.filter(f => f.wide)
  const infoCount = isSuperadmin ? (rev?.warnings.filter(w => w.severity === 'info').length ?? 0) : 0
  const warningCount = rev?.warnings.filter(w => w.severity === 'warning').length ?? 0
  const historyCount = rev ? mergeHistory(rev.warning_log ?? [], rev.edit_log ?? []).length : 0

  const counts: Record<string, number | undefined> = {
    report: infoCount, warnings: openWarnings, history: historyCount,
    revisions: revisionRows.length, materials: bomRows.length, references: referenceRows.length,
  }
  const visible = SECTIONS.filter(s =>
    (s.id !== 'report' || infoCount > 0) && (s.id !== 'warnings' || warningCount > 0)
    && (s.id !== 'history' || historyCount > 0))

  const metaCell = (f: typeof META_FIELDS[number]) => (
    <div key={f.key} className={cn('bg-card px-5 py-3.5', f.wide && 'col-span-full')}>
      <dt className="mb-1 text-[12px] text-muted-foreground">{f.label}</dt>
      <dd className="m-0 min-h-5 text-[14px] font-bold">
        {editing ? (
          f.wide ? (
            <Textarea value={meta[f.key] ?? ''} rows={3} dir="auto"
              onChange={e => setMeta({ ...meta, [f.key]: e.target.value })}
              className="field-sizing-fixed resize-y text-[13px] leading-[1.7] font-normal" />
          ) : (
            <EditInput value={meta[f.key] ?? ''} mono={f.mono}
              onChange={v => setMeta({ ...meta, [f.key]: v })} />
          )
        ) : meta[f.key] ? (
          /* `dir="auto"`: a title or a contractor may still be Persian on an
             older sheet. The title keeps its line breaks. */
          <span dir="auto" className={cn('inline-block', f.mono && 'code', f.wide && 'whitespace-pre-line')}>
            {f.key === 'contractor' ? meta[f.key].toUpperCase()
              : f.key === 'drawing_number' ? plainNumber(meta[f.key]) : meta[f.key]}
          </span>
        ) : (
          <span className="font-normal text-muted-foreground">—</span>
        )}
      </dd>
    </div>
  )

  return (
    <DirectionProvider dir="ltr">
    <div dir="ltr" lang="en" className="flex h-full min-h-0 flex-col">

      {/* ── Header ───────────────────────────────────────────────────── */}
      <header className={cn(
        'flex shrink-0 flex-wrap items-center gap-x-4 gap-y-2 border-b-2 border-border bg-card px-6 py-3 transition-colors',
        editing && 'border-b-primary',
      )}>
        <Tooltip>
          <TooltipTrigger asChild>
            <Button variant="ghost" size="icon" onClick={() => navigate(-1)} aria-label="Back">
              <ChevronLeftIcon />
            </Button>
          </TooltipTrigger>
          <TooltipContent dir="ltr">Back</TooltipContent>
        </Tooltip>

        <div className="min-w-0">
          <div className="flex items-center gap-2">
            {/* The file is the main title; the drawing number the OCR read sits
                under it, the same order the lists use. */}
            {rev?.source_filename
              ? <span dir="ltr" title={rev.source_filename} className="code max-w-[480px] truncate text-[18px] font-bold">{rev.source_filename}</span>
              : <DrawingNumber className="text-[18px] font-bold">{plainNumber(doc.full_number)}</DrawingNumber>}
            {rev?.is_edited && (
              <Pill tone="purple">{rev.edited_by ? `Corrected by ${rev.edited_by}` : 'Corrected by a user'}</Pill>
            )}
            {editing && <Pill tone="primary">Editing</Pill>}
          </div>
          <div className="flex max-w-[480px] items-center gap-2 text-[12.5px] text-muted-foreground">
            {rev?.source_filename && (
              <span className="shrink-0">Drawing no. <DrawingNumber className="font-semibold text-foreground">{plainNumber(doc.full_number)}</DrawingNumber></span>
            )}
            {rev?.source_filename && <span aria-hidden>·</span>}
            <span dir="auto" className="truncate">{doc.description || 'No title'}</span>
          </div>
        </div>

        {/* Revision switcher — every revision stays one click away. */}
        {doc.revisions.length > 1 && (
          <div className="flex items-center gap-2">
            <span className="text-[12px] text-muted-foreground">Revision</span>
            <ToggleGroup
              type="single"
              variant="outline"
              size="sm"
              /* Keyed by uuid: a code can be blank on old sheets, and Radix
                 cannot select an item with an empty value. */
              value={rev?.uuid ?? ''}
              onValueChange={value => {
                const target = doc.revisions.find(r => r.uuid === value)
                if (!target) return
                const next = new URLSearchParams(params)
                next.set('revision', target.revision_code)
                setParams(next)
              }}
              disabled={editing}
              className="flex-wrap"
            >
              {[...doc.revisions].reverse().map(r => (
                <Tooltip key={r.uuid}>
                  <TooltipTrigger asChild>
                    <ToggleGroupItem
                      value={r.uuid}
                      aria-label={r.is_latest ? 'Latest revision' : `Revision ${r.revision_code || '—'}`}
                      className={cn(
                        'h-8 gap-1 px-3 text-[13px] font-bold',
                        'data-[state=on]:border-primary data-[state=on]:bg-primary',
                        'data-[state=on]:text-primary-foreground data-[state=on]:shadow-sm',
                      )}
                    >
                      <DrawingNumber>{r.revision_code || '—'}</DrawingNumber>
                      {r.is_latest && <span className="text-[11px] font-semibold opacity-90">· latest</span>}
                    </ToggleGroupItem>
                  </TooltipTrigger>
                  <TooltipContent dir="ltr" className="flex flex-col gap-0.5">
                    <span className="font-semibold">
                      {r.is_latest ? `Revision ${r.revision_code || '—'} — latest` : `Revision ${r.revision_code || '—'}`}
                    </span>
                    <span className="text-[11px] opacity-80">
                      Added {enDate(r.created_at)}
                      {r.is_edited && ' · edited'}
                      {r.status !== 'ready' && ` · ${r.status}`}
                    </span>
                  </TooltipContent>
                </Tooltip>
              ))}
            </ToggleGroup>
          </div>
        )}

        <div className="ms-auto flex items-center gap-2">
          {editing ? (
            <>
              {/* Saving settles every open warning - said before the click. */}
              {openWarnings > 0 && (
                <span className="text-[12px] text-muted-foreground">
                  Saving marks {num(openWarnings)} open warning{openWarnings === 1 ? '' : 's'} corrected
                  and confirmed
                </span>
              )}
              <Button variant="ghost" size="lg" onClick={() => resetDraft(doc)} disabled={saving}>Cancel</Button>
              <Button size="lg" onClick={save} disabled={saving}>
                {saving ? <Spinner data-icon="inline-start" /> : <SaveIcon />}
                Save changes
              </Button>
            </>
          ) : (
            <>
              {canEdit && rev?.is_edited && (
                <Button variant="ghost" size="lg" onClick={() => setConfirmReset(true)}>
                  Restore the original output
                </Button>
              )}
              {canEdit && (
                /* Only a processed revision can be corrected. */
                <Button size="lg" onClick={() => setEditing(true)}
                  disabled={!rev || rev.status !== 'ready' || reviewBusy}>
                  <SquarePenIcon />
                  Correct
                </Button>
              )}
            </>
          )}
        </div>
      </header>

      {/* ── Body ─────────────────────────────────────────────────────── */}
      <div ref={scrollRef} className="scrollport min-h-0 flex-1 overflow-y-auto bg-background">
        <div className="mx-auto grid max-w-[1320px] items-start gap-5 px-6 pt-5 pb-24 lg:grid-cols-[230px_minmax(0,1fr)]">

          {/* ── Left: go to, summary, report ───────────────────────── */}
          <div className="flex flex-col gap-4 lg:sticky lg:top-5">
            <nav aria-label="Sections" className="rounded-xl border border-border bg-card p-2 shadow-xs">
              <div className="px-3 pt-2 pb-1.5 text-[12px] font-semibold text-muted-foreground">Go to</div>
              {visible.map(s => {
                const on = active === s.id
                const count = counts[s.id]
                return (
                  <button
                    key={s.id}
                    type="button"
                    aria-current={on ? 'true' : undefined}
                    className={cn(
                      'flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-start text-[13px] transition-colors',
                      on ? 'bg-accent font-bold text-primary' : 'text-secondary-foreground hover:bg-muted',
                    )}
                    onClick={() => document.getElementById(`sec-${s.id}`)
                      ?.scrollIntoView({ behavior: 'smooth', block: 'start' })}
                  >
                    <s.Icon className={cn('size-4 shrink-0', on ? 'text-primary' : 'text-muted-foreground')} />
                    <span className="min-w-0 flex-1 truncate">{s.label}</span>
                    {count !== undefined && (
                      <span className={cn('min-w-6 rounded-full px-1.5 text-center text-[11px] font-semibold tabular-nums',
                        s.id === 'report' && count ? 'bg-danger-subtle text-danger-text'
                          : s.id === 'warnings' && count ? 'bg-warning-subtle text-warning-text'
                            : 'bg-secondary text-muted-foreground')}>
                        {num(count)}
                      </span>
                    )}
                  </button>
                )
              })}
            </nav>

            <section aria-label="Summary" className="rounded-xl border border-border bg-card p-4 shadow-xs">
              <div className="mb-3 text-[13px] font-bold">Summary</div>
              <dl className="m-0 grid grid-cols-2 gap-x-3 gap-y-3">
                {([
                  ['Revisions', doc.revision_count],
                  ['References', doc.reference_count],
                  ['Material rows', bomRows.length],
                  ['Rev. list rows', revisionRows.length],
                ] as [string, number][]).map(([label, value]) => (
                  <div key={label}>
                    <dt className="text-[12px] text-muted-foreground">{label}</dt>
                    <dd className="m-0 text-[18px] font-bold tabular-nums">{num(value)}</dd>
                  </div>
                ))}
              </dl>
            </section>
          </div>

          {/* ── Main column ───────────────────────────────────────── */}
          <div className="flex min-w-0 flex-col gap-5">
            {rev && (
              <>
                <WarningsPanel revision={rev} editing={editing} onChanged={applyReview}
                  onBusyChange={setReviewBusy} />
                <div id="sec-history" className="scroll-mt-5 empty:hidden">
                  <HistoryPanel reviews={rev.warning_log ?? []} edits={rev.edit_log ?? []} />
                </div>
              </>
            )}

            {/* ── Drawing ──────────────────────────────────────────── */}
            <Card id="drawing" title="Drawing"
              hint={rev?.image_width && rev.image_height
                ? <span className="ms-auto">Original size: {num(rev.image_width)} × {num(rev.image_height)} px</span> : undefined}>
              <div className="border-t border-border">
                <DrawingViewer src={rev?.image_url ?? null} alt={plainNumber(doc.full_number)}
                  width={rev?.image_width} height={rev?.image_height} />
              </div>
              {rev?.rotated_degrees_cw ? (
                <div className="flex items-center gap-1.5 border-t border-border px-5 py-2.5 text-[12px] text-muted-foreground">
                  <RotateCwIcon className="size-3" />
                  This sheet was scanned turned {num(rev.rotated_degrees_cw)}° and is shown straightened
                </div>
              ) : null}
            </Card>

            {/* ── Drawing information ───────────────────────────────── */}
            <Card id="metadata" title="Drawing information" hint="Read from the drawing's title block">
              {/* Five columns once there is room for them, so the file name is
                  always under the drawing number on a desktop screen. */}
              <dl className="m-0 grid grid-cols-[repeat(auto-fit,minmax(200px,1fr))] gap-px border-t border-border bg-border xl:grid-cols-5">
                {firstRowFields.map(metaCell)}
                {/* The name the scan was uploaded under — read only, and not one
                    of META_FIELDS: those are sent back as the title block. */}
                <div className="bg-card px-5 py-3.5">
                  <dt className="mb-1 text-[12px] text-muted-foreground">File name</dt>
                  <dd className="m-0 min-h-5 text-[14px] font-bold">
                    {rev?.source_filename ? (
                      <span dir="auto" title={rev.source_filename} className="code block truncate">{rev.source_filename}</span>
                    ) : (
                      <span className="font-normal text-muted-foreground">—</span>
                    )}
                  </dd>
                </div>
                {secondRowFields.map(metaCell)}
                {/* Who uploaded this sheet — read from the ingest batch, not the
                    title block. */}
                <div className="bg-card px-5 py-3.5">
                  <dt className="mb-1 text-[12px] text-muted-foreground">Uploaded by</dt>
                  <dd className="m-0 min-h-5 text-[14px] font-bold">
                    {rev?.uploaded_by ? (
                      <span dir="auto" className="block truncate">{rev.uploaded_by}</span>
                    ) : (
                      <span className="font-normal text-muted-foreground">—</span>
                    )}
                  </dd>
                </div>
                {wideFields.map(metaCell)}
                <div className="col-span-full bg-card px-5 py-3.5">
                  <dt className="mb-1.5 text-[12px] text-muted-foreground">
                    Item numbers
                    {editing && <span className="opacity-80"> — separate values with commas</span>}
                  </dt>
                  <dd className="m-0">
                    {editing ? (
                      <EditInput value={items} onChange={setItems} mono />
                    ) : (
                      <div className="flex flex-wrap gap-1.5">
                        {(rev?.title_block?.item_number ?? []).length
                          ? rev!.title_block!.item_number.map(v => (
                            <span key={v} className="rounded-md bg-secondary px-2 py-0.5 text-[12.5px] font-bold">
                              <DrawingNumber>{v}</DrawingNumber>
                            </span>))
                          : <span className="text-[13px] text-muted-foreground">—</span>}
                      </div>
                    )}
                  </dd>
                </div>
                {doc.tree_path.length > 0 && (
                  <div className="col-span-full flex flex-wrap items-center gap-1.5 bg-card px-5 py-3">
                    <span className="text-[12px] text-muted-foreground">Place in the tree:</span>
                    {doc.tree_path.map((p, i) => (
                      <span key={i} className="flex items-center gap-1.5">
                        {i > 0 && <span className="text-muted-foreground">›</span>}
                        <span className="rounded-full border border-border px-2.5 py-0.5 text-[12px]">
                          {TREE_LABELS[p.key] ?? p.key}
                          {p.code ? <>: <span className="code">{p.code}</span></> : ''}
                        </span>
                      </span>
                    ))}
                  </div>
                )}
              </dl>
            </Card>

            {/* ── Revision list and bill of material, side by side ───── */}
            <div className="grid items-start gap-5 xl:grid-cols-2">
              <Card id="revisions" title="Revision list" count={revisionRows.length} hint="As printed">
                <div className="border-t border-border">
                  <EditableTable bare columns={REVISION_COLUMNS} rows={revisionRows} editing={editing}
                    onChange={rows => setRevisionRows(rows as RevisionRow[])}
                    emptyText="No revision list was found on this drawing" />
                </div>
              </Card>
              <Card id="materials" title="Bill of material" count={bomRows.length} hint="The drawing's own columns">
                <div className="border-t border-border">
                  <EditableTable bare columns={bomColumns} rows={bomRows} editing={editing}
                    onChange={setBomRows} emptyText="This sheet has no bill of material."
                    columnsEditable onColumnsChange={setBomColumns} />
                </div>
              </Card>
            </div>

            {/* ── Reference drawings ────────────────────────────────── */}
            <Card id="references" title="Reference drawings" count={referenceRows.length}
              hint="Abbreviated numbers are rebuilt into full standard numbers">
              <div className="border-t border-border">
                {editing ? (
                  <EditableTable bare columns={REFERENCE_COLUMNS} rows={referenceRows} editing
                    onChange={rows => setReferenceRows(rows as ReferenceRow[])}
                    emptyText="No reference list was found on this drawing"
                    rowWarning={row => row.drawing_number_status === 'invalid'
                      ? 'This reference does not match the numbering standard' : null} />
                ) : (
                  <ReferenceTable rows={rev?.text_structured?.reference_dwg ?? []} />
                )}
              </div>
            </Card>

            {/* ── Other texts ───────────────────────────────────────── */}
            <Card id="texts" title="Other texts" hint="Notes and free text on the drawing">
              <div className="border-t border-border p-5">
                {editing ? (
                  <>
                    <Textarea value={otherTexts} onChange={e => setOtherTexts(e.target.value)} rows={14}
                      dir="auto"
                      placeholder="Separate each block from the next with a blank line"
                      className="field-sizing-fixed resize-y text-[13px] leading-[1.95]" />
                    <div className="mt-1.5 text-[12px] text-muted-foreground">Blocks are separated by a blank line.</div>
                  </>
                ) : otherTextBlocks.length ? (
                  <Suspense fallback={<Skeleton className="h-24 w-full rounded-md" />}>
                    <OtherTextBlocks blocks={otherTextBlocks} />
                  </Suspense>
                ) : (
                  <div className="py-4 text-center text-[13px] text-muted-foreground">No free text was found on this drawing</div>
                )}
              </div>
            </Card>

          </div>
        </div>
      </div>

      <ConfirmDialog open={confirmReset} onClose={() => setConfirmReset(false)} onConfirm={restore}
        title="Restore the original output" action="Restore" destructive
        body="Every manual correction to this revision is removed and the pipeline's own output comes back. This cannot be undone." />
    </div>
    </DirectionProvider>
  )
}

/* ── Building blocks ──────────────────────────────────────────────────────── */
function Card({ id, title, hint, count, children }: {
  id: string; title: string; hint?: React.ReactNode; count?: number; children: React.ReactNode
}) {
  return (
    <section id={`sec-${id}`} className="scroll-mt-5 overflow-hidden rounded-xl border border-border bg-card shadow-xs">
      <div className="flex flex-wrap items-center gap-2.5 px-5 py-3.5">
        <h2 className="m-0 text-[16px] font-bold">{title}</h2>
        {count !== undefined && (
          <span className="min-w-6 rounded-full bg-secondary px-1.5 text-center text-[11.5px] font-semibold text-muted-foreground">{num(count)}</span>
        )}
        {hint && <span className="ms-auto text-[12px] text-muted-foreground">{hint}</span>}
      </div>
      {children}
    </section>
  )
}

function ReferenceTable({ rows }: { rows: ReferenceRow[] }) {
  if (!rows.length) {
    return <div className="px-5 py-5 text-center text-[13px] text-muted-foreground">No reference list was found on this drawing</div>
  }
  return (
    <table className="w-full text-[13px]">
      <thead>
        <tr className="bg-muted/60 text-[12px] text-muted-foreground">
          <th className="px-5 py-2.5 text-start font-medium">Drawing number</th>
          <th className="px-4 py-2.5 text-start font-medium">As printed</th>
          <th className="px-4 py-2.5 text-start font-medium">Description</th>
          <th className="w-36 px-5 py-2.5" />
        </tr>
      </thead>
      <tbody>
        {rows.map((r, i) => (
          <tr key={i} className="border-t border-border align-top">
            <td className="px-5 py-3 font-bold">
              {r.document_uuid
                ? <Link to={`/documents/${r.document_uuid}`} className="text-primary hover:underline"><DrawingNumber>{plainNumber(r.drawing_number)}</DrawingNumber></Link>
                : <DrawingNumber>{plainNumber(r.drawing_number) || '—'}</DrawingNumber>}
              {r.drawing_number_status === 'invalid' && (
                <div className="mt-0.5 text-[11.5px] font-normal text-warning-text">This reference does not match the numbering standard</div>
              )}
            </td>
            <td className="px-4 py-3 text-muted-foreground"><DrawingNumber>{plainNumber(r.drawing_number_raw) || '—'}</DrawingNumber></td>
            <td className="px-4 py-3" dir="auto">{r.description || '—'}</td>
            <td className="px-5 py-3 text-end">
              {r.in_archive === false && <Pill tone="neutral">Not imported yet</Pill>}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function ConfirmDialog({ open, onClose, onConfirm, title, body, action, destructive }: {
  open: boolean; onClose: () => void; onConfirm: () => void
  title: string; body: string; action: string; destructive?: boolean
}) {
  return (
    <AlertDialog open={open} onOpenChange={o => { if (!o) onClose() }}>
      <AlertDialogContent>
        {/* The direction goes on a wrapper: the content is portaled under the
            Persian page, and `contents` keeps the dialog's own grid. */}
        <div dir="ltr" lang="en" className="contents">
          <AlertDialogHeader>
            <AlertDialogTitle>{title}</AlertDialogTitle>
            <AlertDialogDescription>{body}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            {/* Closed by the caller once the request settles. */}
            <AlertDialogAction variant={destructive ? 'destructive' : 'default'}
              onClick={e => { e.preventDefault(); onConfirm() }}>
              {action}
            </AlertDialogAction>
          </AlertDialogFooter>
        </div>
      </AlertDialogContent>
    </AlertDialog>
  )
}

function EditInput({ value, onChange, mono }: {
  value: string; onChange: (v: string) => void; mono?: boolean
}) {
  return (
    <Input
      value={value}
      onChange={e => onChange(e.target.value)}
      /* `auto`, so a Persian contractor still types right to left here. */
      dir="auto"
      className={cn('h-9 text-[13px] font-normal', mono && 'code')}
    />
  )
}

function DocumentSkeleton() {
  return (
    <div dir="ltr" className="flex h-full flex-col">
      <div className="flex h-16 items-center gap-3.5 border-b border-border bg-card px-6">
        <Skeleton className="size-8 rounded-md" />
        <div className="max-w-[300px] flex-1">
          <Skeleton className="h-[15px] w-3/5" />
          <div className="h-1.5" />
          <Skeleton className="h-[11px] w-[85%]" />
        </div>
        <Skeleton className="ms-auto h-9 w-32 rounded-lg" />
      </div>
      <div className="mx-auto grid w-full max-w-[1320px] gap-5 px-6 pt-5 lg:grid-cols-[230px_minmax(0,1fr)]">
        <Skeleton className="h-80 rounded-xl" />
        <Skeleton className="h-[420px] rounded-xl" />
      </div>
    </div>
  )
}
