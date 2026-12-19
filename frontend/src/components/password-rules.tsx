import { Check } from 'lucide-react'
import { cn } from '@/lib/utils'
import type { PasswordRule } from '@/lib/password'
import { passwordStrength } from '@/lib/password'

/** The checklist under a new password: each rule ticks green as it is met. */
export function PasswordChecklist({ rules, columns = 1, className }: {
  rules: PasswordRule[]; columns?: 1 | 2; className?: string
}) {
  return (
    <ul className={cn('m-0 grid list-none gap-x-6 gap-y-2.5 p-0', columns === 2 && 'sm:grid-cols-2', className)}
      aria-label="شرایط رمز عبور">
      {rules.map(rule => (
        <li key={rule.key} className={cn('flex items-center gap-2 text-[12.5px]',
          rule.met ? 'text-success-text' : 'text-muted-foreground')}>
          <span className={cn('grid size-[18px] shrink-0 place-items-center rounded-full',
            rule.met ? 'bg-success-subtle' : 'bg-secondary')} aria-hidden>
            {rule.met ? <Check className="size-3" strokeWidth={3} /> : <span className="size-1 rounded-full bg-subtle-foreground" />}
          </span>
          {rule.label}
          <span className="sr-only">{rule.met ? '(برقرار)' : '(برقرار نیست)'}</span>
        </li>
      ))}
    </ul>
  )
}

/** Four bars and a word. */
export function PasswordStrength({ rules, empty }: { rules: PasswordRule[]; empty: boolean }) {
  const s = passwordStrength(rules)
  const colour = { danger: 'bg-danger', orange: 'bg-orange', success: 'bg-success' }[s.tone]
  const text = { danger: 'text-danger-text', orange: 'text-orange-text', success: 'text-success-text' }[s.tone]
  return (
    <div>
      <div className="mb-2 flex items-center text-[13px] font-bold">
        قوت رمز
        {!empty && <span className={cn('ms-auto text-[12px] font-semibold', text)}>{s.label}</span>}
      </div>
      <div className="grid grid-cols-4 gap-1.5" dir="ltr" aria-hidden>
        {[0, 1, 2, 3].map(i => (
          <span key={i} className={cn('h-1.5 rounded-full', !empty && i < s.bars ? colour : 'bg-secondary')} />
        ))}
      </div>
    </div>
  )
}
