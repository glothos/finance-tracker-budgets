import { afterEach, describe, expect, it, vi } from "vitest";
import { currentLocalMonth } from "#/lib/budget-month";

// `currentLocalMonth()` must pick the same month as the dashboard's
// "current month" preset (`getPeriodDates("current_month")` in
// src/routes/_authed/dashboard.tsx): the browser's local calendar month.
// The Budgets API receives it as `?month=YYYY-MM` (spec Q1).

const originalTZ = process.env.TZ;

function withTimeZone<T>(tz: string, run: () => T): T {
  process.env.TZ = tz;
  try {
    return run();
  } finally {
    if (originalTZ === undefined) delete process.env.TZ;
    else process.env.TZ = originalTZ;
  }
}

describe("currentLocalMonth", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("formats the local month as YYYY-MM, zero-padded", () => {
    expect(currentLocalMonth(new Date(2027, 2, 15, 12, 0))).toBe("2027-03");
    expect(currentLocalMonth(new Date(2026, 11, 31, 12, 0))).toBe("2026-12");
  });

  it("uses the first and last local minute of a month", () => {
    expect(currentLocalMonth(new Date(2027, 0, 1, 0, 0))).toBe("2027-01");
    expect(currentLocalMonth(new Date(2027, 0, 31, 23, 59))).toBe("2027-01");
    expect(currentLocalMonth(new Date(2027, 1, 1, 0, 0))).toBe("2027-02");
  });

  it("follows the local time zone, not UTC", () => {
    // 2027-01-31 23:30 UTC is already February in Warsaw (UTC+1)...
    const instant = new Date("2027-01-31T23:30:00Z");
    expect(withTimeZone("Europe/Warsaw", () => currentLocalMonth(instant))).toBe("2027-02");
    // ...and 2027-02-01 01:00 UTC is still January in Sao Paulo (UTC-3).
    const later = new Date("2027-02-01T01:00:00Z");
    expect(withTimeZone("America/Sao_Paulo", () => currentLocalMonth(later))).toBe("2027-01");
    expect(withTimeZone("UTC", () => currentLocalMonth(later))).toBe("2027-02");
  });

  it("defaults to now", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date(2027, 6, 4, 9, 30));
    expect(currentLocalMonth()).toBe("2027-07");
  });
});
