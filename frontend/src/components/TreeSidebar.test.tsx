import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import TreeSidebar, { type TreeSelection } from './TreeSidebar'
import { treeApi } from '../services/api'
import type { TreeNode } from '../types'
import { Providers, ok } from '../test/render'

vi.mock('../services/api', () => ({
  treeApi: { root: vi.fn(), browse: vi.fn(), search: vi.fn() },
}))

const api = vi.mocked(treeApi)

const node = (path: string[], count = 3): TreeNode => ({
  key: path.join('/'), code: path[path.length - 1], label: `label ${path.join('/')}`,
  document_count: count, path,
})

/* A small archive: one tree, where a number off the standard ("ABCD") sits
   among the standard ones. */
const FOLDERS: Record<string, TreeNode[]> = {
  '': [node(['34'], 10), node(['35'], 2), node(['ABCD'], 5)],
  '34': [node(['34', '04'])],
  '34/04': [node(['34', '04', '01'])],
  '34/04/01': [node(['34', '04', '01', 'M'])],
  '34/04/01/M': [node(['34', '04', '01', 'M', 'U4'])],
  'ABCD': [node(['ABCD', '2023'])],
}

function browseFrom(folders = FOLDERS) {
  api.browse.mockImplementation(((path: string[]) =>
    ok({ kind: 'folders', level: null, breadcrumb: [],
      children: folders[path.join('/')] ?? [] })) as never)
}

function renderTree(selection: TreeSelection = { path: [] }) {
  const onSelect = vi.fn()
  const view = render(<Providers><TreeSidebar selection={selection} onSelect={onSelect} /></Providers>)
  return { onSelect, rerender: (next: TreeSelection) =>
    view.rerender(<Providers><TreeSidebar selection={next} onSelect={onSelect} /></Providers>) }
}

const browseCalls = () => api.browse.mock.calls.map(([p]) => (p as string[]).join('/'))

beforeEach(() => {
  vi.clearAllMocks()
  api.root.mockReturnValue(ok({ total: 17 }) as never)
  browseFrom()
})

describe('loading', () => {
  it('opens the one tree with its top level and the archive total', async () => {
    renderTree()

    expect(await screen.findByText('همه‌ی اسناد')).toBeInTheDocument()
    expect(screen.getByText('۱۷')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByText('35')).toBeInTheDocument())
    expect(screen.getByText('34')).toBeInTheDocument()
    expect(screen.getByText('ABCD')).toBeInTheDocument()
    expect(screen.queryByText('غیر استاندارد')).not.toBeInTheDocument()
  })

  it('loads a level only once, however often it is opened and closed', async () => {
    renderTree()
    await waitFor(() => expect(screen.getByText('35')).toBeInTheDocument())

    const row = screen.getByText('label 34').closest('div')!.parentElement!
    const chevron = () => within(row).getAllByRole('button')[0]
    await userEvent.click(chevron())
    await screen.findByText('label 34/04')
    await userEvent.click(chevron())
    await userEvent.click(chevron())

    expect(browseCalls().filter(c => c === '34')).toHaveLength(1)
  })

  it('a number off the standard is browsed like any other', async () => {
    renderTree()
    await waitFor(() => expect(screen.getByText('ABCD')).toBeInTheDocument())

    const row = screen.getByText('label ABCD').closest('div')!.parentElement!
    await userEvent.click(within(row).getAllByRole('button')[0])

    expect(await screen.findByText('label ABCD/2023')).toBeInTheDocument()
  })

  it('a failed level shows nothing rather than spinning forever', async () => {
    api.browse.mockImplementation(((path: string[]) =>
      path.length ? Promise.reject(new Error('down')) : ok({ kind: 'folders', children: FOLDERS[''] })
    ) as never)
    renderTree()
    await waitFor(() => expect(screen.getByText('35')).toBeInTheDocument())

    const row = screen.getByText('label 35').closest('div')!.parentElement!
    await userEvent.click(within(row).getAllByRole('button')[0])

    await waitFor(() => expect(screen.queryByLabelText('در حال بارگذاری')).not.toBeInTheDocument())
  })

  it('opens the path to a selection made elsewhere, loading every level on the way', async () => {
    renderTree({ path: ['34', '04', '01'] })

    expect(await screen.findByText('label 34/04/01/M')).toBeInTheDocument()
    expect(browseCalls()).toEqual(expect.arrayContaining(['', '34', '34/04', '34/04/01']))
  })

  it('the fifth level is a leaf: no chevron, nothing to load', async () => {
    renderTree({ path: ['34', '04', '01', 'M'] })

    const leaf = await screen.findByText('label 34/04/01/M/U4')
    const row = leaf.closest('div')!.parentElement!
    expect(within(row).queryByRole('button', { name: /باز کردن|بستن/ })).not.toBeInTheDocument()
  })
})

describe('selecting', () => {
  it('clicking a folder selects its path', async () => {
    const { onSelect } = renderTree()
    await waitFor(() => expect(screen.getByText('35')).toBeInTheDocument())

    await userEvent.click(screen.getByText('label ABCD'))
    await userEvent.click(screen.getByText('label 35'))

    expect(onSelect.mock.calls).toEqual([[{ path: ['ABCD'] }], [{ path: ['35'] }]])
  })

  it('clicking the root selects the whole archive', async () => {
    const { onSelect } = renderTree({ path: ['34'] })

    await userEvent.click(await screen.findByText('همه‌ی اسناد'))

    expect(onSelect).toHaveBeenCalledWith({ path: [] })
  })

  it('highlights the selected folder', async () => {
    renderTree({ path: ['34'] })
    await waitFor(() => expect(screen.getByText('35')).toBeInTheDocument())

    // The row's label - level name and code - turns blue.
    expect(screen.getByText('34').parentElement).toHaveClass('text-primary')
    expect(screen.getByText('35').parentElement).not.toHaveClass('text-primary')
  })
})

