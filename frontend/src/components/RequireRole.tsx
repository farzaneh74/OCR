import { Navigate, Outlet } from 'react-router-dom'
import { useAuthStore } from '../store/auth'
import { atLeast as meetsRole, type Role } from '@/lib/roles'
import { Spinner } from '@/components/ui/spinner'

/* ═══════════════════════════════════════════════════════════════════════════
   A route only some roles may open.

   Hiding an entry in the rail is not access control — it is tidiness. The rail
   already hid کاربران from a viewer, and typing /users still rendered the page;
   it simply rendered it empty, because the API refused every call it made. That
   is the shape of the bug this exists to prevent: a page nobody is allowed to
   use, doing nothing, with no explanation.

   The API is the real guard and always was. Every endpoint behind these pages
   is `require_admin_or_above`, and this component cannot weaken that — the
   worst a forged role in the browser buys you is an empty page. What it buys
   the operator is not being shown work they cannot do.
   ═══════════════════════════════════════════════════════════════════════════ */

export default function RequireRole({ atLeast: floor }: { atLeast: Role }) {
  const user = useAuthStore(state => state.user)

  /* AppLayout resolves /users/me before it renders any route, so this is a
     narrow window — but a null user must not read as "insufficient role", or a
     slow answer would bounce a superadmin to the dashboard. Waiting is the only
     correct reading of "not known yet". */
  if (!user) {
    return (
      <div className="grid flex-1 place-items-center">
        <Spinner className="size-6" />
      </div>
    )
  }

  /* Somewhere they are allowed to be, and `replace` so the back button does not
     land them right back on the page that just turned them away. */
  if (!meetsRole(user.role, floor)) {
    return <Navigate to="/dashboard" replace />
  }

  return <Outlet />
}
