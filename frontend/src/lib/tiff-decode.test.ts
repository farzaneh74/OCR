import { describe, expect, it } from 'vitest'
import { decodeTiff, type DecodedTiff } from './tiff-decode'
import { G3_1D, G4, JPEG_RGB, JPEG_YCBCR, LZW_RGB, UNSUPPORTED } from '../test/tiffs'

function buffer(base64: string): ArrayBuffer {
  const binary = atob(base64)
  const out = new Uint8Array(binary.length)
  for (let i = 0; i < binary.length; i++) out[i] = binary.charCodeAt(i)
  return out.buffer
}

/** The fixture with one first-IFD entry's value rewritten (little-endian). */
function withTag(base64: string, id: number, value: number): ArrayBuffer {
  const data = buffer(base64), view = new DataView(data)
  const ifd = view.getUint32(4, true)
  for (let i = 0, n = view.getUint16(ifd, true); i < n; i++) {
    const entry = ifd + 2 + 12 * i
    if (view.getUint16(entry, true) !== id) continue
    if (view.getUint16(entry + 2, true) === 3) view.setUint16(entry + 8, value, true)
    else view.setUint32(entry + 8, value, true)
  }
  return data
}

function pixel({ width, rgba }: DecodedTiff, x: number, y: number) {
  const i = (y * width + x) * 4
  return [rgba[i], rgba[i + 1], rgba[i + 2]]
}

const BLACK = [0, 0, 0], WHITE = [255, 255, 255], RED = [200, 30, 30]

function near(actual: number[], expected: number[], tolerance = 12) {
  expect(actual.every((v, i) => Math.abs(v - expected[i]) <= tolerance),
    `${actual} is not within ${tolerance} of ${expected}`).toBe(true)
}

describe('decodeTiff', () => {
  it('decodes a Group 4 bilevel scan', () => {
    const page = decodeTiff(buffer(G4))
    expect([page.width, page.height]).toEqual([48, 32])
    expect(page.rgba).toHaveLength(48 * 32 * 4)
    expect(pixel(page, 5, 5)).toEqual(BLACK)
    expect(pixel(page, 24, 24)).toEqual(WHITE)
  })

  it('decodes a 1-D Group 3 scan pixel for pixel, rather than guessing its coding', () => {
    expect(decodeTiff(buffer(G3_1D)).rgba).toEqual(decodeTiff(buffer(G4)).rgba)
  })

  it('decodes LZW RGB exactly', () => {
    const page = decodeTiff(buffer(LZW_RGB))
    expect(pixel(page, 5, 5)).toEqual(BLACK)
    expect(pixel(page, 40, 8)).toEqual(RED)
    expect(pixel(page, 24, 24)).toEqual(WHITE)
  })

  it('keeps the colours of a JPEG scanned as YCbCr', () => {
    const page = decodeTiff(buffer(JPEG_YCBCR))
    near(pixel(page, 5, 5), BLACK)
    near(pixel(page, 40, 8), RED)
    near(pixel(page, 24, 24), WHITE)
  })

  it('does not convert the colours of a JPEG stored as RGB a second time', () => {
    const page = decodeTiff(buffer(JPEG_RGB))
    near(pixel(page, 5, 5), BLACK)
    near(pixel(page, 40, 8), RED)
    near(pixel(page, 24, 24), WHITE)
  })

  it('refuses a compression it would decode to a blank page', () => {
    expect(() => decodeTiff(buffer(UNSUPPORTED))).toThrow('unsupported compression 34925')
  })

  it('refuses a sheet larger than a browser canvas before decoding it', () => {
    expect(() => decodeTiff(withTag(G4, 256, 40000))).toThrow('larger than a browser canvas')
  })

  it('refuses BigTIFF with a reason', () => {
    expect(() => decodeTiff(new Uint8Array([0x49, 0x49, 43, 0, 8, 0, 0, 0]).buffer)).toThrow('BigTIFF')
  })
})
