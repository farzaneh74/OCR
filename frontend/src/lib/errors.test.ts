import { describe, expect, it } from 'vitest'
import { errorMessage } from './errors'

const axiosError = (detail: unknown, message = 'Request failed') =>
  Object.assign(new Error(message), { response: { data: { detail } } })

describe('errorMessage', () => {
  it('returns the string detail this API raises on purpose', () => {
    expect(errorMessage(axiosError('Document not found'))).toBe('Document not found')
  })

  it('names the field of a FastAPI 422 in Persian', () => {
    const error = axiosError([
      { loc: ['body', 'email'], msg: 'value is not a valid email address', type: 'x' },
    ])
    expect(errorMessage(error)).toBe('ایمیل: value is not a valid email address')
  })

  it('joins several validation problems rather than dropping all but one', () => {
    const error = axiosError([
      { loc: ['body', 'username'], msg: 'too short' },
      { loc: ['body', 'password'], msg: 'too short' },
    ])
    expect(errorMessage(error)).toBe('نام کاربری: too short · رمز عبور: too short')
  })

  it('keeps an unknown field name rather than hiding it', () => {
    expect(errorMessage(axiosError([{ loc: ['body', 'weird_field'], msg: 'bad' }])))
      .toBe('weird_field: bad')
  })

  it('uses the last string in loc, skipping list indices', () => {
    expect(errorMessage(axiosError([{ loc: ['body', 'role', 0], msg: 'bad' }])))
      .toBe('نقش: bad')
  })

  it('shows the bare message when loc names no field', () => {
    expect(errorMessage(axiosError([{ loc: ['body'], msg: 'Field required' }])))
      .toBe('Field required')
  })

  it('never returns an object — that is the white-screen crash', () => {
    const result = errorMessage(axiosError({ code: 42 }))
    expect(typeof result).toBe('string')
    expect(result).toBe('{"code":42}')
  })

  it('survives a circular detail', () => {
    const detail: Record<string, unknown> = {}
    detail.self = detail
    expect(errorMessage(axiosError(detail), 'fallback')).toBe('fallback')
  })

  it('falls back to the error message when there is no response', () => {
    expect(errorMessage(new Error('Network Error'))).toBe('Network Error')
  })

  it.each([undefined, null, 42, {}, axiosError('   ', '')])(
    'uses the fallback for %s',
    value => {
      expect(errorMessage(value, 'fallback')).toBe('fallback')
    },
  )

  it('has a Persian default fallback', () => {
    expect(errorMessage(undefined)).toBe('خطای غیرمنتظره')
  })

  it('an empty 422 list falls through to the message', () => {
    expect(errorMessage(axiosError([], 'boom'))).toBe('boom')
  })
})
