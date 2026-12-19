# Logos

## mobarakeh.svg  — REQUIRED, not yet present

The customer mark (مجتمع فولاد مبارکه اصفهان). Drop the official asset here as:

    public/logos/mobarakeh.svg      (preferred — vector, stays crisp at any size)
    public/logos/mobarakeh.png      (also fine; update the path in
                                     src/components/brand/partner-logos.tsx)

Until the file exists, `PartnerLogos` renders a plain-type fallback instead of a
broken image, so nothing looks broken in the meantime.

The mark is monochrome line-art, so it is inverted on the dark theme
(`dark:invert`). If you supply a version that already works on dark
backgrounds, drop that class.

## IRISA

Not a file. The IRISA mark is hand-authored inline SVG at
`src/components/brand/irisa-logo.tsx`, because an SVG loaded through `<img>`
cannot reach the page's fonts and the Persian wordmark (ایریسا) would fall back
to a system face.
