import { describe, expect, it } from 'vitest'
import { enDate, enDateTime, fa, faBytes, latinDate, num } from './format'

describe('fa', () => {
  it('writes Persian digits', () => {
    expect(fa(1234)).toBe('۱٬۲۳۴')
    expect(fa(0)).toBe('۰')
  })
})

describe('num', () => {
  it('writes Latin digits, grouped', () => {
    expect(num(1234)).toBe('1,234')
  })
})

describe('faBytes', () => {
  it.each([
    [0, '۰ بایت'],
    [512, '۵۱۲ بایت'],
    [1024, '۱ کیلوبایت'],
    [1536, '۱٫۵ کیلوبایت'],
    [5 * 1024 * 1024, '۵ مگابایت'],
    [3.25 * 1024 ** 3, '۳٫۳ گیگابایت'],
  ])('%d bytes is %s', (bytes, expected) => {
    expect(faBytes(bytes)).toBe(expected)
  })

  it('stops at gigabytes rather than running off the unit list', () => {
    expect(faBytes(2048 * 1024 ** 3)).toContain('گیگابایت')
  })
})

describe('dates', () => {
  it('latinDate is the Persian calendar in Latin digits, for the document lists', () => {
    const text = latinDate('2026-09-16T08:30:00Z')
    expect(text).not.toMatch(/[۰-۹]/)
    expect(text).toContain('1405')
  })

  it('enDateTime carries the time as well, in Latin digits', () => {
    const date = enDate('2026-09-16T08:30:00Z')
    const dateTime = enDateTime('2026-09-16T08:30:00Z')
    expect(dateTime.length).toBeGreaterThan(date.length)
    expect(dateTime).not.toMatch(/[۰-۹]/)
  })
})
