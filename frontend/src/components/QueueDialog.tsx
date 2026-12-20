import { useCallback, useEffect, useState } from 'react'
import { Clock, FileImage, Loader2, Trash2 } from 'lucide-react'
import { toast } from 'sonner'
import {
  Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Spinner } from '@/components/ui/spinner'
import {
  Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle,
} from '@/components/ui/empty'
import { useIsAdmin } from '@/lib/roles'
import { fa, faAgo, plainNumber } from '@/lib/format'
import type { QueueItem } from '../types'
import { documentsApi, systemApi } from '../services/api'

/* ═══════════════════════════════════════════════════════════════════════════
   صف پردازش — the sheets waiting to be read, opened from the menu's queue card.

   Pending sheets are listed first and can be taken out of the queue: deleting
   the revision removes it before any work is spent. A sheet a worker has already
   picked up (در حال پردازش) is shown greyed out, with no remove button — pulling
   it mid-run would only throw away work in progress.

   Removing is a write, so it is offered to the technical expert and above, the
   same gate the API puts on deleting a revision.
   ═══════════════════════════════════════════════════════════════════════════ */

const SOURCE_FA: Record<string, string> = { upload: 'آپلود', folder: 'پوشه', excel: 'Excel' }

export default function QueueDialog({ open, onOpenChange, onChanged }: {
  open: boolean
  onOpenChange: (open: boolean) => void
  /** Called after a removal, so the menu's count can refresh at once. */
  onChanged?: () => void
}) {
  const isAdmin = useIsAdmin()
  const [items, setItems] = useState<QueueItem[]>([])
  const [pending, setPending] = useState(0)
  const [processing, setProcessing] = useState(0)
  const [loading, setLoading] = useState(true)
  const [removing, setRemoving] = useState<Set<string>>(new Set())

  const load = useCallback(() => {
    setLoading(true)
    systemApi.queue()
      .then(r => { setItems(r.data.items); setPending(r.data.pending); setProcessing(r.data.processing) })
      .catch(() => toast.error('دریافت فهرست صف ناموفق بود'))
      .finally(() => setLoading(false))
  }, [])

  useEffect(() => { if (open) load() }, [open, load])

  const remove = async (item: QueueItem) => {
    setRemoving(prev => new Set(prev).add(item.uuid))
    try {
      await documentsApi.removeRevision(item.uuid)
      setItems(prev => prev.filter(i => i.uuid !== item.uuid))
      setPending(n => Math.max(0, n - 1))
      toast.success('برگه از صف پردازش حذف شد')
      onChanged?.()
    } catch {
      toast.error('حذف برگه از صف ناموفق بود')
    } finally {
      setRemoving(prev => { const next = new Set(prev); next.delete(item.uuid); return next })
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-xl">
        <DialogHeader>
          <DialogTitle>صف پردازش</DialogTitle>
          <DialogDescription>
            {fa(pending)} برگه در انتظار
            {processing > 0 && ` · ${fa(processing)} در حال پردازش`}
          </DialogDescription>
        </DialogHeader>

        {loading ? (
          <div className="grid place-items-center py-12"><Spinner className="size-6" /></div>
        ) : items.length === 0 ? (
          <Empty className="py-10">
            <EmptyHeader>
              <EmptyMedia variant="icon"><Clock /></EmptyMedia>
              <EmptyTitle>صف خالی است</EmptyTitle>
              <EmptyDescription>همهٔ برگه‌های واردشده پردازش شده‌اند.</EmptyDescription>
            </EmptyHeader>
          </Empty>
        ) : (
          <ul className="m-0 flex max-h-[60vh] list-none flex-col gap-1 overflow-y-auto p-0">
            {items.map(item => {
              const isProcessing = item.status === 'processing'
              return (
                <li key={item.uuid}
                  className="flex items-center gap-3 rounded-lg border border-border px-3 py-2.5">
                  <span className="grid size-9 shrink-0 place-items-center rounded-md border border-border bg-muted/40 text-muted-foreground">
                    <FileImage className="size-4" />
                  </span>
                  <div className="min-w-0 flex-1" dir="ltr">
                    <div className="truncate text-[13px] font-medium text-foreground" title={item.source_filename || item.uuid}>
                      {item.source_filename || plainNumber(item.display_number) || '—'}
                    </div>
                    <div className="truncate text-[11px] text-muted-foreground" dir="rtl">
                      {isProcessing
                        ? <span className="inline-flex items-center gap-1"><Loader2 className="size-3 animate-spin" /> در حال پردازش</span>
                        : <span>در انتظار · {faAgo(item.created_at)}</span>}
                      {item.source?.kind && ` · ${SOURCE_FA[item.source.kind] ?? item.source.kind}`}
                    </div>
                  </div>
                  {isAdmin && !isProcessing && (
                    <Button variant="ghost" size="icon" aria-label="حذف از صف"
                      disabled={removing.has(item.uuid)} onClick={() => remove(item)}
                      className="shrink-0 text-muted-foreground hover:text-danger">
                      {removing.has(item.uuid) ? <Spinner className="size-4" /> : <Trash2 className="size-4" />}
                    </Button>
                  )}
                </li>
              )
            })}
          </ul>
        )}
      </DialogContent>
    </Dialog>
  )
}
