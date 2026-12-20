import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { History, Search } from 'lucide-react'
import { toast } from 'sonner'
import { Page, PageHeader, Panel } from '@/components/page'
import { Pager } from '@/components/pager'
import { Chip, UserAvatar } from '@/components/controls'
import { DrawingNumber } from '@/components/drawing-number'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import {
  Empty, EmptyDescription, EmptyHeader, EmptyMedia, EmptyTitle,
} from '@/components/ui/empty'
import { describeActivity } from '@/lib/activity'
import { faAgo } from '@/lib/format'
import { systemApi } from '../services/api'
import type { ActivityEntry } from '../types'

/* ═══════════════════════════════════════════════════════════════════════════
   تاریخچه فعالیت — one timeline of everything people have done in the system:
   sheets uploaded (by upload, folder or Excel list), content edited, warnings
   reviewed and corrected, and revisions reprocessed or deleted.

   Every signed-in user may read it. The backend unions the three append-only
   logs — ingest batches, edits, warning reviews — into one feed; this page
   narrows it by kind and searches it by drawing number or by person.
   ═══════════════════════════════════════════════════════════════════════════ */

const PAGE_SIZE = 40

type Kind = 'edit' | 'review' | 'ingest'

export default function ActivityPage() {
  const [items, setItems] = useState<ActivityEntry[]>([])
  const [total, setTotal] = useState(0)
  const [counts, setCounts] = useState({ edit: 0, review: 0, ingest: 0 })
  const [kind, setKind] = useState<Kind | undefined>()
  const [q, setQ] = useState('')
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(1)
  const [loading, setLoading] = useState(true)

  // Debounce the search box so a keystroke is not a request.
  const timer = useRef<ReturnType<typeof setTimeout>>()
  useEffect(() => {
    timer.current = setTimeout(() => { setSearch(q.trim()); setPage(1) }, 350)
    return () => clearTimeout(timer.current)
  }, [q])

  const load = useCallback(() => {
    setLoading(true)
    systemApi.activity({ page, page_size: PAGE_SIZE, kind, q: search || undefined })
      .then(r => { setItems(r.data.items); setTotal(r.data.total); setCounts(r.data.counts) })
      .catch(() => toast.error('دریافت تاریخچه ناموفق بود'))
      .finally(() => setLoading(false))
  }, [page, kind, search])

  useEffect(() => { load() }, [load])

  const pickKind = (k: Kind | undefined) => { setKind(k); setPage(1) }
  const allCount = counts.edit + counts.review + counts.ingest

  return (
    <Page
      header={
        <PageHeader
          title="تاریخچه فعالیت"
          subtitle="هر کاری که در سامانه انجام شده و اینکه چه کسی آن را انجام داده است"
        />
      }
      maxWidth="max-w-[1000px]"
    >
      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-border bg-card px-4 py-3 shadow-xs">
        <Chip active={!kind} count={allCount} onClick={() => pickKind(undefined)}>همه</Chip>
        <Chip active={kind === 'ingest'} count={counts.ingest} onClick={() => pickKind('ingest')}>ورود اسناد</Chip>
        <Chip active={kind === 'edit'} count={counts.edit} onClick={() => pickKind('edit')}>اصلاح‌ها</Chip>
        <Chip active={kind === 'review'} count={counts.review} onClick={() => pickKind('review')}>بررسی‌ها</Chip>
        <div className="relative ms-auto">
          <Search className="pointer-events-none absolute inset-y-0 end-3 my-auto size-4 text-muted-foreground" />
          <Input value={q} onChange={e => setQ(e.target.value)}
            placeholder="جست‌وجوی شماره نقشه یا نام کاربر"
            aria-label="جست‌وجوی تاریخچه"
            className="h-9 w-64 max-w-full pe-9 text-[13px]" />
        </div>
      </div>

      <Panel className="mt-5" bodyClassName="px-5 py-4">
        {loading ? (
          <div className="flex flex-col gap-4">
            {Array.from({ length: 8 }, (_, i) => <Skeleton key={i} className="h-10" />)}
          </div>
        ) : items.length === 0 ? (
          <Empty className="py-14">
            <EmptyHeader>
              <EmptyMedia variant="icon"><History /></EmptyMedia>
              <EmptyTitle>فعالیتی یافت نشد</EmptyTitle>
              <EmptyDescription>
                {search || kind ? 'با این فیلترها چیزی ثبت نشده است.' : 'هنوز فعالیتی در سامانه ثبت نشده است.'}
              </EmptyDescription>
            </EmptyHeader>
          </Empty>
        ) : (
          <ul className="list-scroll m-0 flex list-none flex-col gap-4 p-0">
            {items.map((entry, i) => {
              const line = describeActivity(entry)
              return (
                <li key={`${entry.created_at}-${i}`} className="flex gap-3">
                  <UserAvatar name={line.who} size={32} />
                  <div className="min-w-0 flex-1 text-[12.5px] leading-6">
                    <span className="font-semibold">{line.who}</span>{' '}
                    <span className="text-secondary-foreground">{line.text}</span>{' '}
                    {line.target && (entry.document_uuid
                      ? <Link to={`/documents/${entry.document_uuid}`} className="hover:text-primary">
                          <DrawingNumber className="font-semibold">{line.target}</DrawingNumber>
                        </Link>
                      : <DrawingNumber className="font-semibold">{line.target}</DrawingNumber>)}
                    <div className="text-[11.5px] text-muted-foreground">{faAgo(entry.created_at)}</div>
                  </div>
                </li>
              )
            })}
          </ul>
        )}
        {!loading && items.length > 0 && (
          <div className="mt-4 border-t border-border pt-3">
            <Pager total={total} page={page} perPage={PAGE_SIZE} onChange={setPage} alwaysShow />
          </div>
        )}
      </Panel>
    </Page>
  )
}
