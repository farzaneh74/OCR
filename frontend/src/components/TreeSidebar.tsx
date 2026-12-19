import { useCallback, useEffect, useRef, useState } from 'react'
import { ChevronDown, ChevronLeft, Folder } from 'lucide-react'
import { CountPill } from '@/components/pill'
import { treeApi } from '../services/api'
import type { TreeNode, TreeRoot } from '../types'
import { DrawingNumber } from '@/components/drawing-number'
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from '@/components/ui/collapsible'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Spinner } from '@/components/ui/spinner'
import { fa } from '@/lib/format'
import { cn } from '@/lib/utils'

/* ═══════════════════════════════════════════════════════════════════════════
   The archive tree.

   Six levels and potentially hundreds of thousands of documents, so nothing is
   loaded until a branch is opened, and every open branch is cached for the life
   of the page. Searching across the whole archive is the archive table's job
   (its search bar reaches every column); the tree is for browsing by structure.

   shadcn has no tree primitive, so the recursion is ours and only the chrome is
   borrowed: every expandable row is a Collapsible, which hands us the
   open/closed plumbing, `aria-expanded` on the trigger and — the part that
   matters here — an unmounted subtree while closed. That is what keeps the lazy
   loading intact: a closed branch renders nothing, so it is still fetched only
   the first time someone opens it.

   Indentation is the one thing that cannot be a static class. Depth is a
   runtime number and Tailwind needs the class to exist literally in the source,
   so each row publishes its depth as a `--depth` custom property and the
   padding is computed from it in CSS. One class covers all six levels.

   There is one tree. A drawing number that follows the standard is split by
   it; any other number by its own groups, into the same levels - so every
   document is somewhere a person can browse to.
   ═══════════════════════════════════════════════════════════════════════════ */

export interface TreeSelection {
  path: string[]
}

interface Props {
  selection: TreeSelection
  onSelect: (selection: TreeSelection) => void
  className?: string
}

/* What each level is called in the tree's rows - «گروه 34», «واحد 01». */
export const LEVEL_NAMES: Record<string, string> = {
  group: 'گروه', unit: 'واحد', section: 'بخش', dept: 'دپارتمان', subdept: 'زیردپارتمان',
}

/* Every cached map below - loaded children, open rows, search matches - is
   keyed by the path. */
const key = (path: string[]) => path.join('/')

export default function TreeSidebar({ selection, onSelect, className }: Props) {
  const [root, setRoot] = useState<TreeRoot | null>(null)
  const [children, setChildren] = useState<Record<string, TreeNode[]>>({})
  const [loadingKeys, setLoadingKeys] = useState<Set<string>>(new Set())
  const [open, setOpen] = useState<Set<string>>(new Set([key([])]))
  /* Levels already fetched or being fetched, as a ref rather than read from
     state. `loadChildren` is called in a loop over ancestors of the selection;
     reading state there saw the value from the render that created the
     callback, so it re-fetched levels that had long been loaded. */
  const requested = useRef<Set<string>>(new Set())

  useEffect(() => { treeApi.root().then(r => setRoot(r.data)).catch(() => {}) }, [])

  const loadChildren = useCallback(async (path: string[]) => {
    const k = key(path)
    if (requested.current.has(k)) return
    requested.current.add(k)
    setLoadingKeys(prev => new Set(prev).add(k))
    try {
      const { data } = await treeApi.browse(path)
      setChildren(prev => ({ ...prev, [k]: data.kind === 'folders' ? data.children : [] }))
    } catch {
      setChildren(prev => ({ ...prev, [k]: [] }))
    } finally {
      setLoadingKeys(prev => { const next = new Set(prev); next.delete(k); return next })
    }
  }, [])

  useEffect(() => { loadChildren([]) }, [])

  // Keep the branch containing the current selection open.
  useEffect(() => {
    const { path } = selection
    setOpen(prev => {
      const next = new Set(prev)
      for (let i = 0; i <= path.length; i++) next.add(key(path.slice(0, i)))
      return next
    })
    for (let i = 0; i <= path.length; i++) loadChildren(path.slice(0, i))
  }, [key(selection.path)])

  const toggle = (path: string[]) => {
    const k = key(path)
    setOpen(prev => {
      const next = new Set(prev)
      if (next.has(k)) next.delete(k)
      else { next.add(k); loadChildren(path) }
      return next
    })
  }

  const rootOpen = open.has(key([]))

  /* Close every branch but the root - and the one holding the selection,
     which the effect above keeps open anyway. */
  const collapseAll = () => setOpen(new Set([key([])]))

  return (
    <section aria-label="درخت‌واره اسناد"
      className={cn('flex min-h-0 flex-col overflow-hidden rounded-xl border border-border bg-card shadow-xs', className)}>
      <div className="flex items-center gap-2 border-b border-border px-4 pt-4 pb-3">
        <h2 className="m-0 flex-1 text-[14.5px] font-bold">درخت‌واره اسناد</h2>
        <button type="button" onClick={collapseAll}
          className="text-[12px] text-muted-foreground hover:text-primary">
          بستن همه
        </button>
      </div>

      {/* Radix wraps the viewport's contents in a `display: table` element,
          which grows to fit its widest row and defeats the `truncate` on labels.
          Forcing that wrapper back to `block` keeps rows at the card's width. */}
      <ScrollArea className="min-h-0 flex-1 [&>[data-slot=scroll-area-viewport]>div]:block">
        <div className="px-2.5 pt-2 pb-4">
          <Collapsible open={rootOpen} onOpenChange={() => toggle([])}>
            <BranchRow
              label="همه‌ی اسناد" count={root?.total ?? 0} collapsible expanded={rootOpen}
              selected={selection.path.length === 0}
              onSelect={() => onSelect({ path: [] })}
            />
            <CollapsibleContent>
              <Level
                path={[]} nodes={children} open={open} loadingKeys={loadingKeys}
                selection={selection}
                onToggle={toggle} onSelect={p => onSelect({ path: p })}
              />
            </CollapsibleContent>
          </Collapsible>
        </div>
      </ScrollArea>
    </section>
  )
}

/* ── One level of children ────────────────────────────────────────────────── */
function Level({ path, nodes, open, loadingKeys, selection,
                onToggle, onSelect }: {
  path: string[]
  /* The loaded-children cache, keyed by path. Deliberately *not* called
     `children`: these are tree rows, not React children, and a prop by that
     name is swallowed the moment any of this is composed through Radix's Slot. */
  nodes: Record<string, TreeNode[]>
  open: Set<string>
  loadingKeys: Set<string>
  selection: TreeSelection
  onToggle: (path: string[]) => void
  onSelect: (path: string[]) => void
}) {
  const k = key(path)
  const levelNodes = nodes[k]

  if (loadingKeys.has(k)) {
    return (
      <div
        className="py-1.5 ps-[calc(14px+var(--depth)*14px)]"
        style={{ '--depth': path.length } as React.CSSProperties}
      >
        <Spinner aria-label="در حال بارگذاری" className="size-3 text-muted-foreground" />
      </div>
    )
  }
  if (!levelNodes) return null

  const visible = levelNodes
  if (visible.length === 0) return null

  return (
    <div className="relative" style={{ '--depth': path.length } as React.CSSProperties}>
      {/* Indent guide — makes six levels legible without heavy borders. */}
      <div
        aria-hidden
        className="absolute top-0 bottom-1.5 w-px bg-border start-[calc(11px+var(--depth)*14px)]"
      />
      {visible.map(node => {
        const nodeKey = key(node.path)
        const isOpen = open.has(nodeKey)
        const isSelected = key(selection.path) === nodeKey
        const isLeaf = node.path.length >= 5
        return (
          /* Leaves are pinned closed: the sixth level holds documents, not
             folders, so there is nothing below to fetch or render. */
          <Collapsible
            key={nodeKey}
            open={isOpen && !isLeaf}
            onOpenChange={() => onToggle(node.path)}
          >
            <NodeRow
              node={node} depth={node.path.length} expanded={isOpen} leaf={isLeaf}
              selected={isSelected}
              onSelect={() => onSelect(node.path)}
            />
            <CollapsibleContent>
              <Level path={node.path} nodes={nodes} open={open}
                loadingKeys={loadingKeys} selection={selection}
                onToggle={onToggle} onSelect={onSelect} />
            </CollapsibleContent>
          </Collapsible>
        )
      })}
    </div>
  )
}

/* ── Rows ─────────────────────────────────────────────────────────────────── */
function BranchRow({ label, count, selected, expanded, collapsible, onSelect }: {
  label: string; count: number; selected: boolean
  expanded?: boolean; collapsible?: boolean
  onSelect: () => void
}) {
  return (
    <div className={cn(rowClass, selected ? 'bg-accent' : 'hover:bg-muted')}>
      {collapsible
        ? <ChevronButton expanded={!!expanded} />
        : <span className="size-6 shrink-0" />}
      <button
        type="button" onClick={onSelect}
        className="flex min-w-0 flex-1 items-center gap-2 py-2 ps-1 pe-2 text-start"
      >
        <Folder className={cn('size-4 shrink-0', selected ? 'text-primary' : 'text-muted-foreground')} />
        <span className={cn(
          'flex-1 text-[13px]',
          selected ? 'font-bold text-primary' : 'font-semibold text-foreground',
        )}>{label}</span>
        <Count value={count} selected={selected} />
      </button>
    </div>
  )
}

function NodeRow({ node, depth, expanded, leaf, selected, onSelect }: {
  node: TreeNode; depth: number; expanded: boolean; leaf: boolean; selected: boolean
  onSelect: () => void
}) {
  return (
    <div
      className={cn(
        rowClass, selected ? 'bg-accent' : 'hover:bg-muted',
        'ps-[calc(var(--depth)*14px)]',
      )}
      style={{ '--depth': depth } as React.CSSProperties}
    >
      {leaf ? <span className="size-6 shrink-0" /> : <ChevronButton expanded={expanded} />}
      <button
        type="button" onClick={onSelect}
        className="flex min-w-0 flex-1 items-center gap-2 py-1.5 ps-1 pe-2 text-start"
      >
        <Folder className={cn('size-4 shrink-0', selected ? 'text-primary' : 'text-muted-foreground/80')} />
        <span className={cn('min-w-0 flex-1 truncate text-[13px]', selected ? 'font-bold text-primary' : 'text-foreground')}>
          <span className={cn(selected ? '' : 'text-secondary-foreground')}>{LEVEL_NAMES[node.key] ?? node.label}</span>{' '}
          {/* Latin drawing code in Persian text — DrawingNumber carries the bidi
              isolation that keeps "34-04-01-S" from being reordered. */}
          <DrawingNumber className="font-semibold">{node.code}</DrawingNumber>
        </span>
        <Count value={node.document_count} selected={selected} />
      </button>
    </div>
  )
}

/* The Collapsible's own trigger, so `aria-expanded` and the open state stay in
   Radix's hands. In RTL a closed branch points inline-forward, i.e. left. */
function ChevronButton({ expanded }: { expanded: boolean }) {
  return (
    <CollapsibleTrigger
      aria-label={expanded ? 'بستن' : 'باز کردن'}
      className="grid size-6 shrink-0 place-items-center rounded-md text-muted-foreground/70 transition-colors hover:text-foreground"
    >
      {expanded ? <ChevronDown className="size-3.5" /> : <ChevronLeft className="size-3.5" />}
    </CollapsibleTrigger>
  )
}

function Count({ value, selected }: { value: number; selected?: boolean }) {
  return <CountPill value={fa(value)} className={selected ? 'bg-primary/10 text-primary' : undefined} />
}

/* Shared row frame. The chevron column is fixed whether or not the row can
   expand, so labels down a branch all start on the same line. */
const rowClass = 'flex items-center rounded-lg transition-colors'
