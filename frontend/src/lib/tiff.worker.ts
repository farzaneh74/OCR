import { decodeTiff } from './tiff-decode'

/* TIFF → PNG, off the main thread. An A0 scan is 139 Mpx; decoding it and
   encoding the PNG take seconds, and on the page's own thread that would freeze
   the viewer and everything else on the page for that long.

   The PNG is lossless, so the viewer zooms into exactly the pixels of the scan,
   and it is a plain image any <img> and any new tab can show. */
self.onmessage = async (event: MessageEvent<ArrayBuffer>) => {
  try {
    const { width, height, rgba } = decodeTiff(event.data)
    const canvas = new OffscreenCanvas(width, height)
    const context = canvas.getContext('2d')
    if (!context) throw new Error('no 2D canvas in this browser')
    // A view over UTIF's buffer, not a copy: for an A0 sheet that is 550 MB.
    const pixels = new Uint8ClampedArray(rgba.buffer as ArrayBuffer, rgba.byteOffset, rgba.length)
    context.putImageData(new ImageData(pixels, width, height), 0, 0)
    self.postMessage({ png: await canvas.convertToBlob({ type: 'image/png' }) })
  } catch (error) {
    self.postMessage({ error: error instanceof Error ? error.message : String(error) })
  }
}
