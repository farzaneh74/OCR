/* UTIF.js ships no types, and @types/utif pulls in all of @types/node for a
   Buffer overload and leaves out decodeImage's third argument. This is the part
   the panel uses, as UTIF 3.1.0 actually defines it. */
declare module 'utif' {
  /** One image file directory. Tags are keyed "t" + tag number ("t259" is
   *  Compression); width, height and data appear after decodeImage. */
  export interface IFD {
    [tag: `t${number}`]: number[] | Uint8Array | undefined
    width: number
    height: number
    data: Uint8Array
  }

  interface Decode {
    (buffer: ArrayBuffer): IFD[]
    /** Whether a CCITT Group 3 stream carries a 1-D/2-D tag bit after each EOL.
     *  decode() resets it to null, which makes the decoder guess. */
    _decodeG3: { allow2D: boolean | null }
  }

  const UTIF: {
    decode: Decode
    decodeImage(buffer: ArrayBuffer, ifd: IFD, ifds?: IFD[]): void
    toRGBA8(ifd: IFD): Uint8Array
  }
  export default UTIF
}
