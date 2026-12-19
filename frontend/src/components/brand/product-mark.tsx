import { useId } from 'react'
import { cn } from '@/lib/utils'

/**
 * The product mark — مرکز اسناد هوشمند.
 *
 * An engineering sheet being scanned into data: a white drawing with a part
 * view and a title block, crossed by the mint scan beam. It says what the
 * system does — turning scanned drawings into structured records.
 *
 * useId() namespaces the gradients and clip path, so the mark can render any
 * number of times on a page. Below ~20px the detail turns to mush, so pass
 * `small` for the favicon-weight cut (dog-ear kept, frame and centre lines
 * dropped, heavier strokes).
 *
 * The brand hues are fixed rather than tokenised: a logo that changes colour
 * with the theme is no longer the logo.
 */
export function ProductMark({
  size = 32,
  small = false,
  className,
  ...props
}: Omit<React.ComponentProps<'svg'>, 'width' | 'height'> & { size?: number; small?: boolean }) {
  const id = useId()
  const bg = `${id}-bg`, beam = `${id}-beam`, clip = `${id}-clip`

  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      className={cn('shrink-0', className)}
      aria-hidden
      {...props}
    >
      <defs>
        <linearGradient id={bg} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#6B7CFF" />
          <stop offset="1" stopColor="#3641F5" />
        </linearGradient>
        {!small && (
          <>
            <linearGradient id={beam} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0" stopColor="#5EF2C8" stopOpacity="0" />
              <stop offset="1" stopColor="#5EF2C8" stopOpacity=".42" />
            </linearGradient>
            <clipPath id={clip}>
              <path d="M5.8 8H23.4L27 11.6V23.2A.8 .8 0 0 1 26.2 24H5.8A.8 .8 0 0 1 5 23.2V8.8A.8 .8 0 0 1 5.8 8Z" />
            </clipPath>
          </>
        )}
      </defs>
      <rect width="32" height="32" rx="8" fill={`url(#${bg})`} />
      {small ? (
        <>
          <path d="M5.4 7.5H22.5L27 12V23.6A.9 .9 0 0 1 26.1 24.5H5.4A.9 .9 0 0 1 4.5 23.6V8.4A.9 .9 0 0 1 5.4 7.5Z" fill="#FFFFFF" />
          <path d="M22.5 7.5V12H27Z" fill="#B8C2FF" />
          <circle cx="11" cy="19" r="2.6" fill="none" stroke="#465FFF" strokeWidth="2.2" />
          <rect x="17" y="17.6" width="7.8" height="5" rx=".7" fill="#465FFF" />
          <path d="M2.5 13.6H29.5" stroke="#5EF2C8" strokeWidth="2.6" strokeLinecap="round" />
        </>
      ) : (
        <>
          <path d="M5.8 8H23.4L27 11.6V23.2A.8 .8 0 0 1 26.2 24H5.8A.8 .8 0 0 1 5 23.2V8.8A.8 .8 0 0 1 5.8 8Z" fill="#FFFFFF" />
          <rect x="5" y="8" width="22" height="6.4" fill={`url(#${beam})`} clipPath={`url(#${clip})`} />
          <path d="M23.4 8V11.6H27Z" fill="#C9D0FF" />
          <path d="M7 10H22.6M7 10V22H25V13" fill="none" stroke="#B8C2FF" strokeWidth=".9" strokeLinejoin="round" />
          <circle cx="11.6" cy="18" r="2.3" fill="none" stroke="#465FFF" strokeWidth="1.4" />
          <path d="M11.6 15V21M8.6 18H14.6" stroke="#8C9BFF" strokeWidth=".8" strokeLinecap="round" />
          <rect x="17.8" y="17.4" width="7.2" height="4.6" rx=".5" fill="#465FFF" />
          <path d="M17.8 19.7H25M21.3 17.4V19.7" stroke="#FFFFFF" strokeWidth=".75" opacity=".75" />
          <path d="M3 14.4H29" stroke="#5EF2C8" strokeWidth="1.7" strokeLinecap="round" />
        </>
      )}
    </svg>
  )
}
