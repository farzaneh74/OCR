import { useEffect, useState } from 'react'
import { Navigate, useNavigate } from 'react-router-dom'
import { Eye, EyeOff, KeyRound } from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Spinner } from '@/components/ui/spinner'
import { PasswordChecklist, PasswordStrength } from '@/components/password-rules'
import { errorMessage } from '@/lib/errors'
import { passwordAcceptable, passwordRules } from '@/lib/password'
import { useAuthStore } from '../store/auth'
import { authApi } from '../services/api'

/* ═══════════════════════════════════════════════════════════════════════════
   The first sign-in: choose your own password.

   An account the IT expert created, or whose password they reset, starts with
   a password somebody else chose. Until its owner replaces it, the API answers
   every other route 403 and the panel sends them here. Nothing of the panel is
   shown behind this card - there is nothing they could open.
   ═══════════════════════════════════════════════════════════════════════════ */
function RevealButton({ show, onToggle }: { show: boolean; onToggle: () => void }) {
  return (
    <button type="button" onClick={onToggle} aria-pressed={show}
      aria-label={show ? 'پنهان کردن رمز' : 'نمایش رمز'}
      className="absolute inset-y-0 end-3 flex items-center text-muted-foreground transition-colors hover:text-foreground">
      {show ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
    </button>
  )
}

export default function ChangePasswordPage() {
  const { token, user, setUser, logout } = useAuthStore()
  const navigate = useNavigate()
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [repeat, setRepeat] = useState('')
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const [show, setShow] = useState(false)

  useEffect(() => {
    if (token && !user) authApi.me().then(r => setUser(r.data)).catch(() => logout())
  }, [token])

  if (!token) return <Navigate to="/login" replace />

  const rules = passwordRules(next, user?.username, current)
  // The first-login policy only enforces the required rules; a symbol and
  // avoiding the username are not needed, so they are not shown as conditions.
  const checklistRules = rules.filter(r => r.required)
  const ok = passwordAcceptable(rules) && next === repeat && !!current

  const save = async () => {
    if (saving) return
    setError('')
    if (next !== repeat) { setError('تکرار رمز جدید با خودش یکی نیست'); return }
    if (!passwordAcceptable(rules)) { setError('رمز جدید همه‌ی شرایط را ندارد'); return }
    setSaving(true)
    try {
      await authApi.changePassword(current, next)
      const me = await authApi.me()
      setUser(me.data)
      toast.success('رمز عبور شما ثبت شد')
      navigate('/dashboard', { replace: true })
    } catch (e) {
      setError(errorMessage(e, 'تغییر رمز ناموفق بود'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="grid min-h-screen place-items-center bg-background px-4 py-10">
      <div className="fade-up w-full max-w-[860px] overflow-hidden rounded-2xl border border-border bg-card shadow-xl">
        <div className="blueprint-grid relative flex items-center gap-4 px-8 py-8 text-white">
          <img src="/images/blueprint-ghost-wide.png" alt="" aria-hidden
            className="pointer-events-none absolute inset-y-0 end-0 h-full w-auto opacity-40" />
          <span className="relative grid size-12 shrink-0 place-items-center rounded-xl bg-white/15">
            <KeyRound className="size-6" />
          </span>
          <div className="relative">
            <div className="text-[12.5px] text-white/75">خوش آمدید، {user?.full_name || user?.username}</div>
            <h1 className="m-0 mt-1 text-[22px] font-bold">یک رمز تازه انتخاب کنید</h1>
          </div>
        </div>

        <div className="grid md:grid-cols-[1fr_340px]">
          <form className="flex flex-col gap-4 px-8 py-7" onSubmit={e => { e.preventDefault(); save() }}>
            <p className="m-0 text-[13px] leading-7 text-secondary-foreground">
              رمز فعلی را مدیر سامانه تعیین کرده است. پیش از ادامه، رمزی بگذارید که فقط خودتان می‌دانید.
            </p>
            {error && (
              <div role="alert" className="rounded-lg bg-danger-subtle px-3.5 py-2.5 text-[13px] text-danger-text">{error}</div>
            )}
            <label className="flex flex-col gap-1.5 text-[13px] font-medium">
              رمز فعلی
              <div className="relative" dir="ltr">
                <Input type={show ? 'text' : 'password'} value={current} onChange={e => setCurrent(e.target.value)}
                  autoComplete="current-password" dir="ltr" className="h-11 pe-11" />
                <RevealButton show={show} onToggle={() => setShow(s => !s)} />
              </div>
            </label>
            <label className="flex flex-col gap-1.5 text-[13px] font-medium">
              رمز جدید
              <div className="relative" dir="ltr">
                <Input type={show ? 'text' : 'password'} value={next} onChange={e => setNext(e.target.value)}
                  autoComplete="new-password" dir="ltr" className="h-11 pe-11" />
                <RevealButton show={show} onToggle={() => setShow(s => !s)} />
              </div>
            </label>
            <label className="flex flex-col gap-1.5 text-[13px] font-medium">
              تکرار رمز جدید
              <div className="relative" dir="ltr">
                <Input type={show ? 'text' : 'password'} value={repeat} onChange={e => setRepeat(e.target.value)}
                  autoComplete="new-password" aria-invalid={!!repeat && repeat !== next} dir="ltr" className="h-11 pe-11" />
                <RevealButton show={show} onToggle={() => setShow(s => !s)} />
              </div>
            </label>
            <Button type="submit" size="lg" className="mt-1 h-12 text-[14px] font-bold" disabled={!ok || saving}>
              {saving && <Spinner />} ذخیره و ادامه
            </Button>
            <button type="button" onClick={() => { logout(); navigate('/login') }}
              className="self-center text-[13px] text-muted-foreground hover:text-foreground">
              خروج
            </button>
          </form>

          <div className="flex flex-col gap-5 border-t border-border bg-muted/40 px-7 py-7 md:border-s md:border-t-0">
            <PasswordStrength rules={rules} empty={!next} />
            <PasswordChecklist rules={checklistRules} />
            <p className="m-0 mt-auto rounded-xl border border-border bg-card px-4 py-3 text-[12px] leading-6 text-muted-foreground">
              رمزی بگذارید که جای دیگری استفاده نکرده‌اید. بعداً از صفحه‌ی پروفایل هم می‌توانید عوضش کنید.
            </p>
          </div>
        </div>
      </div>
    </div>
  )
}
