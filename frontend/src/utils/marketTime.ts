export const NY_TIME_ZONE = 'America/New_York';

const ISO_CALENDAR_DATE_PATTERN = /^\d{4}-\d{2}-\d{2}$/;

const nyDateFormatter = new Intl.DateTimeFormat('en-CA', {
  timeZone: NY_TIME_ZONE,
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
});

/**
 * Returns the canonical `YYYY-MM-DD` trading calendar date in `America/New_York`
 * for the given `Date` (or the current instant when omitted), automatically
 * accounting for US Daylight Saving Time (EST vs. EDT).
 */
export function getCurrentNyTradingDate(referenceDate: Date = new Date()): string {
  const parts = nyDateFormatter.formatToParts(referenceDate);
  const year = parts.find((p) => p.type === 'year')?.value;
  const month = parts.find((p) => p.type === 'month')?.value;
  const day = parts.find((p) => p.type === 'day')?.value;

  if (!year || !month || !day) {
    throw new Error('Unable to format America/New_York trading date via Intl.DateTimeFormat.');
  }

  return `${year}-${month}-${day}`;
}

/**
 * Converts an API timestamp or date string into the canonical `America/New_York`
 * `T_0` trading date (`YYYY-MM-DD`).
 *
 * - Pure `YYYY-MM-DD` strings are preserved verbatim without timezone shift.
 * - Full ISO-8601 timestamps (e.g. `2026-11-20T00:15:00Z`) are converted into
 *   `America/New_York` (`2026-11-19`) instead of slicing the UTC prefix.
 * - Missing or unparseable values resolve to the current `America/New_York` date.
 */
export function formatNyTradingDate(input?: string | Date | null): string {
  if (input instanceof Date) {
    if (!Number.isNaN(input.getTime())) {
      return getCurrentNyTradingDate(input);
    }
    return getCurrentNyTradingDate();
  }

  const trimmed = (input ?? '').trim();
  if (!trimmed) {
    return getCurrentNyTradingDate();
  }

  if (ISO_CALENDAR_DATE_PATTERN.test(trimmed)) {
    return trimmed;
  }

  const parsed = new Date(trimmed);
  if (!Number.isNaN(parsed.getTime())) {
    return getCurrentNyTradingDate(parsed);
  }

  return getCurrentNyTradingDate();
}
