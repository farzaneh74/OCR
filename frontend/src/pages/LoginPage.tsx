import { useState } from 'react'
import { Navigate, useNavigate } from 'react-router-dom'
import { Eye, EyeOff, OctagonAlert } from 'lucide-react'

import { ProductMark } from '@/components/brand/product-mark'
import { IrisaLogo } from '@/components/brand/irisa-logo'
import { useAuthStore } from '../store/auth'
import { authApi } from '../services/api'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Spinner } from '@/components/ui/spinner'
import { errorMessage } from '@/lib/errors'

/* ═══════════════════════════════════════════════════════════════════════════
   ورود — the system's entry point: the form on the reading side, the brand
   animation on the other.

   The password field runs ltr (passwords are Latin), so its wrapper is ltr
   too and the eye sits at the ltr end — the right — exactly where the input's
   end padding leaves room, clear of the typed text.
   ═══════════════════════════════════════════════════════════════════════════ */

export default function LoginPage() {
  const token = useAuthStore(state => state.token)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [showPass, setShowPass] = useState(false)
  const { setToken, setUser, logout } = useAuthStore()
  const navigate = useNavigate()

  /* Already signed in? Go where they were going. A stale token self-corrects:
     AppLayout asks /users/me and logs out if it fails, which lands back here. */
  if (token) return <Navigate to="/dashboard" replace />

  const handleLogin = async () => {
    // The button is disabled while signing in, but Enter in either field is not.
    if (loading) return
    setError('')
    if (!username || !password) { setError('نام کاربری و رمز عبور الزامی است'); return }
    setLoading(true)
    try {
      const res = await authApi.login(username, password)
      const token = res.data.access_token
      /* The session is only committed once the profile has loaded: the API
         client reads the token from storage, so writing it there is enough
         for `me()` to authenticate, and a failed lookup leaves no half-signed-
         in session behind. */
      localStorage.setItem('token', token)
      try {
        const me = await authApi.me()
        setToken(token)
        setUser(me.data)
        // A password somebody else chose must be replaced before anything else.
        navigate(me.data.must_change_password ? '/change-password' : '/dashboard')
      } catch (e) {
        logout()
        throw e
      }
    } catch (e: unknown) {
      const msg = errorMessage(e, '')
      setError(msg || 'نام کاربری یا رمز عبور اشتباه است')
    } finally {
      setLoading(false)
    }
  }

  return (
    <div className="grid min-h-screen bg-background lg:grid-cols-[minmax(0,1.15fr)_minmax(0,1fr)]">
      {/* ── The form ─────────────────────────────────────────────────────── */}
      <div className="flex min-h-screen flex-col px-6 py-6 sm:px-12">
        <div className="flex items-center gap-3">
          <ProductMark size={36} />
          <span className="text-[14px] font-bold">مرکز اسناد هوشمند</span>
        </div>

        <div className="mx-auto flex w-full max-w-[400px] flex-1 flex-col justify-center py-10">
          <h1 className="m-0 text-[28px] font-bold tracking-tight">ورود به حساب</h1>
          <p className="mt-2 mb-7 text-[13.5px] text-muted-foreground">با نام کاربری و رمزی که مدیر سامانه به شما داده وارد شوید.</p>

          {error && (
            <div role="alert" className="fade-up mb-5 flex items-center gap-2.5 rounded-lg bg-danger-subtle px-4 py-3 text-[13px] text-danger-text">
              <OctagonAlert className="size-4 shrink-0" />
              <span>{error}</span>
            </div>
          )}

          <form className="flex flex-col gap-5" onSubmit={e => { e.preventDefault(); handleLogin() }}>
            <div className="flex flex-col gap-2">
              <label htmlFor="login-username" className="text-[13px] font-medium">نام کاربری</label>
              <Input
                id="login-username"
                value={username}
                onChange={e => setUsername(e.target.value)}
                placeholder="admin"
                autoComplete="username"
                dir="ltr"
                className="h-12 text-[14px]"
              />
            </div>

            <div className="flex flex-col gap-2">
              <label htmlFor="login-password" className="text-[13px] font-medium">رمز عبور</label>
              <div className="relative" dir="ltr">
                <Input
                  id="login-password"
                  type={showPass ? 'text' : 'password'}
                  value={password}
                  onChange={e => setPassword(e.target.value)}
                  placeholder="••••••••"
                  autoComplete="current-password"
                  aria-invalid={!!error || undefined}
                  dir="ltr"
                  className="h-12 pe-11 text-[14px]"
                />
                {/* Reachable by keyboard: it is the only way to check a typed password. */}
                <button
                  type="button"
                  onClick={() => setShowPass(p => !p)}
                  aria-pressed={showPass}
                  aria-label={showPass ? 'پنهان کردن رمز عبور' : 'نمایش رمز عبور'}
                  className="absolute inset-y-0 end-3 flex items-center text-muted-foreground transition-colors hover:text-foreground"
                >
                  {showPass ? <EyeOff className="size-4" /> : <Eye className="size-4" />}
                </button>
              </div>
            </div>

            <Button type="submit" size="lg" disabled={loading} className="mt-1 h-12 w-full text-[14.5px] font-bold">
              {loading && <Spinner className="size-4" />}
              ورود به سامانه
            </Button>
          </form>
        </div>

        <div className="flex flex-col items-center justify-center gap-2 text-[12px] text-muted-foreground">
          <IrisaLogo className="w-12" />
          <span>توسعه‌یافته توسط ایریسا</span>
          {/* Version tag, left-to-right so it reads «v1.0», not «1.0v». */}
          <span dir="ltr" className="rounded-full border border-border px-2 py-0.5 text-[10.5px] font-medium tracking-wide tabular-nums">
            v1.0
          </span>
        </div>
      </div>

      {/* ── The brand animation ──────────────────────────────────────────────
          A drawing is drawn, scanned, read into a record and linked — the
          product in 8s. The GIF is opaque on #00338F and carries its own grid
          and logo lockup, so the panel shares that colour and the edges blend.
          Source: scripts/brand-animation. */}
      <aside className="relative hidden items-center justify-center overflow-hidden bg-[#00338F] px-12 py-10 lg:flex lg:flex-col">
        <img src="/logos/brand-animation.gif" alt="" aria-hidden width={840} height={705}
          className="pointer-events-none w-full max-w-[600px]" />
      </aside>
    </div>
  )
}
