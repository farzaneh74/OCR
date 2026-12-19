/**
 * TIFF scans, made viewable.
 *
 * Of the browsers in use only Safari renders TIFF in an <img>. And a sheet that
 * did not need turning reaches the panel as the file that was uploaded — the
 * API keeps a straightened PNG only for sheets it rotated — so every upright
 * .tif or .tiff scan showed as nothing. A TIFF is decoded in a worker and
 * handed to the viewer as a PNG; every other image passes through untouched.
 */

/** Read from the bytes, not from the name or the Content-Type: the API labels a
 *  ".tif" upload image/tif and a ".tiff" one image/tiff. "II*\0" is
 *  little-endian, "MM\0*" big-endian; 43 in place of 42 is BigTIFF, which is
 *  recognised here so it fails with a reason instead of as a broken image. */
export function isTiffSignature(head: Uint8Array): boolean {
  if (head.length < 4) return false
  const le = head[0] === 0x49 && head[1] === 0x49 && (head[2] === 42 || head[2] === 43) && head[3] === 0
  const be = head[0] === 0x4d && head[1] === 0x4d && head[2] === 0 && (head[3] === 42 || head[3] === 43)
  return le || be
}

/* FileReader rather than blob.arrayBuffer(): the same in every browser the
   panel supports, and the one jsdom implements, so the tests run this path. */
function readBuffer(blob: Blob): Promise<ArrayBuffer> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(reader.result as ArrayBuffer)
    reader.onerror = () => reject(reader.error)
    reader.readAsArrayBuffer(blob)
  })
}

export async function isTiff(blob: Blob): Promise<boolean> {
  return isTiffSignature(new Uint8Array(await readBuffer(blob.slice(0, 4))))
}

function abortError() {
  return new DOMException('The TIFF decode was cancelled', 'AbortError')
}

/** Decodes in a worker of its own, terminated as soon as it answers or the
 *  caller gives up, so a sheet abandoned halfway stops using the CPU at once. */
export async function tiffToPng(tiff: Blob, signal?: AbortSignal): Promise<Blob> {
  const buffer = await readBuffer(tiff)
  if (signal?.aborted) throw abortError()

  return new Promise<Blob>((resolve, reject) => {
    const worker = new Worker(new URL('./tiff.worker.ts', import.meta.url), { type: 'module' })
    const finish = () => {
      worker.terminate()
      signal?.removeEventListener('abort', onAbort)
    }
    const onAbort = () => { finish(); reject(abortError()) }
    signal?.addEventListener('abort', onAbort)

    worker.onmessage = (event: MessageEvent<{ png?: Blob; error?: string }>) => {
      finish()
      if (event.data.png) resolve(event.data.png)
      else reject(new Error(`TIFF could not be decoded: ${event.data.error}`))
    }
    worker.onerror = event => { finish(); reject(new Error(`TIFF worker failed: ${event.message}`)) }
    // Transferred, not copied: the buffer is the whole scan.
    worker.postMessage(buffer, [buffer])
  })
}

/* The last few decoded sheets. Moving between the revisions of a drawing and
   back would otherwise decode the same A0 scan again each time. Each entry is
   one PNG, a few MB for a line drawing. */
const RECENT_LIMIT = 4
const recent = new Map<string, Blob>()

/** `key` names the image: the API path plus the size of what it returned, so
 *  the cache never answers for bytes other than the ones it decoded. */
export async function viewableTiff(key: string, tiff: Blob, signal?: AbortSignal): Promise<Blob> {
  const hit = recent.get(key)
  if (hit) {
    recent.delete(key)
    recent.set(key, hit)
    return hit
  }
  const png = await tiffToPng(tiff, signal)
  recent.set(key, png)
  if (recent.size > RECENT_LIMIT) recent.delete(recent.keys().next().value!)
  return png
}

/** For tests: start each one with nothing decoded. */
export function forgetDecodedTiffs() {
  recent.clear()
}
