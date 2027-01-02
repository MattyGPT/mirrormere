import { describe, expect, it } from 'vitest';
import {
  formatCaptureMonthYear,
  formatCaptureShortDate,
  parseCaptureWallClock,
} from '../captureDate';

describe('captureDate wall-clock parsing', () => {
  it('preserves camera-local date for timestamps with explicit numeric timezone offsets', () => {
    const parts = parseCaptureWallClock('2026-12-31T20:39:26.391-05:00', 'time');
    expect(parts).toEqual({
      year: 2026,
      month: 12,
      day: 31,
      hour: 20,
      minute: 39,
      second: 26,
    });
    expect(formatCaptureShortDate('2026-12-31T20:39:26.391-05:00', 'time')).toBe('Dec 31, 2026');
    expect(formatCaptureMonthYear('2026-12-31T20:39:26.391-05:00', 'time')?.label).toBe(
      'December 2026',
    );
  });

  it('converts non-midnight UTC Z instants (e.g. MP4 creation_time) to local wall-clock calendar date', () => {
    const iso = '2027-01-01T00:07:22.000Z';
    const expectedLocal = new Date(iso);
    const parts = parseCaptureWallClock(iso, 'time');
    expect(parts).toEqual({
      year: expectedLocal.getFullYear(),
      month: expectedLocal.getMonth() + 1,
      day: expectedLocal.getDate(),
      hour: expectedLocal.getHours(),
      minute: expectedLocal.getMinutes(),
      second: expectedLocal.getSeconds(),
    });
  });

  it('preserves literal calendar date for date-only precision and exact midnight archival Z stamps', () => {
    expect(parseCaptureWallClock('2027-01-01T00:00:00Z', 'time')).toEqual({
      year: 2027,
      month: 1,
      day: 1,
      hour: 0,
      minute: 0,
      second: 0,
    });
    expect(parseCaptureWallClock('2027-01-01T00:07:22.000Z', 'day')).toEqual({
      year: 2027,
      month: 1,
      day: 1,
      hour: 0,
      minute: 7,
      second: 22,
    });
    expect(parseCaptureWallClock('1998-06-15', 'day')).toEqual({
      year: 1998,
      month: 6,
      day: 15,
      hour: undefined,
      minute: undefined,
      second: undefined,
    });
  });
});
