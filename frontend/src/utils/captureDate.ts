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
  /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?)?(Z|[+-]\d{2}:?\d{2})?$/i;

/**
 * Parse the wall-clock calendar date (and optional time) from an ISO-8601 capture timestamp:
 * - Explicit numeric timezone offsets (e.g. `2026-12-31T20:39:26-05:00`) preserve camera-local wall-clock date.
 * - Naive strings, date-only precision (`day`/`month`/`year`), and exact midnight `T00:00:00Z` archival
 *   stamps preserve the literal `YYYY-MM-DD` date without shifting across timezones.
 * - Non-midnight UTC `Z` instants (e.g. MP4/QuickTime `creation_time` `2027-01-01T00:07:22.000Z` when no
 *   camera timezone offset was recorded) convert into the viewer's local calendar date so evening videos
 *   group seamlessly with photos taken the same evening instead of bouncing to the next day.
 */
export function parseCaptureWallClock(
  iso: string | null | undefined,
  datePrecision?: 'year' | 'month' | 'day' | 'time' | null,
): CaptureWallClockParts | null {
  if (!iso) return null;
  const trimmed = iso.trim();
  const match = ISO_PREFIX_RE.exec(trimmed);
  if (match) {
    const year = Number(match[1]);
    const month = Number(match[2]);
    const day = Number(match[3]);
    const hour = match[4] !== undefined ? Number(match[4]) : undefined;
    const minute = match[5] !== undefined ? Number(match[5]) : undefined;
    const second = match[6] !== undefined ? Number(match[6]) : undefined;
    const tzSuffix = match[7] ?? '';

    const isUtcZ = tzSuffix.toUpperCase() === 'Z';
    const isDateOnlyPrecision =
      datePrecision === 'day' || datePrecision === 'month' || datePrecision === 'year';
    const isExactMidnightUtc =
      isUtcZ && hour === 0 && minute === 0 && (second === undefined || second === 0);

    if (isUtcZ && !isDateOnlyPrecision && !isExactMidnightUtc && hour !== undefined) {
      const parsedUtc = new Date(trimmed);
      if (!Number.isNaN(parsedUtc.getTime())) {
        return {
          year: parsedUtc.getFullYear(),
          month: parsedUtc.getMonth() + 1,
          day: parsedUtc.getDate(),
          hour: parsedUtc.getHours(),
          minute: parsedUtc.getMinutes(),
          second: parsedUtc.getSeconds(),
        };
      }
    }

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
        hour,
        minute,
        second,
      };
    }
  }
  const parsed = new Date(trimmed);
  if (Number.isNaN(parsed.getTime())) return null;
  return {
    year: parsed.getFullYear(),
    month: parsed.getMonth() + 1,
    day: parsed.getDate(),
    hour: parsed.getHours(),
    minute: parsed.getMinutes(),
    second: parsed.getSeconds(),
  };
}

/** Format an ISO-8601 capture timestamp as `Dec 31, 2026` in its calendar date. */
export function formatCaptureShortDate(
  iso: string | null | undefined,
  datePrecision?: 'year' | 'month' | 'day' | 'time' | null,
): string {
  const parts = parseCaptureWallClock(iso, datePrecision);
  if (!parts) return '';
  const monthName = SHORT_MONTHS[parts.month - 1] ?? '';
  return `${monthName} ${parts.day}, ${parts.year}`;
}

/** Format an ISO-8601 capture timestamp as `December 2026` in its calendar date. */
export function formatCaptureMonthYear(
  iso: string | null | undefined,
  datePrecision?: 'year' | 'month' | 'day' | 'time' | null,
): {
  label: string;
  year: number;
  month: number;
  monthName: string;
} | null {
  const parts = parseCaptureWallClock(iso, datePrecision);
  if (!parts) return null;
  const monthName = FULL_MONTHS[parts.month - 1] ?? '';
  return {
    label: `${monthName} ${parts.year}`,
    year: parts.year,
    month: parts.month,
    monthName,
  };
}
