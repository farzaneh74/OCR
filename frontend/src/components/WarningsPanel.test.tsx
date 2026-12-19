import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { TooltipProvider } from '@/components/ui/tooltip'
import WarningsPanel from './WarningsPanel'
import { documentsApi } from '../services/api'
import {
  ITEM_WARNING, SHEET_WARNING, VLM_INFO, makeRevision, signIn,
} from '../test/fixtures'
import { deferred } from '../test/render'
import type { RevisionDetail } from '../types'

vi.mock('../services/api', () => ({
  documentsApi: { reviewWarning: vi.fn(), reopenWarning: vi.fn() },
}))
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }))

const review = vi.mocked(documentsApi.reviewWarning)
const reopen = vi.mocked(documentsApi.reopenWarning)

function renderPanel(revision: RevisionDetail = makeRevision(), editing = false) {
  const onChanged = vi.fn()
  render(
    <TooltipProvider>
      <WarningsPanel revision={revision} editing={editing} onChanged={onChanged} />
    </TooltipProvider>,
  )
  return { onChanged }
}

const warningsSection = () => screen.getByRole('region', { name: 'Warnings' })
const infoSection = () => screen.queryByRole('region', { name: 'Processing report' })

beforeEach(() => {
  review.mockReset()
  reopen.mockReset()
})

describe('who sees what', () => {
  it.each(['viewer', 'admin'] as const)('a %s never sees info, even if the payload carries it', role => {
    signIn(role)
    renderPanel()

    expect(warningsSection()).toBeInTheDocument()
    expect(infoSection()).not.toBeInTheDocument()
    expect(screen.queryByText(/VLM/)).not.toBeInTheDocument()
  })

  it('a superadmin sees the info, apart from the warnings', () => {
    signIn('superadmin')
    renderPanel()

    const info = infoSection()!
    expect(info).toBeInTheDocument()
    expect(within(info).getByText(/read by the VLM instead/)).toBeInTheDocument()
    expect(within(warningsSection()).queryByText(/VLM/)).not.toBeInTheDocument()
  })

  it('a warning is shown in Persian, from its code and params', () => {
    signIn('viewer')
    renderPanel()

    expect(screen.getByText(/the final model read "032" from the drawing's text/)).toBeInTheDocument()
    expect(screen.getByText(/in neither known format, kept as read: NOTES/)).toBeInTheDocument()
  })

  it('counts what is still open', () => {
    signIn('viewer')
    renderPanel(makeRevision({
      warnings: [SHEET_WARNING, { ...ITEM_WARNING, status: 'confirmed' }],
    }))

    expect(screen.getByText('1 awaiting review')).toBeInTheDocument()
  })

  it('renders nothing for a clean sheet', () => {
    signIn('superadmin')
    const { container } = render(
      <WarningsPanel revision={makeRevision({ warnings: [], warning_log: [] })}
        editing={false} onChanged={vi.fn()} />,
    )
    expect(container).toBeEmptyDOMElement()
  })

  it('a sheet with only info renders nothing for an admin', () => {
    signIn('admin')
    const { container } = render(
      <WarningsPanel revision={makeRevision({ warnings: [VLM_INFO], open_warning_count: 0 })}
        editing={false} onChanged={vi.fn()} />,
    )
    expect(container).toBeEmptyDOMElement()
  })
})

describe('reviewing', () => {
  it('a viewer gets no buttons', () => {
    signIn('viewer')
    renderPanel()

    expect(screen.queryByRole('button', { name: /Confirm/ })).not.toBeInTheDocument()
  })

  it.each(['admin', 'superadmin'] as const)('a %s confirms one warning, and only that one', async role => {
    signIn(role)
    const next = makeRevision({ warnings: [{ ...SHEET_WARNING, status: 'confirmed' }, ITEM_WARNING] })
    review.mockResolvedValue({ data: next } as never)
    const { onChanged } = renderPanel()

    const [firstConfirm] = screen.getAllByRole('button', { name: /^Confirm$/ })
    await userEvent.click(firstConfirm)

    expect(review).toHaveBeenCalledWith('rev-1', 'w-sheet', { action: 'confirmed' })
    expect(onChanged).toHaveBeenCalledWith(next)
  })

  it('there is no per-warning fix: saving an edit settles them all, and the panel says so', () => {
    signIn('admin')
    renderPanel()

    expect(screen.queryByRole('button', { name: /Fix and confirm/ })).not.toBeInTheDocument()
    expect(screen.getByText(/Saving an edit marks every open warning corrected and confirmed/))
      .toBeInTheDocument()
  })

  it('every warning can be rejected; the wording differs by whether there is a change to take back', async () => {
    signIn('admin')
    renderPanel(makeRevision({ warnings: [{ ...SHEET_WARNING, rejectable: true }, ITEM_WARNING] }))

    const [sheet, items] = within(warningsSection()).getAllByRole('listitem')
    // Both carry a Reject button now.
    expect(within(sheet).getByRole('button', { name: /^Reject$/ })).toBeInTheDocument()
    expect(within(items).getByRole('button', { name: /^Reject$/ })).toBeInTheDocument()

    // A warning that reports a change offers to take the change back…
    await userEvent.click(within(sheet).getByRole('button', { name: /^Reject$/ }))
    expect(within(sheet).getByRole('button', { name: /Take the change back/ })).toBeInTheDocument()

    // …one that only flags a rule simply rejects the warning.
    await userEvent.click(within(items).getByRole('button', { name: /^Reject$/ }))
    expect(within(items).getByRole('button', { name: /Reject the warning/ })).toBeInTheDocument()
  })

  it('rejecting asks for a reason, then takes the change back', async () => {
    signIn('admin')
    const next = makeRevision({ warnings: [{ ...SHEET_WARNING, status: 'rejected' }] })
    review.mockResolvedValue({ data: next } as never)
    const { onChanged } = renderPanel(makeRevision({
      warnings: [{ ...SHEET_WARNING, rejectable: true }] }))

    await userEvent.click(screen.getByRole('button', { name: /^Reject$/ }))
    await userEvent.type(screen.getByRole('textbox', { name: 'Reason for rejecting' }), 'wrong row')
    await userEvent.click(screen.getByRole('button', { name: /Take the change back/ }))

    expect(review).toHaveBeenCalledWith('rev-1', 'w-sheet', { action: 'rejected', note: 'wrong row' })
    expect(onChanged).toHaveBeenCalledWith(next)
  })

  it('a rejection can be called off before it is sent', async () => {
    signIn('admin')
    renderPanel(makeRevision({ warnings: [{ ...SHEET_WARNING, rejectable: true }] }))

    await userEvent.click(screen.getByRole('button', { name: /^Reject$/ }))
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))

    expect(review).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: /^Reject$/ })).toBeInTheDocument()
  })

  it('a rejected warning says so, and reopening it is offered', () => {
    signIn('admin')
    renderPanel(makeRevision({ warnings: [{ ...SHEET_WARNING, status: 'rejected', rejectable: true }] }))

    const row = screen.getByText(/Rejected — the change was taken back/).closest('li')!
    expect(within(row).getByRole('button', { name: /Reopen/ })).toBeInTheDocument()
  })

  it('one review at a time, and the page is told while one is in flight', async () => {
    signIn('admin')
    const slow = deferred<unknown>()
    review.mockReturnValue(slow.promise as never)
    const onBusyChange = vi.fn()
    render(
      <TooltipProvider>
        <WarningsPanel revision={makeRevision()} editing={false} onChanged={vi.fn()}
          onBusyChange={onBusyChange} />
      </TooltipProvider>,
    )

    const [first, second] = screen.getAllByRole('button', { name: /^Confirm$/ })
    await userEvent.click(first)

    expect(onBusyChange).toHaveBeenLastCalledWith(true)
    expect(second).toBeDisabled()
    await act(async () => { slow.resolve({ data: makeRevision() }) })
    expect(onBusyChange).toHaveBeenLastCalledWith(false)
    expect(review).toHaveBeenCalledTimes(1)
  })

  it('reviews wait while an edit is open', () => {
    signIn('admin')
    renderPanel(makeRevision({ warnings: [{ ...SHEET_WARNING, rejectable: true }] }), true)

    expect(screen.getByRole('button', { name: /^Confirm$/ })).toBeDisabled()
    expect(screen.getByRole('button', { name: /^Reject$/ })).toBeDisabled()
  })

  it('a failed review changes nothing on the page', async () => {
    signIn('admin')
    review.mockRejectedValue(new Error('409'))
    const { onChanged } = renderPanel()

    await userEvent.click(screen.getAllByRole('button', { name: /^Confirm$/ })[0])

    expect(onChanged).not.toHaveBeenCalled()
  })

  it('a reviewed warning shows who reviewed it, and can be reopened', async () => {
    signIn('admin')
    const reviewed = {
      ...SHEET_WARNING, status: 'corrected' as const, resolved_by: 'اپراتور یک',
      resolved_at: '2026-09-16T08:30:00Z', note: 'با اسکن مطابقت دارد',
    }
    reopen.mockResolvedValue({ data: makeRevision() } as never)
    renderPanel(makeRevision({ warnings: [reviewed] }))

    const row = screen.getByText(/Corrected and confirmed/).closest('li')!
    expect(within(row).getByText(/اپراتور یک/)).toBeInTheDocument()
    expect(within(row).getByText(/با اسکن مطابقت دارد/)).toBeInTheDocument()
    expect(within(row).queryByRole('button', { name: /^Confirm$/ })).not.toBeInTheDocument()

    await userEvent.click(within(row).getByRole('button', { name: /Reopen/ }))
    expect(reopen).toHaveBeenCalledWith('rev-1', 'w-sheet')
  })
})
