import UTIF, { type IFD } from 'utif'

/**
 * A TIFF scan, decoded to RGBA pixels.
 *
 * Runs inside the TIFF worker (tiff.worker.ts), and is kept apart from it so it
 * can be tested without a browser.
 *
 * UTIF decodes what it can. When it cannot, it writes a line to the console and
 * hands back a blank or garbled page, which the viewer would show as if it were
 * the scan. Anything outside what it is known to decode correctly is therefore
 * refused here with a reason, and the viewer reports that it could not load the
 * image.
 */

// Compression codes UTIF 3.1.0 decodes: none, CCITT G3 and G4, LZW, old- and
// new-style JPEG, Deflate, PackBits. Code 2 (CCITT 1-D) and 32946 (old
// Deflate) appear in later releases only.
const COMPRESSIONS = new Set([1, 3, 4, 5, 6, 7, 8, 32773])

// Photometric interpretation → the bit depths toRGBA8 converts. 0 WhiteIsZero,
// 1 BlackIsZero, 2 RGB (and YCbCr once the JPEG decoder has turned it into
// RGB), 3 palette, 5 CMYK.
const DEPTHS: Record<number, number[]> = {
  0: [1, 4, 8], 1: [1, 2, 8, 16], 2: [8, 16], 3: [8], 5: [8],
}

// The largest canvas Chrome will allocate. An A0 sheet at 300 dpi is
// 9933 × 14043 ≈ 139 Mpx, about half of this.
const MAX_SIDE = 32767
const MAX_AREA = 16384 * 16384

// An Adobe APP14 segment with transform 0: "these three channels are RGB, do
// not convert them". See withoutColourTransform.
const ADOBE_RGB = [0xff, 0xee, 0x00, 0x0e, 0x41, 0x64, 0x6f, 0x62, 0x65, 0x00, 0x64, 0x00, 0x00, 0x00, 0x00, 0x00]

export interface DecodedTiff {
  width: number
  height: number
  rgba: Uint8Array
}

function tag(ifd: IFD, id: number): number | undefined {
  return ifd[`t${id}`]?.[0]
}

/**
 * The page to show: the first that is not a reduced-resolution preview
 * (NewSubfileType bit 0). A scanned sheet is a single page; a multi-page file
 * shows its first.
 */
function mainPage(ifds: IFD[]): IFD | undefined {
  const images = ifds.filter(ifd => tag(ifd, 256) && tag(ifd, 257))
  return images.find(ifd => ((tag(ifd, 254) ?? 0) & 1) === 0) ?? images[0]
}

/**
 * A JPEG-compressed TIFF whose Photometric tag says RGB holds RGB samples in
 * the JPEG stream itself (TIFF Technote 2). UTIF's JPEG decoder assumes every
 * three-channel JPEG is YCbCr unless an Adobe marker says otherwise, so it
 * converted the colours a second time — white came out magenta. The shared
 * JPEGTables are prefixed to every strip, so one marker there covers the page.
 */
function withoutColourTransform(tables: Uint8Array): Uint8Array {
  if (tables[0] !== 0xff || tables[1] !== 0xd8) return tables
  const out = new Uint8Array(tables.length + ADOBE_RGB.length)
  out.set(tables.subarray(0, 2))
  out.set(ADOBE_RGB, 2)
  out.set(tables.subarray(2), 2 + ADOBE_RGB.length)
  return out
}

export function decodeTiff(buffer: ArrayBuffer): DecodedTiff {
  const head = new Uint8Array(buffer, 0, Math.min(4, buffer.byteLength))
  if (head[2] === 43 || head[3] === 43) throw new Error('BigTIFF is not supported')

  const ifds = UTIF.decode(buffer)
  const page = mainPage(ifds)
  if (!page) throw new Error('no image in the file')

  const width = tag(page, 256)!, height = tag(page, 257)!
  if (width > MAX_SIDE || height > MAX_SIDE || width * height > MAX_AREA) {
    throw new Error(`${width} × ${height} is larger than a browser canvas`)
  }

  const compression = tag(page, 259) ?? 1
  if (!COMPRESSIONS.has(compression)) throw new Error(`unsupported compression ${compression}`)

  if (compression === 3) {
    // UTIF guesses whether rows are 1-D or 2-D coded from the bit after the
    // first EOL. In a 1-D file that bit is just the start of the next row, so
    // the guess is a coin toss, and a wrong one garbles every row. The file
    // states it outright in T4Options bit 0.
    UTIF.decode._decodeG3.allow2D = ((tag(page, 292) ?? 0) & 1) === 1
  }
  const tables = page.t347
  if (compression === 7 && tag(page, 262) === 2 && tables instanceof Uint8Array) {
    page.t347 = withoutColourTransform(tables)
  }

  UTIF.decodeImage(buffer, page, ifds)

  // Read after decoding: the JPEG decoders rewrite YCbCr (6) to RGB (2).
  const photometric = tag(page, 262) ?? 1
  const depth = Math.min(32, tag(page, 258) ?? 1)
  if (!DEPTHS[photometric]?.includes(depth)) {
    throw new Error(`unsupported photometric ${photometric} at ${depth} bits`)
  }

  return { width: page.width, height: page.height, rgba: UTIF.toRGBA8(page) }
}
