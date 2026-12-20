/* ═══════════════════════════════════════════════════════════════════════════
   The words the panel uses for the API's codes, in one place.

   Each set pairs a Persian label with a tone - the NeginDS status hue it is
   drawn in. The tones are the design's: green for a finished, healthy thing,
   yellow for "a person should look", red for failed or set aside, blue for
   "in progress", purple for "a person changed this".
   ═══════════════════════════════════════════════════════════════════════════ */
import type { Tone } from '@/components/pill'

/* ── Why a sheet was set aside ────────────────────────────────────────────── */
export const REASONS: Record<string, { label: string; hint: string; english: string }> = {
  no_title_block: {
    label: 'کادر عنوان پیدا نشد',
    hint: 'سند احتمالاً ناقص اسکن شده یا کادر عنوان بیرون از کادر اسکن مانده است. اسکن را بررسی و دوباره وارد کنید.',
    english: 'No title block region above the confidence threshold',
  },
  pdf_no_drawing: {
    label: 'عدم وجود نقشه مهندسی (PDF)',
    hint: 'در صفحهٔ نخست این فایل PDF هیچ نقشهٔ مهندسی (کادر عنوان) تشخیص داده نشد. فایل را بررسی کنید؛ ممکن است صفحهٔ نخست جلد یا متن باشد و نقشه در صفحهٔ دیگری قرار داشته باشد.',
    english: 'No engineering drawing on the first page of the PDF',
  },
  pdf_unreadable: {
    label: 'فایل PDF خوانده نشد',
    hint: 'این فایل PDF باز یا به تصویر تبدیل نشد؛ ممکن است خراب، رمزگذاری‌شده یا خالی باشد. فایل سالم را دوباره وارد کنید.',
    english: 'The PDF could not be rasterised (empty, encrypted or corrupt)',
  },
  file_unreadable: {
    label: 'فایل خوانده نشد',
    hint: 'این فایل نه PDF است و نه تصویری که سامانه بتواند باز کند؛ ممکن است خراب، ناقص یا با پسوند نادرست ذخیره شده باشد. فایل سالم را دوباره وارد کنید.',
    english: 'The file is neither a PDF nor a readable image',
  },
  conflicting_title_blocks: {
    label: 'کادرهای عنوان متناقض',
    hint: 'چند کادر عنوان بدون هم‌پوشانی تشخیص داده شد؛ ممکن است دو سند با هم اسکن شده باشند.',
    english: 'Title block detections do not overlap',
  },
  title_block_ocr_failed: {
    label: 'خواندن کادر عنوان ناموفق',
    hint: 'پس از چند تلاش، خروجی خالی یا تکرارشونده بود. کیفیت اسکن را بررسی کنید.',
    english: 'Title block OCR failed',
  },
  no_drawing_number: {
    label: 'شماره نقشه پیدا نشد',
    hint: 'در کادر عنوان هیچ شماره نقشه‌ای خوانده نشد؛ برگه بدون شماره در درخت ثبت نمی‌شود. اسکن را بررسی کنید یا با وضوح بالاتر دوباره اسکن کنید.',
    english: 'No drawing number was read',
  },
  title_block_unreadable: {
    label: 'فیلد کلیدی ناخوانا',
    hint: 'یکی از سه فیلد کلیدی (شماره نقشه، بازنگری یا شرح) روی برگه هست اما خوانا نیست؛ نام فیلد در ستون توضیح آمده است.',
    english: 'A key field is printed but illegible',
  },
  processing_error: {
    label: 'خطا در پردازش',
    hint: 'پردازش این سند با خطا متوقف شد و سند خوانده نشد. متن خطا در ستون جزئیات آمده است؛ پس از رفع علت، دوباره تلاش کنید.',
    english: 'The pipeline stopped with an error',
  },
  model_server_unavailable: {
    label: 'سرور مدل در دسترس نبود',
    hint: 'سند پس از چند تلاش کنار گذاشته شد چون سرور مدل پاسخ نداد. ایرادی در اسکن نیست؛ پس از بالا آمدن سرور، دوباره تلاش کنید.',
    english: 'The model server did not answer',
  },
}

export const reasonLabel = (reason: string | null | undefined) =>
  reason ? (REASONS[reason]?.label ?? reason) : 'خطای پردازش'

/** The rejected page's three tiles, by the reasons each one counts. */
export const REASON_GROUPS = {
  title_block: ['no_title_block', 'conflicting_title_blocks', 'title_block_ocr_failed',
    'pdf_no_drawing'],
  unreadable: ['no_drawing_number', 'title_block_unreadable'],
  system: ['processing_error', 'model_server_unavailable', 'pdf_unreadable', 'file_unreadable'],
} as const

/* ── A sheet's file format ────────────────────────────────────────────────── */
export const FORMATS: Record<string, { label: string; tone: Tone }> = {
  pdf: { label: 'PDF', tone: 'danger' },
  image: { label: 'تصویر', tone: 'neutral' },
}

export const formatLabel = (format: string | null | undefined) =>
  format ? (FORMATS[format]?.label ?? format) : FORMATS.image.label

/** Whether a sheet came in as a PDF. */
export const isPdf = (format: string | null | undefined) => format === 'pdf'

/** The archive's Format column choices: the extension a sheet was uploaded as. */
export const FILE_FORMATS = ['tif', 'tiff', 'png', 'pdf', 'dwg'] as const

/** A file's extension, lower-case and without the dot ("" when it has none). */
export const fileExtension = (name: string | null | undefined) => {
  const match = /\.([A-Za-z0-9]{1,5})$/.exec((name ?? '').trim())
  return match ? match[1].toLowerCase() : ''
}

/** How a sheet's format is shown: its extension in capitals ("TIF", "PDF"), or
    the kind recorded for it when the file name carries no extension. */
export const extensionLabel = (name: string | null | undefined, format?: string | null) =>
  fileExtension(name).toUpperCase() || formatLabel(format)

/** A PDF stands out in red; every image format is neutral. */
export const extensionTone = (name: string | null | undefined, format?: string | null): Tone =>
  (fileExtension(name) || (isPdf(format) ? 'pdf' : '')) === 'pdf' ? FORMATS.pdf.tone : 'neutral'

/* ── Where a sheet came in from ───────────────────────────────────────────── */
export const SOURCES: Record<string, { label: string; tone: Tone }> = {
  upload: { label: 'آپلود', tone: 'neutral' },
  folder: { label: 'آرشیو', tone: 'neutral' },
  excel: { label: 'Excel', tone: 'success' },
}

/* ── A document's state, as the lists show it ─────────────────────────────── */
export function sheetState(d: { status?: string | null; is_edited?: boolean; warning_count?: number }):
  { label: string; tone: Tone } {
  if (d.status === 'pending' || d.status === 'processing') return { label: 'در حال پردازش', tone: 'info' }
  if (d.status === 'dirty' || d.status === 'failed') return { label: 'کنارگذاشته‌شده', tone: 'danger' }
  if (d.warning_count) return { label: 'نیازمند بررسی', tone: 'warning' }
  if (d.is_edited) return { label: 'اصلاح‌شده', tone: 'purple' }
  return { label: 'پردازش‌شده', tone: 'success' }
}

/** The set-aside reasons that are a failure of the pipeline rather than of the
    scan - the «خطا در پردازش» bucket. Mirrors the server's
    PROCESSING_ERROR_REASONS (app/pipeline/warnings.py). */
export const PROCESSING_ERROR_REASONS: readonly string[] = ['processing_error', 'model_server_unavailable']

/** A single uploaded file's state, for the ingest page's latest files: like
    `sheetState`, but telling a sheet that was set aside (کنارگذاشته‌شده) from
    one the pipeline failed on (خطا در پردازش). */
export function fileState(f: {
  status?: string | null; dirty_reason?: string | null; is_edited?: boolean; warning_count?: number
}): { label: string; tone: Tone } {
  if (f.status === 'failed'
    || (f.status === 'dirty' && PROCESSING_ERROR_REASONS.includes(f.dirty_reason ?? ''))) {
    return { label: 'خطا در پردازش', tone: 'danger' }
  }
  return sheetState(f)
}

/* ── Problem reports ──────────────────────────────────────────────────────── */
export const REPORT_CATEGORIES: { key: string; label: string; english: string }[] = [
  { key: 'wrong_data', label: 'اطلاعات اشتباه', english: 'Wrong data' },
  { key: 'unreadable_image', label: 'تصویر ناخوانا', english: 'Unreadable image' },
  { key: 'duplicate', label: 'سند تکراری', english: 'Duplicate' },
  { key: 'wrongly_rejected', label: 'نباید کنار گذاشته می‌شد', english: 'Wrongly set aside' },
  { key: 'other', label: 'سایر', english: 'Other' },
]
export const categoryLabel = (key: string) =>
  REPORT_CATEGORIES.find(c => c.key === key)?.label ?? key
export const categoryEnglish = (key: string) =>
  REPORT_CATEGORIES.find(c => c.key === key)?.english ?? key

export const REPORT_STATUS: Record<string, { label: string; english: string; tone: Tone }> = {
  new: { label: 'تازه', english: 'New', tone: 'primary' },
  in_progress: { label: 'در حال پیگیری', english: 'In progress', tone: 'warning' },
  closed: { label: 'بسته‌شده', english: 'Closed', tone: 'success' },
}

/* ── Runs ─────────────────────────────────────────────────────────────────── */
export const RUN_OUTCOMES: Record<string, { label: string; tone: Tone }> = {
  running: { label: 'در حال اجرا', tone: 'info' },
  ok: { label: 'موفق', tone: 'success' },
  dirty: { label: 'ردشده', tone: 'warning' },
  failed: { label: 'ناموفق', tone: 'danger' },
  retry: { label: 'تلاش دوباره', tone: 'orange' },
}

/* ── Services ─────────────────────────────────────────────────────────────── */
export const SERVICE_STATE: Record<string, { label: string; tone: Tone }> = {
  up: { label: 'در دسترس', tone: 'success' },
  down: { label: 'در دسترس نیست', tone: 'danger' },
  unknown: { label: 'نامعلوم', tone: 'neutral' },
}
