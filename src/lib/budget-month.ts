import { format } from "date-fns";

/**
 * The browser's local calendar month as `YYYY-MM`, for the Budgets API's
 * `?month=` parameter (docs/budgets-api-spec.md, Q1).
 *
 * Same logic as the dashboard's "current month" preset
 * (`getPeriodDates("current_month")` in src/routes/_authed/dashboard.tsx), so
 * budgets and the dashboard always show the same month.
 */
export function currentLocalMonth(now: Date = new Date()): string {
  return format(new Date(now.getFullYear(), now.getMonth(), 1), "yyyy-MM");
}
