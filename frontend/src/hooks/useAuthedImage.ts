import { useEffect, useState } from 'react'
import { api } from '../services/api'
import { isTiff, viewableTiff } from '../lib/tiff'

/**
 * Loads an image through the authenticated API and hands back a blob URL.
 *
 * An <img src> cannot carry an Authorization header, so pointing it at a
 * protected endpoint would simply 401. Fetching the bytes with the API client
 * and wrapping them in an object URL keeps every scan behind the same login
 * check as the rest of the panel, with object storage never exposed to the
 * browser at all.
 *
 * A TIFF is decoded to a PNG first (lib/tiff.ts), because browsers other than
 * Safari cannot show one. `decoding` is true while that runs; `blob` and `url`
 * are then the PNG. Anything else is handed on exactly as it arrived.
 *
 * The object URL is revoked on unmount — without that, paging through a few
 * hundred A0 scans would hold every one of them in memory for the life of the
 * tab.
 *
 * The Blob itself is returned alongside the URL, because that revocation makes
 * the URL unsafe to hand to anyone else: a second tab pointed at it dies the
 * moment this component re-renders with a different sheet. A caller that needs
 * a URL to outlive this hook mints its own from the blob and owns it.
 */
export function useAuthedImage(path: string | null | undefined) {
  const [url, setUrl] = useState<string | null>(null)
  const [blob, setBlob] = useState<Blob | null>(null)
  const [error, setError] = useState(false)
  const [progress, setProgress] = useState(0)
  const [decoding, setDecoding] = useState(false)

  useEffect(() => {
    if (!path) { setUrl(null); return }

    let objectUrl: string | null = null
    let cancelled = false
    let tiff = false
    const controller = new AbortController()

    setUrl(null)
    setBlob(null)
    setError(false)
    setProgress(0)
    setDecoding(false)

    api.get(path.replace(/^\/api\/v1/, ''), {
      responseType: 'blob',
      signal: controller.signal,
      onDownloadProgress: e => {
        if (e.total) setProgress(Math.round((e.loaded / e.total) * 100))
      },
    })
      .then(async res => {
        let image = res.data as Blob
        if (await isTiff(image)) {
          if (cancelled) return
          tiff = true
          setDecoding(true)
          image = await viewableTiff(`${path}#${image.size}`, image, controller.signal)
        }
        if (cancelled) return
        objectUrl = URL.createObjectURL(image)
        setBlob(image)
        setUrl(objectUrl)
        setDecoding(false)
      })
      .catch(err => {
        if (cancelled || err.name === 'CanceledError' || err.name === 'AbortError') return
        // The viewer only says the image could not be loaded; why a TIFF could
        // not be decoded is worth having in the console.
        if (tiff) console.warn(err)
        setDecoding(false)
        setError(true)
      })

    return () => {
      cancelled = true
      controller.abort()
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [path])

  return { url, blob, error, progress, decoding }
}
