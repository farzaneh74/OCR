import type { InternalAxiosRequestConfig } from 'axios'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api, authApi, documentsApi, ingestApi, systemApi, treeApi, usersApi } from './api'

/* The client is exercised for real; only the transport is replaced. Every
   request lands in `sent`, and the reply is whatever `respond` returns. */
let sent: InternalAxiosRequestConfig[] = []
let respond: (config: InternalAxiosRequestConfig) => { status: number; data?: unknown }

beforeEach(() => {
  sent = []
  respond = () => ({ status: 200, data: {} })
  api.defaults.adapter = async config => {
    sent.push(config)
    const { status, data } = respond(config)
    const response = { data, status, statusText: '', headers: {}, config }
    if (status >= 400) {
      throw Object.assign(new Error(`HTTP ${status}`), { response, config, isAxiosError: true })
    }
    return response
  }
})

afterEach(() => {
  vi.unstubAllGlobals()
})

/** The query string exactly as it would go on the wire. */
const url = (config: InternalAxiosRequestConfig) => api.getUri(config)

describe('authentication', () => {
  it('sends the stored token on every request', async () => {
    localStorage.setItem('token', 'secret')
    await documentsApi.get('d1')
    expect(sent[0].headers.Authorization).toBe('Bearer secret')
  })

  it('sends no Authorization header when signed out', async () => {
    await authApi.login('u', 'p')
    expect(sent[0].headers.Authorization).toBeUndefined()
  })

  it('a 401 anywhere signs the user out and returns them to the login page', async () => {
    const location = { pathname: '/browse', href: '/browse' }
    vi.stubGlobal('location', location)
    localStorage.setItem('token', 'expired')
    respond = () => ({ status: 401, data: { detail: 'Token invalid or expired' } })

    await expect(documentsApi.list({})).rejects.toThrow()

    expect(localStorage.getItem('token')).toBeNull()
    expect(location.href).toBe('/login')
  })

  it('a 401 on the login page itself does not reload it — that is a wrong password', async () => {
    const location = { pathname: '/login', href: '/login' }
    vi.stubGlobal('location', location)
    respond = () => ({ status: 401, data: { detail: 'Invalid credentials' } })

    await expect(authApi.login('u', 'bad')).rejects.toThrow()

    expect(location.href).toBe('/login')
  })

  it('a 403 is an answer, not a lost session', async () => {
    const location = { pathname: '/users', href: '/users' }
    vi.stubGlobal('location', location)
    localStorage.setItem('token', 'fine')
    respond = () => ({ status: 403 })

    await expect(usersApi.list()).rejects.toThrow()

    expect(localStorage.getItem('token')).toBe('fine')
    expect(location.href).toBe('/users')
  })
})

describe('the requests each call makes', () => {
  it('a tree path is repeated, not bracketed, because FastAPI reads path=a&path=b', async () => {
    await treeApi.browse(['34', '04'])
    expect(url(sent[0])).toBe('/api/v1/tree/browse?path=34&path=04')
  })

  it('the document list repeats path the same way and drops undefined filters', async () => {
    await documentsApi.list({ path: ['34'], q: undefined, has_warnings: true, page: 2 })
    expect(url(sent[0])).toBe('/api/v1/documents?path=34&has_warnings=true&page=2')
  })

  it('the first issue, whose revision code is empty, is asked for as such — not as "the latest"', async () => {
    await documentsApi.get('d1', '')
    expect(url(sent[0])).toBe('/api/v1/documents/d1?revision=')
  })

  it('a specific revision is asked for by code; the latest by asking for nothing', async () => {
    await documentsApi.get('d1', 'B')
    await documentsApi.get('d1')
    expect(url(sent[0])).toBe('/api/v1/documents/d1?revision=B')
    expect(url(sent[1])).toBe('/api/v1/documents/d1')
  })

  it.each([
    ['review', () => documentsApi.reviewWarning('r1', 'w1', { action: 'confirmed' }),
      'post', '/documents/revisions/r1/warnings/w1/review', { action: 'confirmed' }],
    ['reopen with a note', () => documentsApi.reopenWarning('r1', 'w1', 'why'),
      'post', '/documents/revisions/r1/warnings/w1/reopen', { note: 'why' }],
    ['reopen without one', () => documentsApi.reopenWarning('r1', 'w1'),
      'post', '/documents/revisions/r1/warnings/w1/reopen', {}],
    ['update', () => documentsApi.updateRevision('r1', { title_block: { scale: '1:10' } }),
      'patch', '/documents/revisions/r1', { title_block: { scale: '1:10' } }],
    ['reset', () => documentsApi.resetRevision('r1'), 'post', '/documents/revisions/r1/reset', undefined],
    ['retry', () => documentsApi.retryRevision('r1'), 'post', '/documents/revisions/r1/retry', undefined],
    ['retry over corrections', () => documentsApi.retryRevision('r1', true),
      'post', '/documents/revisions/r1/retry', { discard_corrections: true }],
    ['delete a revision', () => documentsApi.removeRevision('r1'), 'delete', '/documents/revisions/r1', undefined],
    ['delete a document', () => documentsApi.remove('d1'), 'delete', '/documents/d1', undefined],
    ['start a folder scan', () => ingestApi.folder('a/b', 'note'), 'post', '/ingest/folder',
      { relative_path: 'a/b', note: 'note' }],
    ['change password', () => authApi.changePassword('old', 'new-password'),
      'post', '/auth/change-password', { current_password: 'old', new_password: 'new-password' }],
    ['update a user', () => usersApi.update(3, { is_active: false }), 'patch', '/users/3',
      { is_active: false }],
  ] as const)('%s', async (_name, call, method, path, body) => {
    await call()
    expect(sent[0].method).toBe(method)
    expect(sent[0].url).toBe(path)
    if (body !== undefined) expect(JSON.parse(sent[0].data)).toEqual(body)
  })

  it('the rejected list passes the reason, category and search only when chosen', async () => {
    await systemApi.rejected(2, 50, { reason: 'no_title_block' })
    await systemApi.rejected()
    await systemApi.rejected(1, 50, { category: 'set_aside', q: 'scan' })
    expect(url(sent[0])).toBe('/api/v1/system/rejected?page=2&page_size=50&reason=no_title_block')
    expect(url(sent[1])).toBe('/api/v1/system/rejected?page=1&page_size=50')
    expect(url(sent[2])).toBe('/api/v1/system/rejected?page=1&page_size=50&category=set_aside&q=scan')
  })

  it('the final-review list sends paging and the search only when given', async () => {
    await documentsApi.finalReview(2, 50, 'pump')
    await documentsApi.finalReview()
    expect(url(sent[0])).toBe('/api/v1/documents/final-review?page=2&page_size=50&q=pump')
    expect(url(sent[1])).toBe('/api/v1/documents/final-review?page=1&page_size=50')
  })

  it('an upload is multipart, one part per file, with the note', async () => {
    const files = [new File(['a'], 'a.png'), new File(['b'], 'b.png')]
    await ingestApi.upload(files, 'desk scans')

    const form = sent[0].data as FormData
    expect(form.getAll('files').map(f => (f as File).name)).toEqual(['a.png', 'b.png'])
    expect(form.get('note')).toBe('desk scans')
  })

  it('upload progress is reported as a whole percentage', async () => {
    const progress = vi.fn()
    api.defaults.adapter = async config => {
      config.onUploadProgress?.({ loaded: 1, total: 3 } as never)
      return { data: {}, status: 200, statusText: '', headers: {}, config }
    }

    await ingestApi.upload([new File(['a'], 'a.png')], undefined, progress)

    expect(progress).toHaveBeenCalledWith(33)
  })

  it('large A0 uploads are never cut off by a client timeout', () => {
    expect(api.defaults.timeout).toBe(0)
    expect(api.defaults.maxBodyLength).toBe(Infinity)
  })
})
