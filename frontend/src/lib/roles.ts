import { useAuthStore } from '../store/auth'

/* ═══════════════════════════════════════════════════════════════════════════
   One definition of what a role may do.

   This was written out by hand wherever it was needed — `user?.role ===
   'admin' || user?.role === 'superadmin'` in the rail, a different check on the
   users page, and nothing at all on the routes. Three copies of a rule is how
   the rail ends up offering a page the API refuses.

   These are hints for the UI, never the guard. The API decides, with
   `require_admin_or_above` and `require_superadmin`; the worst a tampered role
   in the browser earns is a page whose every request comes back 403.
   ═══════════════════════════════════════════════════════════════════════════ */

export type Role = 'viewer' | 'admin' | 'superadmin'

/** Ordered, because the question is always "at least this much". */
const RANK: Record<string, number> = { viewer: 0, admin: 1, superadmin: 2 }

/** What each role is called. One place: the rail, the users page and its role
    picker all said it separately, and a rename has to reach all three. */
export const ROLE_LABELS: Record<Role, string> = {
  viewer: 'کاربر',
  admin: 'کارشناس فنی',
  superadmin: 'کارشناس آی‌تی',
}

/** The same names for the English document page. */
export const ROLE_LABELS_EN: Record<Role, string> = {
  viewer: 'User',
  admin: 'Technical expert',
  superadmin: 'IT expert',
}

/** A role's name; anything unrecognised is shown as the least privileged. */
export const roleLabel = (role: string | undefined): string =>
  ROLE_LABELS[role as Role] ?? ROLE_LABELS.viewer

export function atLeast(role: string | undefined, floor: Role): boolean {
  return (RANK[role ?? ''] ?? -1) >= RANK[floor]
}

/** Operating the archive: ingest, the rejected worklist, seeing the roster.
    The mirror of the API's `require_admin_or_above`. */
export function useIsAdmin(): boolean {
  return atLeast(useAuthStore(state => state.user?.role), 'admin')
}

/** Changing the roster. The mirror of the API's `require_superadmin`. */
export function useIsSuperadmin(): boolean {
  return atLeast(useAuthStore(state => state.user?.role), 'superadmin')
}
