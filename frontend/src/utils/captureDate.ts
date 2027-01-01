const SHORT_MONTHS = [
  'Jan',
  'Feb',
  'Mar',
  'Apr',
  'May',
  'Jun',
  'Jul',
  'Aug',
  'Sep',
  'Oct',
  'Nov',
  'Dec',
] as const;

const FULL_MONTHS = [
  'January',
  'February',
  'March',
  'April',
  'May',
  'June',
  'July',
  'August',
  'September',
  'October',
  'November',
  'December',
] as const;

export interface CaptureWallClockParts {
  year: number;
  month: number; // 1-12
  day: number; // 1-31
  hour?: number;
  minute?: number;
  second?: number;
}

const ISO_PREFIX_RE =
  /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?/;

/**
 * Parse the wall-clock calendar date (and optional time) directly from an ISO-8601
 * capture timestamp such as `2026-12-31T20:57:35.130-05:00` or `2026-12-31T20:57:35.000Z`
 * without converting the camera-local offset back into UTC.
 */
export function parseCaptureWallClock(
  iso: string | null | undefined,
): CaptureWallClockParts | null {
  if (!iso) return null;
  const trimmed = iso.trim();
  const match = ISO_PREFIX_RE.exec(trimmed);
  if (match) {
    const year = Number(match[1]);
    const month = Number(match[2]);
    const day = Number(match[3]);
    if (
      Number.isFinite(year) &&
      month >= 1 &&
      month <= 12 &&
      day >= 1 &&
      day <= 31
    ) {
      return {
        year,
        month,
        day,
        hour: match[4] !== undefined ? Number(match[4]) : undefined,
        minute: match[5] !== undefined ? Number(match[5]) : undefined,
        second: match[6] !== undefined ? Number(match[6]) : undefined,
      };
    }
  }
  const parsed = new Date(trimmed);
  if (Number.isNaN(parsed.getTime())) return null;
  return {
    year: parsed.getUTCFullYear(),
    month: parsed.getUTCMonth() + 1,
    day: parsed.getUTCDate(),
    hour: parsed.getUTCHours(),
    minute: parsed.getUTCMinutes(),
    second: parsed.getUTCSeconds(),
  };
}

/** Format an ISO-8601 capture timestamp as `Dec 31, 2026` in its camera-local calendar date. */
export function formatCaptureShortDate(iso: string | null | undefined): string {
  const parts = parseCaptureWallClock(iso);
  if (!parts) return '';
  const monthName = SHORT_MONTHS[parts.month - 1] ?? '';
  return `${monthName} ${parts.day}, ${parts.year}`;
}

/** Format an ISO-8601 capture timestamp as `December 2026` in its camera-local calendar date. */
export function formatCaptureMonthYear(iso: string | null | undefined): {
  label: string;
  year: number;
  month: number;
  monthName: string;
} | null {
  const parts = parseCaptureWallClock(iso);
  if (!parts) return null;
  const monthName = FULL_MONTHS[parts.month - 1] ?? '';
  return {
    label: `${monthName} ${parts.year}`,
    year: parts.year,
    month: parts.month,
    monthName,
  };
}
