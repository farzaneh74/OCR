import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { forgetDecodedTiffs, isTiff, isTiffSignature, tiffToPng, viewableTiff } from './tiff'

const TIFF_LE = [0x49, 0x49, 42, 0], TIFF_BE = [0x4d, 0x4d, 0, 42]
const PNG = [0x89, 0x50, 0x4e, 0x47]

/* jsdom has no Worker. This one answers each message with whatever the test
   queued, after a tick, the way a real worker answers asynchronously. */
class FakeWorker {
  static instances: FakeWorker[] = []
  static reply: { png?: Blob; error?: string } | null = { png: new Blob(['png']) }
  onmessage: ((event: { data: unknown }) => void) | null = null
  onerror: ((event: { message: string }) => void) | null = null
  posted: unknown[] = []
  terminated = false
  constructor(public url: URL, public options: WorkerOptions) { FakeWorker.instances.push(this) }
  postMessage(data: unknown) {
    this.posted.push(data)
    const reply = FakeWorker.reply
    if (reply) setTimeout(() => this.onmessage?.({ data: reply }), 0)
  }
  terminate() { this.terminated = true }
}

beforeEach(() => {
  FakeWorker.instances = []
  FakeWorker.reply = { png: new Blob(['png']) }
  vi.stubGlobal('Worker', FakeWorker)
  forgetDecodedTiffs()
})

afterEach(() => vi.unstubAllGlobals())

describe('isTiffSignature', () => {
  it('knows both byte orders, whatever the file was called', () => {
    expect(isTiffSignature(new Uint8Array(TIFF_LE))).toBe(true)
    expect(isTiffSignature(new Uint8Array(TIFF_BE))).toBe(true)
  })

  it('recognises BigTIFF, so it fails with a reason and not as a broken image', () => {
    expect(isTiffSignature(new Uint8Array([0x49, 0x49, 43, 0]))).toBe(true)
    expect(isTiffSignature(new Uint8Array([0x4d, 0x4d, 0, 43]))).toBe(true)
  })

  it('leaves everything else alone', () => {
    expect(isTiffSignature(new Uint8Array(PNG))).toBe(false)
    expect(isTiffSignature(new Uint8Array([0x49, 0x49]))).toBe(false)
  })
})

describe('isTiff', () => {
  it('reads the signature from the blob', async () => {
    expect(await isTiff(new Blob([new Uint8Array([...TIFF_LE, 8, 0, 0, 0])]))).toBe(true)
    expect(await isTiff(new Blob([new Uint8Array([...PNG, 13, 10])]))).toBe(false)
    expect(await isTiff(new Blob([]))).toBe(false)
  })
})

describe('tiffToPng', () => {
  it('decodes in a module worker, hands it the bytes, and stops it once answered', async () => {
    const png = new Blob(['decoded'])
    FakeWorker.reply = { png }

    expect(await tiffToPng(new Blob([new Uint8Array(TIFF_LE)]))).toBe(png)

    const [worker] = FakeWorker.instances
    expect(worker.url.pathname).toMatch(/tiff\.worker\.ts$/)
    expect(worker.options).toEqual({ type: 'module' })
    expect(new Uint8Array(worker.posted[0] as ArrayBuffer)).toEqual(new Uint8Array(TIFF_LE))
    expect(worker.terminated).toBe(true)
  })

  it('rejects with the reason the worker gives', async () => {
    FakeWorker.reply = { error: 'unsupported compression 34925' }

    await expect(tiffToPng(new Blob(['x']))).rejects.toThrow('unsupported compression 34925')
    expect(FakeWorker.instances[0].terminated).toBe(true)
  })

  it('rejects when the worker itself fails', async () => {
    FakeWorker.reply = null
    const pending = tiffToPng(new Blob(['x']))
    await vi.waitFor(() => expect(FakeWorker.instances).toHaveLength(1))

    FakeWorker.instances[0].onerror?.({ message: 'out of memory' })

    await expect(pending).rejects.toThrow('out of memory')
    expect(FakeWorker.instances[0].terminated).toBe(true)
  })

  it('stops the worker as soon as the caller gives up', async () => {
    FakeWorker.reply = null
    const controller = new AbortController()
    const pending = tiffToPng(new Blob(['x']), controller.signal)
    await vi.waitFor(() => expect(FakeWorker.instances).toHaveLength(1))

    controller.abort()

    await expect(pending).rejects.toMatchObject({ name: 'AbortError' })
    expect(FakeWorker.instances[0].terminated).toBe(true)
  })

  it('does not start a worker for a caller that has already given up', async () => {
    const controller = new AbortController()
    controller.abort()

    await expect(tiffToPng(new Blob(['x']), controller.signal)).rejects.toMatchObject({ name: 'AbortError' })
    expect(FakeWorker.instances).toHaveLength(0)
  })
})

describe('viewableTiff', () => {
  it('decodes a sheet once, however often it is opened again', async () => {
    const first = await viewableTiff('/a#10', new Blob(['a']))
    const again = await viewableTiff('/a#10', new Blob(['a']))

    expect(again).toBe(first)
    expect(FakeWorker.instances).toHaveLength(1)
  })

  it('keeps only the last four, dropping the one opened longest ago', async () => {
    for (const key of ['/1', '/2', '/3', '/4']) await viewableTiff(key, new Blob(['x']))
    await viewableTiff('/1', new Blob(['x']))   // touched: now the most recent
    await viewableTiff('/5', new Blob(['x']))   // pushes out /2
    expect(FakeWorker.instances).toHaveLength(5)

    await viewableTiff('/1', new Blob(['x']))
    expect(FakeWorker.instances).toHaveLength(5)
    await viewableTiff('/2', new Blob(['x']))
    expect(FakeWorker.instances).toHaveLength(6)
  })

  it('does not remember a failure', async () => {
    FakeWorker.reply = { error: 'bad' }
    await expect(viewableTiff('/a', new Blob(['a']))).rejects.toThrow()

    FakeWorker.reply = { png: new Blob(['ok']) }
    await expect(viewableTiff('/a', new Blob(['a']))).resolves.toBeInstanceOf(Blob)
    expect(FakeWorker.instances).toHaveLength(2)
  })
})
