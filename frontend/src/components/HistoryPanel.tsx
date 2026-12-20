import { ChevronDownIcon, HistoryIcon } from 'lucide-react'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { enDateTime, num, plainNumber } from '@/lib/format'
import { DOCUMENT_FIELD_LABELS as FIELD_LABELS, describeValue, mergeHistory } from '@/lib/history'
import { ACTION_LABELS, warningLabel } from '@/lib/warnings'
import type { RevisionEdit, RevisionEditChange, WarningReview } from '../types'

/* ═══════════════════════════════════════════════════════════════════════════
   Everything people did to this sheet, newest first, in one list:

     edits     saved from this page, a reset to the pipeline's output, and a
               change taken back by rejecting its warning (or put back by
               reopening it) - each with the fields it changed, before → after;
     reviews   who confirmed, corrected, rejected or reopened which warning.

   An edit and the warnings it closed share a timestamp; the edit is listed
   first, so it reads as the cause.
   ═══════════════════════════════════════════════════════════════════════════ */

const EDIT_VERBS: Record<RevisionEdit['action'], string> = {
  edit: 'edited',
  reset: 'restored the original output',
  reject: 'rejected a change',
  unreject: 'put a rejected change back',
  reprocess: 'processed the sheet again, replacing its corrections',
  delete: 'deleted this revision',
}

/* A drawing number reads without its dashes here too, like everywhere else. */
const NUMBER_FIELDS = new Set(['drawing_number'])

function Change({ change }: { change: RevisionEditChange }) {
  const shown = (value: unknown, other: unknown) => {
    const text = describeValue(value, other)
    return NUMBER_FIELDS.has(change.field) && text !== '—' ? plainNumber(text) : text
  }
  return (
    <li className="text-[11.5px]">
      <span className="text-muted-foreground">{FIELD_LABELS[change.field] ?? change.field}: </span>
      <span className="sr-only">before: </span>
      <span className="whitespace-pre-line line-through decoration-muted-foreground/60">
        {shown(change.before, change.after)}
      </span>
      <span aria-hidden>{' → '}</span>
      <span className="sr-only">, after: </span>
      <span className="whitespace-pre-line">{shown(change.after, change.before)}</span>
    </li>
  )
}

export default function HistoryPanel({ reviews, edits }: {
  reviews: WarningReview[]
  edits: RevisionEdit[]
}) {
  const entries = mergeHistory(reviews, edits)
  if (!entries.length) return null

  return (
    <Collapsible className="overflow-hidden rounded-xl border border-border bg-card shadow-xs">
      <CollapsibleTrigger className="group flex w-full items-center gap-2.5 px-5 py-3.5 text-[15px] font-bold">
        <HistoryIcon className="size-4 text-muted-foreground" />
        History
        <span className="min-w-6 rounded-full bg-secondary px-1.5 text-[11.5px] font-semibold text-muted-foreground">{num(entries.length)}</span>
        <ChevronDownIcon className="ms-auto size-4 text-muted-foreground transition-transform group-data-[state=open]:rotate-180" />
      </CollapsibleTrigger>
      <CollapsibleContent>
        <ol aria-label="History" className="m-0 flex list-none flex-col gap-3 border-t border-border px-5 py-4">
          {entries.map(entry => entry.kind === 'edit'
            ? <EditEntry key={entry.key} edit={entry.edit} />
            : <ReviewEntry key={entry.key} review={entry.review} />)}
        </ol>
      </CollapsibleContent>
    </Collapsible>
  )
}

function Who({ name, username }: { name: string | null; username: string | null }) {
  return <span className="font-semibold">{name || username || 'Deleted user'}</span>
}

function EditEntry({ edit }: { edit: RevisionEdit }) {
  const fields = edit.changes.map(c => FIELD_LABELS[c.field] ?? c.field)
  return (
    <li data-kind="edit" className="relative ps-4 text-[13px] before:absolute before:start-0 before:top-2 before:size-2 before:rounded-full before:bg-purple">
      <div>
        <Who name={edit.user_full_name} username={edit.username} />
        {' '}{EDIT_VERBS[edit.action]}
        {edit.warning_code && (
          <span className="text-secondary-foreground">{' — '}{warningLabel(edit.warning_code)}</span>
        )}
        {(edit.action === 'edit' || edit.action === 'reprocess') && fields.length > 0 && (
          <span className="text-secondary-foreground">{`: ${fields.join(', ')}`}</span>
        )}
      </div>
      <div className="text-[11px] text-muted-foreground">{enDateTime(edit.created_at)}</div>
      {edit.note && <div className="text-[11.5px] text-muted-foreground">“{edit.note}”</div>}
      {edit.changes.length > 0 && (
        <Collapsible>
          <CollapsibleTrigger className="text-[10.5px] text-muted-foreground hover:underline">
            Changes
          </CollapsibleTrigger>
          <CollapsibleContent>
            <ul className="mt-1 flex flex-col gap-0.5 border-s-2 border-border ps-2">
              {edit.changes.map(c => <Change key={c.field} change={c} />)}
            </ul>
          </CollapsibleContent>
        </Collapsible>
      )}
    </li>
  )
}

function ReviewEntry({ review }: { review: WarningReview }) {
  return (
    <li data-kind="review" className="relative ps-4 text-[13px] before:absolute before:start-0 before:top-2 before:size-2 before:rounded-full before:bg-success">
      <div>
        <Who name={review.user_full_name} username={review.username} />
        {' '}{ACTION_LABELS[review.action]}{' — '}
        <span className="text-secondary-foreground">
          {warningLabel(review.warning_code, review.warning_message)}
        </span>
      </div>
      <div className="text-[11px] text-muted-foreground">
        {enDateTime(review.created_at)}
        {!review.current && ' · from an earlier processing of this sheet'}
      </div>
      {review.note && <div className="text-[11.5px] text-muted-foreground">“{review.note}”</div>}
    </li>
  )
}
