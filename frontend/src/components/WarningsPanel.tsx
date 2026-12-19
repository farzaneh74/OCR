import { useState } from 'react'
import {
  CheckIcon, CircleCheckIcon, CircleXIcon, FileWarningIcon, RotateCcwIcon, TriangleAlertIcon, Undo2Icon,
} from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { Input } from '@/components/ui/input'
import { Spinner } from '@/components/ui/spinner'
import { errorMessage } from '@/lib/errors'
import { DOCUMENT_FIELD_LABELS } from '@/lib/history'
import { enDateTime, num } from '@/lib/format'
import { ROLE_LABELS_EN, useIsAdmin, useIsSuperadmin } from '@/lib/roles'
import { cn } from '@/lib/utils'
import { STATUS_LABELS, warningSection, warningTitle } from '@/lib/warnings'
import { documentsApi } from '../services/api'
import type { RevisionDetail, RevisionWarning } from '../types'

/* ═══════════════════════════════════════════════════════════════════════════
   What the pipeline said about this sheet, and what people did about it.

   Two kinds of note, deliberately kept apart:

     warning  a change the final model made, or a rule the sheet still fails.
              Open until an admin settles it:
                confirm  the value stands as extracted;
                reject   the change was wrong and is taken back - only for a
                         warning that reports a change;
                edit     saving ANY edit marks every open warning corrected
                         and confirmed, so there is no per-warning "fix".
     info     the pipeline describing its own run — a VLM fallback, a failed
              OCR band. Superadmin only. The API already withholds it from
              everyone else; the check here is so a stale or hand-built payload
              still cannot show it.

   English, like the rest of the document page. Who did what, and when, is in
   the History panel below.
   ═══════════════════════════════════════════════════════════════════════════ */

interface Props {
  revision: RevisionDetail
  /** An edit is open. Reviews wait for it: a rejection changes the content
      the draft was taken from. */
  editing: boolean
  onChanged: (next: RevisionDetail) => void
  /** A review is in flight - the page holds off starting an edit meanwhile. */
  onBusyChange?: (busy: boolean) => void
}

export default function WarningsPanel({ revision, editing, onChanged, onBusyChange }: Props) {
  const canReview = useIsAdmin()
  const seesInfo = useIsSuperadmin()
  const [busy, setBusy] = useState<string | null>(null)

  const warnings = revision.warnings.filter(w => w.severity === 'warning')
  const info = seesInfo ? revision.warnings.filter(w => w.severity === 'info') : []
  const open = warnings.filter(w => w.status === 'open').length

  if (!warnings.length && !info.length) return null

  /* One review at a time. Two in flight could answer out of order, and the
     older answer would then overwrite the newer state of the sheet. */
  async function run(warning: RevisionWarning, call: () => Promise<{ data: RevisionDetail }>,
                     done: string) {
    if (busy) return false
    setBusy(warning.id)
    onBusyChange?.(true)
    try {
      const { data } = await call()
      onChanged(data)
      toast.success(done)
      return true
    } catch (e) {
      // A 409 on a rejection says the value was edited since - worth reading.
      const reason = errorMessage(e, '', DOCUMENT_FIELD_LABELS)
      toast.error(reason ? `The review could not be saved: ${reason}` : 'The review could not be saved')
      return false
    } finally {
      setBusy(null)
      onBusyChange?.(false)
    }
  }

  const confirm = (w: RevisionWarning) => run(
    w, () => documentsApi.reviewWarning(revision.uuid, w.id, { action: 'confirmed' }),
    'Warning confirmed')
  const reject = (w: RevisionWarning, note: string) => run(
    w, () => documentsApi.reviewWarning(revision.uuid, w.id, {
      action: 'rejected', ...(note.trim() ? { note: note.trim() } : {}),
    }),
    w.rejectable ? 'Change rejected and taken back' : 'Warning rejected')
  const reopen = (w: RevisionWarning) => run(
    w, () => documentsApi.reopenWarning(revision.uuid, w.id),
    w.status === 'rejected' ? 'Warning reopened, and the change put back' : 'Warning reopened')

  return (
    <>
      {/* The pipeline's own account of the run - what went wrong while the
          sheet was read, worked around or not. The IT expert's: the API sends
          it to nobody else. */}
      {info.length > 0 && (
        <section id="sec-report" aria-label="Processing report"
          className="scroll-mt-5 overflow-hidden rounded-xl border border-danger/25 bg-card shadow-xs">
          <header className="flex flex-wrap items-center gap-x-3 gap-y-1 bg-danger-subtle/60 px-5 py-3.5">
            <span className="grid size-8 place-items-center rounded-lg bg-card text-danger-text">
              <FileWarningIcon className="size-4" />
            </span>
            <div className="min-w-0">
              <h2 className="m-0 text-[15px] font-bold">Processing report</h2>
              <div className="text-[12px] text-muted-foreground">
                {num(info.length)} issue{info.length === 1 ? '' : 's'} found while this revision was processed
              </div>
            </div>
            <span className="rounded-full bg-accent px-2 py-0.5 text-[11px] font-semibold text-primary">
              {ROLE_LABELS_EN.superadmin} only
            </span>
          </header>
          <ul className="m-0 list-none divide-y divide-border p-0">
            {info.map(w => {
              const high = HIGH.test(w.code)
              return (
                <li key={w.id} className="flex flex-wrap items-start gap-x-3 gap-y-1 px-5 py-3 text-[13px]">
                  <span className={cn('rounded-md px-1.5 py-0.5 text-[11px] font-bold',
                    high ? 'bg-danger-subtle text-danger-text' : 'bg-warning-subtle text-warning-text')}>
                    {high ? 'High' : 'Medium'}
                  </span>
                  <div className="min-w-0 flex-1">
                    <div>{warningTitle(w)}</div>
                    <div className="mt-0.5 text-start font-mono text-[11px] break-words text-muted-foreground">{w.message}</div>
                  </div>
                  <span className="text-[11.5px] text-muted-foreground">{stageOf(w.code)}</span>
                </li>
              )
            })}
          </ul>
        </section>
      )}

      {warnings.length > 0 && (
        <section id="sec-warnings" aria-label="Warnings"
          className="fade-in scroll-mt-5 overflow-hidden rounded-xl border border-warning/60 bg-card shadow-xs">
          <header className="flex flex-wrap items-center gap-x-2.5 gap-y-1 bg-warning-subtle/50 px-5 py-3.5">
            <TriangleAlertIcon className="size-[18px] text-warning-text" />
            <h2 className="m-0 text-[15px] font-bold">Warnings</h2>
            <span className={cn('rounded-full px-2 py-0.5 text-[11px] font-semibold',
              open > 0 ? 'bg-warning-subtle text-warning-text' : 'bg-success-subtle text-success-text')}>
              {open > 0 ? `${num(open)} awaiting review` : 'All reviewed'}
            </span>
            {canReview && open > 0 && (
              <span className="ms-auto text-[12px] text-muted-foreground">
                {editing
                  ? 'Reviews wait until the edit is saved or cancelled.'
                  : 'Saving an edit marks every open warning corrected and confirmed.'}
              </span>
            )}
          </header>

          <ul className="m-0 flex list-none flex-col divide-y divide-border p-0">
            {warnings.map(w => (
              <WarningRow
                /* Keyed on the status too: a warning that closes and is
                   reopened starts over, not with a reject form left open. */
                key={`${w.id}:${w.status}`}
                warning={w}
                canReview={canReview}
                editing={editing}
                busy={busy === w.id}
                blocked={busy !== null && busy !== w.id}
                onConfirm={() => confirm(w)}
                onReject={note => reject(w, note)}
                onReopen={() => reopen(w)}
              />
            ))}
          </ul>
        </section>
      )}
    </>
  )
}

/* Which notes are worth an IT expert's attention first: a model failing and
   being worked around, against the merely unusual. */
const HIGH = /fail|fallback|error|timeout/

/* Where in the pipeline a note was raised, from its code. */
function stageOf(code: string): string {
  if (/conflicting|detect/.test(code)) return 'step 2 · detection'
  if (/title_block/.test(code)) return 'step 3 · title block'
  if (/text_region|ocr/.test(code)) return 'step 4 · text OCR'
  if (/refine/.test(code)) return 'step 6 · refine'
  return 'pipeline'
}

function WarningRow({ warning, canReview, editing, busy, blocked, onConfirm, onReject,
                     onReopen }: {
  warning: RevisionWarning
  canReview: boolean
  editing: boolean
  busy: boolean
  /** Another warning's review is in flight. */
  blocked: boolean
  onConfirm: () => void
  onReject: (note: string) => Promise<boolean>
  onReopen: () => void
}) {
  const resolved = warning.status !== 'open'
  const [rejecting, setRejecting] = useState(false)
  const [note, setNote] = useState('')
  const disabled = busy || blocked || editing

  async function submitReject() {
    if (await onReject(note)) {
      setRejecting(false)
      setNote('')
    }
  }

  return (
    <li data-status={warning.status} className="flex flex-wrap items-start gap-x-3 gap-y-1.5 px-5 py-3.5">
      <div className="min-w-0 flex-1">
        <div className={cn('flex items-start gap-1.5 text-[13.5px]',
          resolved ? 'text-muted-foreground' : 'text-secondary-foreground')}>
          {warning.status === 'rejected'
            ? <CircleXIcon className="mt-0.5 size-3.5 shrink-0 text-destructive" />
            : resolved && <CircleCheckIcon className="mt-0.5 size-3.5 shrink-0 text-chart-2" />}
          <span>{warningTitle(warning)}</span>
        </div>

        {resolved && (
          <div className="mt-0.5 text-[11px] text-muted-foreground">
            {STATUS_LABELS[warning.status]}
            {warning.resolved_by && ` · ${warning.resolved_by}`}
            {warning.resolved_at && ` · ${enDateTime(warning.resolved_at)}`}
            {warning.note && ` · “${warning.note}”`}
          </div>
        )}

        <div className="mt-0.5 flex gap-3">
          <Collapsible>
            <CollapsibleTrigger className="text-[11.5px] text-muted-foreground hover:underline">
              Details
            </CollapsibleTrigger>
            <CollapsibleContent>
              <div className="text-start font-mono text-[10.5px] break-words text-muted-foreground">
                {warning.message}
              </div>
            </CollapsibleContent>
          </Collapsible>
          <button
            type="button"
            className="self-start text-[12px] font-medium text-primary hover:underline"
            onClick={() => document.getElementById(`sec-${warningSection(warning.code)}`)
              ?.scrollIntoView({ behavior: 'smooth', block: 'start' })}
          >
            Show on page
          </button>
        </div>

        {rejecting && !resolved && (
          <form
            className="mt-2 flex flex-wrap items-center gap-1.5"
            onSubmit={e => { e.preventDefault(); submitReject() }}
          >
            <Input
              value={note}
              onChange={e => setNote(e.target.value)}
              placeholder="Why (optional)"
              aria-label="Reason for rejecting"
              className="h-8 max-w-[280px] flex-1 text-[12px]"
              maxLength={2000}
              autoFocus
            />
            <Button type="submit" size="sm" variant="destructive" disabled={disabled}>
              <Undo2Icon />
              {warning.rejectable ? 'Take the change back' : 'Reject the warning'}
            </Button>
            <Button type="button" size="sm" variant="ghost" disabled={busy}
              onClick={() => { setRejecting(false); setNote('') }}>
              Cancel
            </Button>
          </form>
        )}
      </div>

      {canReview && (
        <div className="flex shrink-0 items-center gap-1.5">
          {busy && <Spinner />}
          {!resolved && !rejecting && (
            <>
              <Button size="sm" variant="outline" onClick={onConfirm} disabled={disabled}
                className="border-success/40 bg-success-subtle text-success-text hover:bg-success-subtle hover:text-success-text">
                <CheckIcon />
                Confirm
              </Button>
              {/* Every warning can be rejected: one that reports a change has it
                  taken back, one that only flags a rule just closes as rejected. */}
              <Button size="sm" variant="outline" onClick={() => setRejecting(true)} disabled={disabled}>
                <CircleXIcon />
                Reject
              </Button>
            </>
          )}
          {resolved && (
            <Button size="sm" variant="ghost" onClick={onReopen} disabled={disabled}>
              <RotateCcwIcon />
              Reopen
            </Button>
          )}
        </div>
      )}
    </li>
  )
}
