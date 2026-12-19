import { renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useAuthedImage } from './useAuthedImage'
import { api } from '../services/api'
import { deferred } from '../test/render'
import { viewableTiff } from '../lib/tiff'

// The signature check is real; only the worker-backed decode is replaced.
vi.mock('../lib/tiff', async importOriginal => ({
  ...await importOriginal<typeof import('../lib/tiff')>(),
  viewableTiff: vi.fn(),
}))
const decode = vi.mocked(viewableTiff)
const tiffBlob = () => new Blob([new Uint8Array([0x49, 0x49, 42, 0, 8, 0, 0, 0])])

describe('useAuthedImage', () => {
  let get: ReturnType<typeof vi.fn>
  let created: string[]
  let revoked: string[]

  beforeEach(() => {
    created = []
    revoked = []
    let n = 0
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => {
      const u = `blob:${++n}`
      created.push(u)
      return u
    })
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation(u => { revoked.push(u) })
    get = vi.spyOn(api, 'get') as unknown as ReturnType<typeof vi.fn>
  })

  afterEach(() => vi.restoreAllMocks())

  it('does nothing without a path', () => {
    const { result } = renderHook(() => useAuthedImage(null))
    expect(result.current).toMatchObject({ url: null, blob: null, error: false })
    expect(get).not.toHaveBeenCalled()
  })

  it('fetches through the API client, so the request carries the login', async () => {
    const blob = new Blob(['png'])
    get.mockResolvedValue({ data: blob })

    const { result } = renderHook(() => useAuthedImage('/api/v1/documents/revisions/r1/image'))

    await waitFor(() => expect(result.current.url).toBe('blob:1'))
    expect(result.current.blob).toBe(blob)
    // The client already prefixes /api/v1; sending it twice would 404.
    expect(get.mock.calls[0][0]).toBe('/documents/revisions/r1/image')
    expect(get.mock.calls[0][1]).toMatchObject({ responseType: 'blob' })
    // Not a TIFF, so handed on as it arrived.
    expect(decode).not.toHaveBeenCalled()
  })

  it('reports download progress', async () => {
    const pending = deferred<{ data: Blob }>()
    get.mockImplementation((_url: string, config: { onDownloadProgress: (e: object) => void }) => {
      config.onDownloadProgress({ loaded: 50, total: 200 })
      return pending.promise
    })

    const { result } = renderHook(() => useAuthedImage('/x'))

    await waitFor(() => expect(result.current.progress).toBe(25))
  })

  it('flags a failed download', async () => {
    get.mockRejectedValue(Object.assign(new Error('404'), { name: 'AxiosError' }))

    const { result } = renderHook(() => useAuthedImage('/x'))

    await waitFor(() => expect(result.current.error).toBe(true))
  })

  it('a cancelled download is not an error', async () => {
    get.mockRejectedValue(Object.assign(new Error('canceled'), { name: 'CanceledError' }))

    const { result } = renderHook(() => useAuthedImage('/x'))

    await new Promise(r => setTimeout(r, 0))
    expect(result.current.error).toBe(false)
  })

  it('revokes the blob URL on unmount, so a session of paging does not hold every scan', async () => {
    get.mockResolvedValue({ data: new Blob(['a']) })
    const { result, unmount } = renderHook(() => useAuthedImage('/x'))
    await waitFor(() => expect(result.current.url).toBe('blob:1'))

    unmount()

    expect(revoked).toEqual(['blob:1'])
  })

  it('switching sheets aborts the old download and ignores its late answer', async () => {
    const first = deferred<{ data: Blob }>()
    const signals: AbortSignal[] = []
    get.mockImplementation((path: string, config: { signal: AbortSignal }) => {
      signals.push(config.signal)
      return path === '/first' ? first.promise : Promise.resolve({ data: new Blob(['second']) })
    })

    const { result, rerender } = renderHook(({ path }) => useAuthedImage(path),
      { initialProps: { path: '/first' } })
    rerender({ path: '/second' })
    await waitFor(() => expect(result.current.url).toBe('blob:1'))

    first.resolve({ data: new Blob(['first']) })
    await new Promise(r => setTimeout(r, 0))

    expect(signals[0].aborted).toBe(true)
    expect(result.current.url).toBe('blob:1')
    expect(created).toHaveLength(1)
  })

  describe('a TIFF', () => {
    afterEach(() => decode.mockReset())

    it('is handed on as the PNG it decodes to, both as the URL and as the blob', async () => {
      const tiff = tiffBlob(), png = new Blob(['png'])
      get.mockResolvedValue({ data: tiff })
      decode.mockResolvedValue(png)

      const { result } = renderHook(() => useAuthedImage('/api/v1/documents/revisions/r1/image'))

      await waitFor(() => expect(result.current.url).toBe('blob:1'))
      expect(result.current.blob).toBe(png)
      expect(result.current.decoding).toBe(false)
      // Keyed on the path and the size, so the cache only answers for these bytes.
      expect(decode).toHaveBeenCalledWith(
        '/api/v1/documents/revisions/r1/image#8', tiff, expect.any(AbortSignal))
    })

    it('says it is decoding until the PNG is ready', async () => {
      const png = deferred<Blob>()
      get.mockResolvedValue({ data: tiffBlob() })
      decode.mockReturnValue(png.promise)

      const { result } = renderHook(() => useAuthedImage('/x'))

      await waitFor(() => expect(result.current.decoding).toBe(true))
      expect(result.current.url).toBeNull()

      png.resolve(new Blob(['png']))
      await waitFor(() => expect(result.current.url).toBe('blob:1'))
      expect(result.current.decoding).toBe(false)
    })

    it('that cannot be decoded is a failed image, with the reason in the console', async () => {
      const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
      get.mockResolvedValue({ data: tiffBlob() })
      decode.mockRejectedValue(new Error('TIFF could not be decoded: unsupported compression 34925'))

      const { result } = renderHook(() => useAuthedImage('/x'))

      await waitFor(() => expect(result.current.error).toBe(true))
      expect(result.current.decoding).toBe(false)
      expect(warn).toHaveBeenCalledWith(expect.objectContaining({ message: expect.stringContaining('34925') }))
    })

    it('switching sheets mid-decode cancels the decode and keeps its answer out', async () => {
      const png = deferred<Blob>()
      get.mockImplementation((path: string) =>
        Promise.resolve({ data: path === '/first' ? tiffBlob() : new Blob(['second']) }))
      decode.mockReturnValue(png.promise)

      const { result, rerender } = renderHook(({ path }) => useAuthedImage(path),
        { initialProps: { path: '/first' } })
      await waitFor(() => expect(result.current.decoding).toBe(true))
      const signal = decode.mock.calls[0][2] as AbortSignal

      rerender({ path: '/second' })
      await waitFor(() => expect(result.current.url).toBe('blob:1'))
      png.resolve(new Blob(['late']))
      await new Promise(r => setTimeout(r, 0))

      expect(signal.aborted).toBe(true)
      expect(result.current.decoding).toBe(false)
      expect(created).toHaveLength(1)
    })
  })
})
