import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { Camera, Check, Lock, Trash2, UserRound, X } from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Skeleton } from '@/components/ui/skeleton'
import { Spinner } from '@/components/ui/spinner'
import { UserAvatar } from '@/components/controls'
import { Page, PageHeader, Panel } from '@/components/page'
import { Pill } from '@/components/pill'
import { PasswordChecklist } from '@/components/password-rules'
import { DrawingNumber } from '@/components/drawing-number'
import { describeActivity } from '@/lib/activity'
import { errorMessage } from '@/lib/errors'
import { fa, faAgo, faMonthYear } from '@/lib/format'
import { passwordAcceptable, passwordRules } from '@/lib/password'
import { atLeast, roleLabel } from '@/lib/roles'
import { cn } from '@/lib/utils'
import { useAuthStore } from '../store/auth'
import { authApi, usersApi } from '../services/api'
import type { MyActivity } from '../types'

/* ═══════════════════════════════════════════════════════════════════════════
   پروفایل — your own account.

   Your picture, your name and email, your password, what your role lets you
   do, and what you have done lately. The username and the role are the IT
   expert's to change, so they are shown but not editable here.
   ═══════════════════════════════════════════════════════════════════════════ */

/** What each role may do - the API's own lines (require_admin_or_above,
    require_superadmin), said in words. */
const PERMISSIONS: { label: string; floor: 'viewer' | 'admin' | 'superadmin' }[] = [
  { label: 'دیدن و جست‌وجوی اسناد', floor: 'viewer' },
  { label: 'گزارش مشکل یک نقشه', floor: 'viewer' },
  { label: 'ورود اسناد', floor: 'admin' },
  { label: 'اصلاح اطلاعات سند', floor: 'admin' },
  { label: 'بررسی هشدارها', floor: 'admin' },
  { label: 'پردازش دوباره‌ی برگه‌ها', floor: 'admin' },
  { label: 'مدیریت کاربران', floor: 'superadmin' },
  { label: 'پایش و وضعیت سرویس‌ها', floor: 'superadmin' },
]

export default function ProfilePage() {
  const { user, setUser } = useAuthStore()
  const [activity, setActivity] = useState<MyActivity | null>(null)
  const [fullName, setFullName] = useState(user?.full_name ?? '')
  const [email, setEmail] = useState(user?.email ?? '')
  const [saving, setSaving] = useState(false)
  const [uploading, setUploading] = useState(false)
  const fileInput = useRef<HTMLInputElement>(null)

  useEffect(() => {
    usersApi.activity().then(r => setActivity(r.data)).catch(() => {})
  }, [])
  useEffect(() => { setFullName(user?.full_name ?? ''); setEmail(user?.email ?? '') }, [user?.id])

  const dirty = fullName !== (user?.full_name ?? '') || email !== (user?.email ?? '')

  const saveInfo = async () => {
    setSaving(true)
    try {
      const { data } = await usersApi.updateMe({ full_name: fullName.trim() || null, email: email.trim() || null })
      setUser(data)
      toast.success('اطلاعات شما ذخیره شد')
    } catch (e) {
      toast.error(errorMessage(e, 'ذخیره ناموفق بود'))
    } finally {
      setSaving(false)
    }
  }

  const setAvatar = async (file: File | undefined) => {
    if (!file) return
    setUploading(true)
    try {
      const { data } = await usersApi.setAvatar(file)
      setUser(data)
      toast.success('تصویر شما عوض شد')
    } catch (e) {
      toast.error(errorMessage(e, 'تغییر تصویر ناموفق بود'))
    } finally {
      setUploading(false)
    }
  }

  const removeAvatar = async () => {
    try {
      const { data } = await usersApi.removeAvatar()
      setUser(data)
    } catch (e) {
      toast.error(errorMessage(e, 'حذف تصویر ناموفق بود'))
    }
  }

  const name = user?.full_name || user?.username || ''

  return (
    <Page maxWidth="max-w-[1180px]" header={<PageHeader title="پروفایل" subtitle="حساب کاربری شما" />}>
      {/* ── Cover ──────────────────────────────────────────────────────── */}
      <section className="overflow-hidden rounded-xl border border-border bg-card shadow-xs">
        <div className="blueprint-grid relative h-36 overflow-hidden">
          <img src="/images/elevation-ghost-wide.png" alt="" aria-hidden
            className="pointer-events-none absolute -top-6 end-12 h-[150%] w-auto opacity-50" />
        </div>
        <div className="flex flex-wrap items-end gap-5 px-7 pb-5">
          <div className="relative -mt-14">
            <UserAvatar name={name} url={user?.avatar_url} size={112} solid
              className="border-4 border-card shadow-md" />
            <button type="button" aria-label="تغییر تصویر" onClick={() => fileInput.current?.click()}
              className="absolute bottom-1 start-1 grid size-8 place-items-center rounded-full border-2 border-card bg-foreground text-background">
              {uploading ? <Spinner className="size-3.5" /> : <Camera className="size-3.5" />}
            </button>
          </div>
          <div className="min-w-0 flex-1 pt-3">
            <div className="flex flex-wrap items-center gap-2">
              <h2 className="m-0 text-[20px] font-bold">{name}</h2>
              <Pill tone="neutral">{roleLabel(user?.role)}</Pill>
              {user?.is_active && <Pill dot tone="success" className="rounded-full bg-success-subtle px-2 py-0.5">فعال</Pill>}
            </div>
            <div className="mt-1 text-[13px] text-muted-foreground">
              <span dir="ltr">{user?.username}</span>
              {user?.email && <> · <span dir="ltr">{user.email}</span></>}
            </div>
          </div>
          <div className="flex gap-2">
            <input ref={fileInput} type="file" accept="image/png,image/jpeg,image/webp,image/gif" hidden
              onChange={e => { setAvatar(e.target.files?.[0]); e.target.value = '' }} />
            <Button variant="outline" onClick={() => fileInput.current?.click()} disabled={uploading}>
              <Camera /> تغییر تصویر
            </Button>
            {user?.avatar_url && (
              <Button variant="outline" size="icon" aria-label="حذف تصویر" onClick={removeAvatar}
                className="text-danger-text hover:text-danger-text"><Trash2 /></Button>
            )}
          </div>
        </div>
        <dl className="m-0 grid grid-cols-2 border-t border-border md:grid-cols-4">
          {[
            ['آخرین ورود', user?.last_login_at ? faAgo(user.last_login_at) : '—'],
            ['اصلاح‌های من', activity ? `${fa(activity.edits)} اصلاح` : null],
            ['هشدارهای بررسی‌شده', activity ? `${fa(activity.reviews)} هشدار` : null],
            ['عضو از', user?.created_at ? faMonthYear(user.created_at) : '—'],
          ].map(([label, value], i) => (
            <div key={i} className={cn('px-7 py-4', i > 0 && 'md:border-s md:border-border', i % 2 === 1 && 'border-s border-border md:border-s')}>
              <dt className="text-[12px] text-muted-foreground">{label}</dt>
              <dd className="m-0 mt-1 text-[15px] font-bold">{value ?? <Skeleton className="h-5 w-20" />}</dd>
            </div>
          ))}
        </dl>
      </section>

      <div className="mt-5 grid items-start gap-5 lg:grid-cols-2">
        {/* ── Personal information ───────────────────────────────────────── */}
        <Panel
          title={<span className="flex items-center gap-2.5"><span className="grid size-9 place-items-center rounded-lg bg-accent text-primary"><UserRound className="size-4" /></span>اطلاعات شخصی</span>}
          hint="نامی که در سامانه و کنار ویرایش‌هایتان دیده می‌شود"
          footer={
            <div className="flex gap-2">
              <Button size="lg" onClick={saveInfo} disabled={!dirty || saving}>{saving && <Spinner />} ذخیره</Button>
              <Button size="lg" variant="ghost" disabled={!dirty || saving}
                onClick={() => { setFullName(user?.full_name ?? ''); setEmail(user?.email ?? '') }}>انصراف</Button>
            </div>
          }
          bodyClassName="grid gap-4 border-t border-border px-5 py-5 sm:grid-cols-2">
          <label className="flex flex-col gap-1.5 text-[13px] font-medium">
            نام و نام خانوادگی
            <Input value={fullName} onChange={e => setFullName(e.target.value)} maxLength={128} />
          </label>
          <label className="flex flex-col gap-1.5 text-[13px] font-medium">
            ایمیل
            <Input type="email" dir="ltr" value={email} onChange={e => setEmail(e.target.value)} />
          </label>
          <label className="flex flex-col gap-1.5 text-[13px] font-medium">
            نام کاربری
            <Input dir="ltr" value={user?.username ?? ''} disabled className="bg-muted" />
          </label>
          <label className="flex flex-col gap-1.5 text-[13px] font-medium">
            نقش
            <Input value={roleLabel(user?.role)} disabled className="bg-muted" />
          </label>
          <p className="m-0 text-[12px] text-muted-foreground sm:col-span-2">
            نام کاربری و نقش را فقط مدیر سامانه می‌تواند تغییر دهد.
          </p>
        </Panel>

        <PasswordPanel username={user?.username} changedAt={activity?.password_changed_at ?? user?.password_changed_at} />

        {/* ── My recent work ─────────────────────────────────────────────── */}
        <Panel title="فعالیت‌های اخیر من" bodyClassName="border-t border-border px-5 py-2">
          {!activity ? <Skeleton className="my-3 h-24" /> : activity.recent.length === 0 ? (
            <div className="py-6 text-center text-[12.5px] text-muted-foreground">هنوز فعالیتی ثبت نشده است.</div>
          ) : (
            <ul className="m-0 list-none divide-y divide-border p-0">
              {activity.recent.map((entry, i) => {
                const line = describeActivity(entry, { self: true })
                return (
                  <li key={i} className="flex items-center gap-3 py-3 text-[13px]">
                    <span className={cn('size-2 shrink-0 rounded-full',
                      entry.kind === 'review' ? 'bg-success' : entry.action === 'reset' ? 'bg-orange' : 'bg-primary')} aria-hidden />
                    <span className="min-w-0 flex-1">
                      <span className="text-secondary-foreground">{line.text}</span>{' '}
                      {line.target && (entry.document_uuid
                        ? <Link to={`/documents/${entry.document_uuid}`} className="hover:text-primary">
                            <DrawingNumber className="font-bold">{line.target}</DrawingNumber>
                          </Link>
                        : <DrawingNumber className="font-bold">{line.target}</DrawingNumber>)}
                    </span>
                    <span className="shrink-0 text-[12px] text-muted-foreground">{faAgo(entry.created_at)}</span>
                  </li>
                )
              })}
            </ul>
          )}
        </Panel>

        {/* ── What the role allows ───────────────────────────────────────── */}
        <Panel title="دسترسی‌های نقش شما" action={<Pill tone="neutral">{roleLabel(user?.role)}</Pill>}
          bodyClassName="border-t border-border px-5 py-4">
          <ul className="m-0 grid list-none gap-x-6 gap-y-3 p-0 sm:grid-cols-2">
            {PERMISSIONS.map(p => {
              const allowed = atLeast(user?.role, p.floor)
              return (
                <li key={p.label} className={cn('flex items-center gap-2 text-[13px]', !allowed && 'text-muted-foreground')}>
                  {allowed ? <Check className="size-4 text-success" /> : <X className="size-4 text-subtle-foreground" />}
                  {p.label}
                  <span className="sr-only">{allowed ? '(دارد)' : '(ندارد)'}</span>
                </li>
              )
            })}
          </ul>
        </Panel>
      </div>
    </Page>
  )
}

function PasswordPanel({ username, changedAt }: { username?: string; changedAt?: string | null }) {
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [repeat, setRepeat] = useState('')
  const [saving, setSaving] = useState(false)
  const rules = passwordRules(next, username)
  const ok = !!current && passwordAcceptable(rules) && next === repeat

  const change = async () => {
    if (next !== repeat) { toast.error('تکرار رمز جدید با خودش یکی نیست'); return }
    setSaving(true)
    try {
      await authApi.changePassword(current, next)
      toast.success('رمز عبور با موفقیت تغییر کرد')
      setCurrent(''); setNext(''); setRepeat('')
    } catch (e) {
      toast.error(errorMessage(e, 'تغییر رمز ناموفق بود'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Panel
      title={<span className="flex items-center gap-2.5"><span className="grid size-9 place-items-center rounded-lg bg-orange-subtle text-orange-text"><Lock className="size-4" /></span>رمز عبور</span>}
      hint={changedAt ? `آخرین تغییر: ${faAgo(changedAt)}` : undefined}
      footer={<Button size="lg" variant="outline" onClick={change} disabled={!ok || saving}>{saving && <Spinner />} تغییر رمز</Button>}
      bodyClassName="flex flex-col gap-4 border-t border-border px-5 py-5">
      <label className="flex flex-col gap-1.5 text-[13px] font-medium">
        رمز فعلی
        <Input type="password" value={current} onChange={e => setCurrent(e.target.value)} autoComplete="current-password" />
      </label>
      <div className="grid gap-4 sm:grid-cols-2">
        <label className="flex flex-col gap-1.5 text-[13px] font-medium">
          رمز جدید
          <Input type="password" value={next} onChange={e => setNext(e.target.value)} autoComplete="new-password" />
        </label>
        <label className="flex flex-col gap-1.5 text-[13px] font-medium">
          تکرار رمز جدید
          <Input type="password" value={repeat} onChange={e => setRepeat(e.target.value)} autoComplete="new-password"
            aria-invalid={!!repeat && repeat !== next} />
        </label>
      </div>
      <div className="rounded-xl bg-muted/50 p-4">
        <PasswordChecklist rules={rules} columns={2} />
      </div>
    </Panel>
  )
}
