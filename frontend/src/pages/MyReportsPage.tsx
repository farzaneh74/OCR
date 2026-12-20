import { useCallback, useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { FileImage, FileText, MessageSquare, Paperclip, Plus, Search, Send, X } from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { Spinner } from '@/components/ui/spinner'
import { Textarea } from '@/components/ui/textarea'
import { Chip, Segmented } from '@/components/controls'
import { PageHeader } from '@/components/page'
import { Pill } from '@/components/pill'
import { DrawingNumber } from '@/components/drawing-number'
import { errorMessage } from '@/lib/errors'
import { faAgo, faBytes, plainNumber } from '@/lib/format'
import { REPORT_CATEGORIES, REPORT_STATUS, categoryLabel, reasonLabel } from '@/lib/labels'
import { cn } from '@/lib/utils'
import { reportsApi } from '../services/api'
import type { Report, ReportTarget } from '../types'

/* ═══════════════════════════════════════════════════════════════════════════
   گزارش‌های من — a user's own reports, and a form to file a new one.

   Saw something wrong on a drawing? Report it: which sheet - processed, or one
   the system set aside - what is wrong, and a picture if it helps. Only the
   reporter and the technical experts see a report; the expert's answer comes
   back here, under the report it answers.
   ═══════════════════════════════════════════════════════════════════════════ */

const ATTACHMENT_MAX = 10 * 1024 * 1024

export default function MyReportsPage() {
  const [filter, setFilter] = useState<'all' | 'open' | 'closed'>('all')
  const [items, setItems] = useState<Report[]>([])
  const [counts, setCounts] = useState({ all: 0, open: 0, closed: 0 })
  const [loading, setLoading] = useState(true)
  const formRef = useRef<HTMLDivElement>(null)

  const load = useCallback(() => {
    setLoading(true)
    reportsApi.mine(filter)
      .then(r => { setItems(r.data.items); setCounts(r.data.counts) })
      .catch(() => toast.error('دریافت گزارش‌ها ناموفق بود'))
      .finally(() => setLoading(false))
  }, [filter])

  useEffect(() => { load() }, [load])

  const focusForm = () => {
    formRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
    formRef.current?.querySelector('input')?.focus()
  }

  return (
    <div className="flex h-full min-h-0 flex-col">
      <PageHeader
        title="گزارش‌های من"
        subtitle="ایرادی در یک نقشه دیدید؟ گزارش بدهید — گزارش‌ها را فقط خودتان و مدیر سامانه می‌بینید"
        actions={<Button size="lg" onClick={focusForm}><Plus /> گزارش تازه</Button>}
      />
      <div className="scrollport min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto grid max-w-[1400px] items-start gap-5 px-7 pt-6 pb-14 xl:grid-cols-[minmax(0,1fr)_400px]">
          <div>
            <div className="mb-4 flex flex-wrap gap-2">
              <Chip active={filter === 'all'} count={counts.all} onClick={() => setFilter('all')}>همه</Chip>
              <Chip active={filter === 'open'} count={counts.open} onClick={() => setFilter('open')}>باز</Chip>
              <Chip active={filter === 'closed'} count={counts.closed} onClick={() => setFilter('closed')}>بسته‌شده</Chip>
            </div>
            <section className="overflow-hidden rounded-xl border border-border bg-card shadow-xs">
              {loading ? (
                <div className="flex flex-col gap-3 p-5">{[0, 1, 2].map(i => <Skeleton key={i} className="h-16" />)}</div>
              ) : items.length === 0 ? (
                <div className="px-5 py-14 text-center text-[13px] text-muted-foreground">
                  {filter === 'all' ? 'هنوز گزارشی نفرستاده‌اید.' : 'گزارشی در این دسته نیست.'}
                </div>
              ) : (
                <table className="w-full text-[13px]">
                  <thead>
                    <tr className="bg-muted/50 text-[12px] text-muted-foreground">
                      <th className="w-28 px-5 py-2.5 text-start font-medium">گزارش</th>
                      <th className="w-48 px-3 py-2.5 text-start font-medium">سند</th>
                      <th className="px-3 py-2.5 text-start font-medium">موضوع</th>
                      <th className="w-32 px-5 py-2.5 text-start font-medium">وضعیت</th>
                    </tr>
                  </thead>
                  <tbody className="stagger">
                    {items.map(r => (
                      <tr key={r.id} className="border-t border-border align-top">
                        <td className="px-5 py-4">
                          <DrawingNumber className="font-bold">{r.code}</DrawingNumber>
                          <div className="text-[11.5px] text-muted-foreground">{faAgo(r.created_at)}</div>
                        </td>
                        <td className="px-3 py-4">
                          {r.document_uuid
                            ? <Link to={`/documents/${r.document_uuid}`} className="hover:text-primary">
                                <DrawingNumber className="block font-semibold">{plainNumber(r.document_number)}</DrawingNumber>
                              </Link>
                            : <DrawingNumber className="block font-semibold">{plainNumber(r.document_number) || r.source_filename || '—'}</DrawingNumber>}
                          <SheetStatePill state={r.sheet_state} />
                        </td>
                        <td className="px-3 py-4">
                          <div className="font-semibold">{categoryLabel(r.category)}</div>
                          {r.description && <div className="mt-0.5 text-[12px] text-muted-foreground">{r.description}</div>}
                          {r.reply && (
                            <div className="mt-2.5 flex items-start gap-2 rounded-lg bg-accent/60 px-3 py-2 text-[12.5px]">
                              <MessageSquare className="mt-0.5 size-4 shrink-0 text-primary" />
                              <span><b>پاسخ مدیر سامانه:</b> {r.reply}</span>
                            </div>
                          )}
                        </td>
                        <td className="px-5 py-4"><Pill dot tone={REPORT_STATUS[r.status].tone}>{REPORT_STATUS[r.status].label}</Pill></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              )}
            </section>
          </div>

          <div ref={formRef} className="xl:sticky xl:top-0">
            <NewReportForm onSent={() => { setFilter('all'); load() }} />
          </div>
        </div>
      </div>
    </div>
  )
}

/* The sheet's own state, beside a report — processed, set aside, or still in
   the pipeline. */
function SheetStatePill({ state }: { state: Report['sheet_state'] }) {
  if (state === 'ready') return <Pill tone="success" className="mt-1">پردازش‌شده</Pill>
  if (state === 'rejected') return <Pill tone="danger" className="mt-1">کنارگذاشته‌شده</Pill>
  if (state === 'processing') return <Pill tone="info" className="mt-1">در حال پردازش</Pill>
  return null
}

function NewReportForm({ onSent }: { onSent: () => void }) {
  const [kind, setKind] = useState<'all' | 'processed' | 'rejected'>('all')
  const [q, setQ] = useState('')
  const [targets, setTargets] = useState<ReportTarget[]>([])
  const [searching, setSearching] = useState(false)
  const [target, setTarget] = useState<ReportTarget | null>(null)
  const [category, setCategory] = useState('wrong_data')
  const [description, setDescription] = useState('')
  const [files, setFiles] = useState<File[]>([])
  const [sending, setSending] = useState(false)
  const fileInput = useRef<HTMLInputElement>(null)

  // Typing searches; an older answer never paints over a newer question.
  useEffect(() => {
    let current = true
    setSearching(true)
    const timer = setTimeout(() => {
      reportsApi.targets(q.trim(), kind)
        .then(r => { if (current) setTargets(r.data) })
        .catch(() => { if (current) setTargets([]) })
        .finally(() => { if (current) setSearching(false) })
    }, 250)
    return () => { current = false; clearTimeout(timer) }
  }, [q, kind])

  const reset = () => {
    setTarget(null); setQ(''); setCategory('wrong_data'); setDescription(''); setFiles([])
  }

  const addFiles = (list: FileList | null) => {
    const picked = Array.from(list ?? [])
    const tooBig = picked.filter(f => f.size > ATTACHMENT_MAX)
    if (tooBig.length) toast.error(`بزرگ‌تر از ۱۰ مگابایت: ${tooBig.map(f => f.name).join('، ')}`)
    setFiles(prev => [...prev, ...picked.filter(f => f.size <= ATTACHMENT_MAX)].slice(0, 5))
  }

  const send = async () => {
    if (!target) { toast.error('نقشه‌ای را که گزارش درباره‌ی آن است انتخاب کنید'); return }
    if (category === 'other' && !description.trim()) { toast.error('بنویسید چه چیزی اشتباه است'); return }
    setSending(true)
    try {
      await reportsApi.create({
        category, description: description.trim(), files,
        document_uuid: target.document_uuid, revision_uuid: target.revision_uuid,
      })
      toast.success('گزارش فرستاده شد')
      reset()
      onSent()
    } catch (e) {
      toast.error(errorMessage(e, 'فرستادن گزارش ناموفق بود'))
    } finally {
      setSending(false)
    }
  }

  return (
    <section className="overflow-hidden rounded-xl border border-border bg-card shadow-md">
      <div className="border-b border-border px-5 py-4">
        <h2 className="m-0 text-[15px] font-bold">گزارش تازه</h2>
        <p className="m-0 mt-1 text-[12px] text-muted-foreground">درباره‌ی هر نقشه — پردازش‌شده یا کنارگذاشته‌شده</p>
      </div>
      <div className="flex flex-col gap-4 px-5 py-4">
        <div>
          <div className="mb-2 text-[13px] font-bold">نقشه</div>
          <Segmented className="flex w-full [&>button]:flex-1 [&>button]:justify-center" value={kind} onChange={setKind}
            ariaLabel="نوع نقشه" options={[
              { value: 'all', label: 'همه' },
              { value: 'processed', label: 'پردازش‌شده' },
              { value: 'rejected', label: 'کنارگذاشته‌شده' },
            ]} />
          <div className="relative mt-2.5">
            <Search className="pointer-events-none absolute start-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
            <Input value={q} onChange={e => setQ(e.target.value)} dir="auto" aria-label="جست‌وجوی نقشه"
              placeholder="شماره نقشه یا نام فایل…" className="ps-9" />
            {searching && <Spinner className="absolute end-3 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />}
          </div>
          <ul className="m-0 mt-2 max-h-56 list-none overflow-y-auto rounded-lg border border-border p-0" role="listbox"
            aria-label="نقشه‌ها">
            {targets.length === 0 && !searching && (
              <li className="px-4 py-4 text-center text-[12px] text-muted-foreground">نقشه‌ای پیدا نشد</li>
            )}
            {targets.map(t => {
              const on = target?.document_uuid === t.document_uuid && target?.revision_uuid === t.revision_uuid
              return (
                <li key={t.document_uuid ?? t.revision_uuid} role="option" aria-selected={on}>
                  <button type="button" onClick={() => setTarget(t)}
                    className={cn('flex w-full items-center gap-3 border-b border-border px-3.5 py-2.5 text-start last:border-b-0 hover:bg-muted/60',
                      on && 'bg-accent hover:bg-accent')}>
                    {t.kind === 'document' ? <FileText className="size-4 shrink-0 text-primary" /> : <FileImage className="size-4 shrink-0 text-muted-foreground" />}
                    <span className="min-w-0 flex-1">
                      <DrawingNumber className="block truncate text-[13px] font-bold">{t.kind === 'document' ? plainNumber(t.number) : t.number}</DrawingNumber>
                      <span className="block truncate text-[11.5px] text-muted-foreground" dir="auto">
                        {t.title || (t.reason ? `کادر عنوان: ${reasonLabel(t.reason)}` : '')}
                      </span>
                    </span>
                    <Pill tone={t.sheet_state === 'ready' ? 'success' : 'danger'}>
                      {t.sheet_state === 'ready' ? 'پردازش‌شده' : 'کنارگذاشته‌شده'}
                    </Pill>
                  </button>
                </li>
              )
            })}
          </ul>
        </div>

        <div>
          <div className="mb-2 text-[13px] font-bold">موضوع</div>
          <div className="flex flex-wrap gap-2" role="radiogroup" aria-label="موضوع">
            {REPORT_CATEGORIES.map(c => (
              <Chip key={c.key} active={category === c.key} onClick={() => setCategory(c.key)}>{c.label}</Chip>
            ))}
          </div>
        </div>

        <label className="flex flex-col gap-2 text-[13px] font-bold">
          توضیح
          <Textarea value={description} onChange={e => setDescription(e.target.value)} rows={3} maxLength={4000}
            placeholder="چه چیزی اشتباه است، و کجای نقشه؟" className="field-sizing-fixed font-normal" />
        </label>

        <div>
          <div className="mb-2 text-[13px] font-bold">پیوست <span className="font-normal text-muted-foreground">(اختیاری)</span></div>
          <input ref={fileInput} type="file" multiple hidden onChange={e => { addFiles(e.target.files); e.target.value = '' }} />
          <button type="button" onClick={() => fileInput.current?.click()}
            className="flex w-full items-center gap-2 rounded-lg border border-dashed border-input px-3.5 py-3 text-[12.5px] text-muted-foreground hover:border-primary hover:text-primary">
            <Paperclip className="size-4" /> تصویر یا فایل — تا ۱۰ مگابایت
          </button>
          {files.length > 0 && (
            <ul className="m-0 mt-2 flex list-none flex-col gap-1.5 p-0">
              {files.map((f, i) => (
                <li key={i} className="flex items-center gap-2 text-[12px]">
                  <span dir="ltr" className="min-w-0 flex-1 truncate text-start">{f.name}</span>
                  <span className="text-muted-foreground">{faBytes(f.size)}</span>
                  <button type="button" aria-label={`حذف ${f.name}`} onClick={() => setFiles(prev => prev.filter((_, j) => j !== i))}
                    className="text-muted-foreground hover:text-foreground"><X className="size-3.5" /></button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
      <div className="flex gap-2 border-t border-border px-5 py-4">
        <Button size="lg" className="flex-1" onClick={send} disabled={sending}>
          {sending ? <Spinner /> : <Send />} ارسال گزارش
        </Button>
        <Button size="lg" variant="outline" onClick={reset} disabled={sending}>انصراف</Button>
      </div>
    </section>
  )
}
