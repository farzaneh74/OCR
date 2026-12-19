import { useMemo, useState } from 'react'
import { useEffect } from 'react'
import { Check, Eye, EyeOff, KeyRound, Plus, Power, Search, Shield, Trash2, UserRound } from 'lucide-react'
import { toast } from 'sonner'
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription,
  AlertDialogFooter, AlertDialogHeader, AlertDialogTitle,
} from '@/components/ui/alert-dialog'
import { Button } from '@/components/ui/button'
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { NativeSelect, NativeSelectOption } from '@/components/ui/native-select'
import { Skeleton } from '@/components/ui/skeleton'
import { Spinner } from '@/components/ui/spinner'
import { UserAvatar } from '@/components/controls'
import { PageHeader } from '@/components/page'
import { Pill } from '@/components/pill'
import { StatTile } from '@/components/stat-tile'
import { errorMessage } from '@/lib/errors'
import { fa, faAgo } from '@/lib/format'
import { atLeast, ROLE_LABELS } from '@/lib/roles'
import { cn } from '@/lib/utils'
import { authApi, usersApi } from '../services/api'
import { useAuthStore } from '../store/auth'
import type { User } from '../types'

/* ═══════════════════════════════════════════════════════════════════════════
   کاربران — who has an account, what they may do, and changing it.

   Only an IT expert (superadmin) changes the roster: adds an account, turns one
   on or off, deletes. A technical expert reaches the page and reads it — the
   controls that would answer 403 are simply not there for them. Anyone, both
   roles, can change their own password from here.

   Hiding a control is tidiness, not access control: `RequireRole` in App.tsx is
   what a typed URL meets, and the API is what decides.
   ═══════════════════════════════════════════════════════════════════════════ */

const ROLE_STYLE: Record<string, string> = {
  superadmin: 'border-primary/40 bg-accent text-primary',
  admin: 'border-border bg-card text-secondary-foreground',
  viewer: 'border-border bg-card text-muted-foreground',
}

export default function UsersPage() {
  const { user: me } = useAuthStore()
  const canManage = atLeast(me?.role, 'superadmin')
  const [users, setUsers] = useState<User[]>([])
  const [loading, setLoading] = useState(true)
  const [q, setQ] = useState('')
  const [roleFilter, setRoleFilter] = useState('')
  const [statusFilter, setStatusFilter] = useState('')
  const [addOpen, setAddOpen] = useState(false)
  const [pwOpen, setPwOpen] = useState(false)
  const [pendingDelete, setPendingDelete] = useState<User | null>(null)
  const [pendingDeactivate, setPendingDeactivate] = useState<User | null>(null)

  const load = async () => {
    // Never silent: "there are no users" and "you were not allowed to ask"
    // must not look the same.
    setLoading(true)
    try {
      const r = await usersApi.list()
      setUsers(r.data)
    } catch (e) {
      toast.error(errorMessage(e, 'دریافت فهرست کاربران ناموفق بود'))
    } finally {
      setLoading(false)
    }
  }
  useEffect(() => { load() }, [])

  const shown = useMemo(() => users.filter(u => {
    const needle = q.trim().toLowerCase()
    if (needle && ![u.full_name, u.username, u.email].some(v => v?.toLowerCase().includes(needle))) return false
    if (roleFilter && u.role !== roleFilter) return false
    if (statusFilter === 'active' && !u.is_active) return false
    if (statusFilter === 'inactive' && u.is_active) return false
    return true
  }), [users, q, roleFilter, statusFilter])

  const setActive = async (u: User, next: boolean) => {
    try {
      const { data } = await usersApi.update(u.id, { is_active: next })
      setUsers(prev => prev.map(x => (x.id === data.id ? data : x)))
      toast.success(data.is_active ? 'کاربر فعال شد' : 'کاربر غیرفعال شد')
    } catch (e) {
      toast.error(errorMessage(e))
    } finally {
      setPendingDeactivate(null)
    }
  }

  const toggleActive = (u: User) => {
    // Turning an account off locks its owner out at once — worth a confirm;
    // turning one back on is harmless, so it happens straight away.
    if (u.is_active) setPendingDeactivate(u)
    else setActive(u, true)
  }

  const remove = async (u: User) => {
    try {
      await usersApi.delete(u.id)
      toast.success(`کاربر «${u.username}» حذف شد`)
      await load()
    } catch (e) {
      toast.error(errorMessage(e))
    } finally {
      setPendingDelete(null)
    }
  }

  const count = (f: (u: User) => boolean) => users.filter(f).length

  return (
    <div className="flex h-full min-h-0 flex-col">
      <PageHeader
        title="کاربران"
        subtitle={canManage ? undefined : 'فقط مشاهده'}
        actions={
          <>
            <Dialog open={pwOpen} onOpenChange={setPwOpen}>
              <DialogTrigger asChild>
                <Button variant="outline" size="lg"><KeyRound /> تغییر رمز عبور</Button>
              </DialogTrigger>
              <DialogContent>
                <ChangeOwnPassword onDone={() => setPwOpen(false)} />
              </DialogContent>
            </Dialog>
            {canManage && (
              <Dialog open={addOpen} onOpenChange={setAddOpen}>
                <DialogTrigger asChild>
                  <Button size="lg"><Plus /> کاربر جدید</Button>
                </DialogTrigger>
                <DialogContent>
                  <AddUserForm
                    onCreated={() => { setAddOpen(false); load() }}
                    onCancel={() => setAddOpen(false)} />
                </DialogContent>
              </Dialog>
            )}
          </>
        }
      />
      <div className="scrollport min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto flex max-w-[1400px] flex-col gap-5 px-7 pt-6 pb-14">
          <div className="grid gap-4 sm:grid-cols-3">
            <StatTile icon={UserRound} tone="primary" label="همه کاربران" value={fa(users.length)} loading={loading} />
            <StatTile icon={Check} tone="success" label="فعال" value={fa(count(u => u.is_active))} loading={loading} />
            <StatTile icon={Shield} tone="purple" label="کارشناس و مدیر" value={fa(count(u => u.role !== 'viewer'))} loading={loading} />
          </div>

          <section className="overflow-hidden rounded-xl border border-border bg-card shadow-xs">
            <div className="flex flex-wrap gap-2 border-b border-border p-4">
              <div className="relative min-w-[220px] flex-1">
                <Search className="pointer-events-none absolute start-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
                <Input value={q} onChange={e => setQ(e.target.value)} placeholder="جست‌وجوی نام، نام کاربری یا ایمیل"
                  aria-label="جست‌وجوی کاربر" className="ps-9" />
              </div>
              <NativeSelect value={roleFilter} onChange={e => setRoleFilter(e.target.value)} aria-label="نقش" className="w-44">
                <NativeSelectOption value="">همه نقش‌ها</NativeSelectOption>
                {(['superadmin', 'admin', 'viewer'] as const).map(r => (
                  <NativeSelectOption key={r} value={r}>{ROLE_LABELS[r]}</NativeSelectOption>
                ))}
              </NativeSelect>
              <NativeSelect value={statusFilter} onChange={e => setStatusFilter(e.target.value)} aria-label="وضعیت" className="w-44">
                <NativeSelectOption value="">همه وضعیت‌ها</NativeSelectOption>
                <NativeSelectOption value="active">فعال</NativeSelectOption>
                <NativeSelectOption value="inactive">غیرفعال</NativeSelectOption>
              </NativeSelect>
            </div>

            {loading ? (
              <div className="flex flex-col gap-3 p-5">{[0, 1, 2, 3].map(i => <Skeleton key={i} className="h-11" />)}</div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-[13px]">
                  <thead>
                    <tr className="bg-muted/50 text-[12px] text-muted-foreground">
                      {['کاربر', 'نام کاربری', 'نقش', 'وضعیت', 'آخرین ورود'].map(h => (
                        <th key={h} className="px-4 py-2.5 text-start font-medium">{h}</th>
                      ))}
                      {canManage && <th className="w-24 px-3 py-2.5"><span className="sr-only">عملیات</span></th>}
                    </tr>
                  </thead>
                  <tbody>
                    {shown.map(u => {
                      const self = u.id === me?.id
                      return (
                        <tr key={u.id} className="border-t border-border">
                          <td className="px-4 py-3">
                            <div className="flex items-center gap-3">
                              <UserAvatar name={u.full_name || u.username} url={u.avatar_url} size={36} solid={self} />
                              <div className="min-w-0">
                                <div className="flex items-center gap-1.5 font-semibold">
                                  {u.full_name || u.username}
                                  {self && <Pill tone="primary" className="h-[18px] px-1.5 text-[10px]">شما</Pill>}
                                </div>
                                <div dir="ltr" className="text-start text-[11.5px] text-muted-foreground">{u.email || '—'}</div>
                              </div>
                            </div>
                          </td>
                          <td className="px-4 py-3" dir="ltr"><span className="block text-end">{u.username}</span></td>
                          <td className="px-4 py-3">
                            <span className={cn('inline-flex h-6 items-center rounded-full border px-2.5 text-[11.5px] font-medium', ROLE_STYLE[u.role])}>
                              {ROLE_LABELS[u.role]}
                            </span>
                          </td>
                          <td className="px-4 py-3">
                            <Pill dot tone={u.is_active ? 'success' : 'danger'}>{u.is_active ? 'فعال' : 'غیرفعال'}</Pill>
                          </td>
                          <td className="px-4 py-3 text-muted-foreground">{u.last_login_at ? faAgo(u.last_login_at) : 'هرگز'}</td>
                          {canManage && (
                            <td className="px-3 py-3">
                              <div className="flex items-center justify-end gap-1">
                                <Button variant="ghost" size="icon-sm" disabled={self} onClick={() => toggleActive(u)}
                                  aria-label={`${u.is_active ? 'غیرفعال کردن' : 'فعال کردن'} ${u.username}`}>
                                  <Power className={u.is_active ? 'text-success-text' : 'text-muted-foreground'} />
                                </Button>
                                <Button variant="ghost" size="icon-sm" disabled={self} onClick={() => setPendingDelete(u)}
                                  aria-label={`حذف ${u.username}`}>
                                  <Trash2 className="text-danger-text" />
                                </Button>
                              </div>
                            </td>
                          )}
                        </tr>
                      )
                    })}
                    {shown.length === 0 && (
                      <tr><td colSpan={canManage ? 6 : 5} className="px-4 py-10 text-center text-muted-foreground">کاربری با این فیلترها نیست.</td></tr>
                    )}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </div>
      </div>

      <AlertDialog open={!!pendingDeactivate} onOpenChange={o => { if (!o) setPendingDeactivate(null) }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>آیا از غیرفعال کردن «{pendingDeactivate?.username}» مطمئنید؟</AlertDialogTitle>
            <AlertDialogDescription>تا دوباره فعال شود نمی‌تواند وارد سامانه شود.</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>انصراف</AlertDialogCancel>
            <AlertDialogAction onClick={() => { if (pendingDeactivate) setActive(pendingDeactivate, false) }}>غیرفعال کردن</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <AlertDialog open={!!pendingDelete} onOpenChange={o => { if (!o) setPendingDelete(null) }}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>آیا از حذف کاربر «{pendingDelete?.username}» مطمئنید؟</AlertDialogTitle>
            <AlertDialogDescription>حساب حذف می‌شود؛ نام او در تاریخچه‌ی اصلاح‌ها می‌ماند.</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>انصراف</AlertDialogCancel>
            <AlertDialogAction variant="destructive" onClick={() => { if (pendingDelete) remove(pendingDelete) }}>حذف کاربر</AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  )
}

const ROLE_HINT = 'کاربر فقط می‌بیند و گزارش می‌دهد؛ کارشناس فنی سند وارد و اصلاح می‌کند؛ کارشناس آی‌تی کاربران، سرویس‌ها و پایش را هم دارد.'

/* The new account, in a popup. The password set here is the one its owner signs
   in with and then replaces on first sign-in. */
function AddUserForm({ onCreated, onCancel }: { onCreated: (u: User) => void; onCancel: () => void }) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [fullName, setFullName] = useState('')
  const [email, setEmail] = useState('')
  const [role, setRole] = useState('viewer')
  const [adding, setAdding] = useState(false)
  const [showPw, setShowPw] = useState(false)

  const add = async () => {
    // A second click while the first request is out created the user twice.
    if (adding) return
    if (!username.trim() || !password) { toast.error('نام کاربری و رمز الزامی است'); return }
    setAdding(true)
    try {
      const { data } = await usersApi.create({
        username: username.trim(), password, role, is_active: true,
        ...(fullName.trim() ? { full_name: fullName.trim() } : {}),
        ...(email.trim() ? { email: email.trim() } : {}),
      })
      toast.success(`کاربر «${data.username}» اضافه شد`)
      onCreated(data)
    } catch (e) {
      toast.error(errorMessage(e))
    } finally {
      setAdding(false)
    }
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>کاربر جدید</DialogTitle>
        <DialogDescription>رمزی که می‌گذارید موقت است؛ کاربر در اولین ورود رمز خودش را می‌گذارد.</DialogDescription>
      </DialogHeader>
      <div className="flex flex-col gap-4">
        <label className="flex flex-col gap-1.5 text-[13px] font-medium">
          نام کاربری
          <Input dir="ltr" value={username} onChange={e => setUsername(e.target.value)} placeholder="ali.ahmadi" />
        </label>
        <label className="flex flex-col gap-1.5 text-[13px] font-medium">
          رمز عبور
          <div className="relative" dir="ltr">
            <Input dir="ltr" type={showPw ? 'text' : 'password'} value={password}
              onChange={e => setPassword(e.target.value)} className="pe-11" />
            <button type="button" onClick={() => setShowPw(s => !s)} aria-pressed={showPw}
              aria-label={showPw ? 'پنهان کردن رمز' : 'نمایش رمز'}
              className="absolute inset-y-0 end-3 flex items-center text-muted-foreground transition-colors hover:text-foreground">
              {showPw ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
            </button>
          </div>
        </label>
        <label className="flex flex-col gap-1.5 text-[13px] font-medium">
          نام کامل (اختیاری)
          <Input value={fullName} onChange={e => setFullName(e.target.value)} />
        </label>
        <label className="flex flex-col gap-1.5 text-[13px] font-medium">
          ایمیل (اختیاری)
          <Input dir="ltr" type="email" value={email} onChange={e => setEmail(e.target.value)} />
        </label>
        <div className="flex flex-col gap-1.5">
          <label className="flex flex-col gap-1.5 text-[13px] font-medium">
            نقش
            <NativeSelect value={role} onChange={e => setRole(e.target.value)} className="w-full">
              {(['viewer', 'admin', 'superadmin'] as const).map(r => (
                <NativeSelectOption key={r} value={r}>{ROLE_LABELS[r]}</NativeSelectOption>
              ))}
            </NativeSelect>
          </label>
          <span className="text-[11.5px] leading-5 font-normal text-muted-foreground">{ROLE_HINT}</span>
        </div>
      </div>
      <DialogFooter>
        <Button variant="outline" onClick={onCancel}>انصراف</Button>
        <Button onClick={add} disabled={adding}>{adding && <Spinner />} افزودن کاربر</Button>
      </DialogFooter>
    </>
  )
}

/* Your own password, from within the panel — the one place to change it without
   signing out. The API checks the current one and the full policy; this only
   stops the obvious short one before the round-trip. */
function ChangeOwnPassword({ onDone }: { onDone: () => void }) {
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [saving, setSaving] = useState(false)

  const save = async () => {
    if (saving) return
    if (next.length < 8) { toast.error('رمز جدید باید حداقل ۸ کاراکتر باشد'); return }
    setSaving(true)
    try {
      await authApi.changePassword(current, next)
      toast.success('رمز عبور تغییر کرد')
      onDone()
    } catch (e) {
      toast.error(errorMessage(e, 'تغییر رمز ناموفق بود'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>تغییر رمز عبور</DialogTitle>
        <DialogDescription>رمز فعلی‌تان را بزنید و رمز تازه‌ای انتخاب کنید.</DialogDescription>
      </DialogHeader>
      <div className="flex flex-col gap-4">
        <label className="flex flex-col gap-1.5 text-[13px] font-medium">
          رمز فعلی
          <Input dir="ltr" type="password" value={current} onChange={e => setCurrent(e.target.value)} autoComplete="current-password" />
        </label>
        <label className="flex flex-col gap-1.5 text-[13px] font-medium">
          رمز جدید
          <Input dir="ltr" type="password" value={next} onChange={e => setNext(e.target.value)} autoComplete="new-password" />
        </label>
      </div>
      <DialogFooter>
        <Button onClick={save} disabled={saving}>{saving && <Spinner />} ذخیره</Button>
      </DialogFooter>
    </>
  )
}
