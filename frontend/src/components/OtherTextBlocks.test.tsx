import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import OtherTextBlocks from './OtherTextBlocks'

describe('OtherTextBlocks', () => {
  it('renders each block separately, with no blank line between entries', () => {
    render(<OtherTextBlocks blocks={['GENERAL NOTES', 'ALL DIMENSIONS IN MM']} />)

    expect(screen.getByText('GENERAL NOTES')).toBeInTheDocument()
    expect(screen.getByText('ALL DIMENSIONS IN MM')).toBeInTheDocument()
  })

  it('renders Markdown as Markdown — headings, lists, emphasis', () => {
    const { container } = render(<OtherTextBlocks blocks={['# Notes\n\n- one\n- **two**']} />)

    expect(screen.getByRole('heading', { name: 'Notes' })).toBeInTheDocument()
    expect(screen.getAllByRole('listitem')).toHaveLength(2)
    expect(container.querySelector('strong')?.textContent).toBe('two')
  })

  it('a numbered list keeps its numbers', () => {
    const { container } = render(<OtherTextBlocks blocks={['1. first\n2. second']} />)
    expect(container.querySelector('ol')).not.toBeNull()
  })

  it('renders an OCR HTML table as a real table, not as angle brackets', () => {
    render(<OtherTextBlocks blocks={[
      '<table><tr><td>MARK</td><td>QTY</td></tr><tr><td>A1</td><td>4</td></tr></table>',
    ]} />)

    expect(screen.getByRole('table')).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: 'MARK' })).toBeInTheDocument()
    expect(screen.getByRole('cell', { name: 'A1' })).toBeInTheDocument()
    expect(screen.queryByText(/<td>/)).not.toBeInTheDocument()
  })

  it('a table whose first row is numbers has no header row', () => {
    render(<OtherTextBlocks blocks={[
      '<table><tr><td>1</td><td>2.5</td></tr><tr><td>3</td><td>4</td></tr></table>',
    ]} />)

    expect(screen.queryAllByRole('columnheader')).toHaveLength(0)
    expect(screen.getAllByRole('row')).toHaveLength(2)
  })

  it('a single-row table is data, not a header over nothing', () => {
    render(<OtherTextBlocks blocks={['<table><tr><td>NOTE</td><td>X</td></tr></table>']} />)
    expect(screen.queryAllByRole('columnheader')).toHaveLength(0)
    expect(screen.getByRole('cell', { name: 'NOTE' })).toBeInTheDocument()
  })

  it('drops rows that are entirely empty', () => {
    render(<OtherTextBlocks blocks={[
      '<table><tr><td>A</td></tr><tr><td> </td></tr><tr><td>B</td></tr></table>',
    ]} />)
    expect(screen.getAllByRole('row')).toHaveLength(2)
  })

  it('renders Markdown pipe tables too', () => {
    render(<OtherTextBlocks blocks={['| A | B |\n|---|---|\n| 1 | 2 |']} />)
    expect(screen.getByRole('table')).toBeInTheDocument()
  })

  describe('model output is never executed', () => {
    it('a script inside a table cell stays text', () => {
      const { container } = render(<OtherTextBlocks blocks={[
        '<table><tr><td>A</td></tr><tr><td><script>window.__pwned = 1</script>x</td></tr></table>',
      ]} />)
      expect(container.querySelector('script')).toBeNull()
      expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined()
    })

    it('an onerror handler inside Markdown is not rendered as an element', () => {
      const { container } = render(<OtherTextBlocks blocks={[
        'hello <img src=x onerror="window.__pwned2 = 1"> world',
      ]} />)
      expect(container.querySelector('img')).toBeNull()
      expect(container.querySelector('[onerror]')).toBeNull()
    })

    it('a javascript: link is neutralised', () => {
      const { container } = render(<OtherTextBlocks blocks={['[click](javascript:alert(1))']} />)
      const href = container.querySelector('a')?.getAttribute('href') ?? ''
      expect(href.toLowerCase()).not.toContain('javascript:')
    })

    it('a table cell with markup shows only its text', () => {
      render(<OtherTextBlocks blocks={[
        '<table><tr><td>H</td></tr><tr><td><b onclick="x()">bold</b></td></tr></table>',
      ]} />)
      const cell = screen.getByRole('cell', { name: 'bold' })
      expect(cell.querySelector('b')).toBeNull()
    })
  })

  it('mixed Persian and English paragraphs pick their own direction', () => {
    const { container } = render(<OtherTextBlocks blocks={['یادداشت: see DWG 34-04']} />)
    expect(container.querySelector('p')).toHaveAttribute('dir', 'auto')
  })
})
