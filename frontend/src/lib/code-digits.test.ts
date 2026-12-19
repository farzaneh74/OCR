import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

/* Vazirmatn's `ss01` stylistic set draws 0–9 as Persian digits. It sat on the
   `.code` class - every drawing number, item number and revision - and the
   panel showed ۳۴-۰۴-۰۱ for 34-04-01. The tests run without CSS, so the only
   way to keep it out is to read the stylesheet. */
describe('index.css', () => {
  it('never turns on the stylistic set that draws Persian digits', () => {
    const css = readFileSync(resolve(__dirname, '../index.css'), 'utf-8')
    const rules = css.replace(/\/\*[\s\S]*?\*\//g, '')
    expect(rules).not.toMatch(/ss01/)
  })
})
