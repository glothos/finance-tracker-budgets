import { m } from "#/paraglide/messages";
import {
  BudgetsNotConfiguredError,
  type BudgetsProblem,
} from "#/lib/budgets-client";

//
// User-facing text for Budgets API problems, chosen by `code` (spec Errors).
// The English `error` from the API is only a fallback for a code this list
// does not know yet.

/** Every `code` the Budgets API can return (docs/budgets-api-spec.md#errors). */
export const BUDGETS_ERROR_CODES = [
  "unauthorized",
  "budget_limit_reached",
  "budget_not_found",
  "category_not_found",
  "budget_exists",
  "validation_error",
  "not_found",
  "method_not_allowed",
  "internal_error",
  "service_unavailable",
] as const;

export type BudgetsErrorCode = (typeof BUDGETS_ERROR_CODES)[number];

const MESSAGES: Record<
  BudgetsErrorCode,
  (problem: Pick<BudgetsProblem, "limit">) => string
> = {
  unauthorized: () => m.budgets_error_unauthorized(),
  // No upsell (spec Q28): the number only, from the API's `limit`.
  budget_limit_reached: ({ limit }) =>
    m.budgets_error_limit_reached({ limit: limit ?? 0 }),
  budget_not_found: () => m.budgets_error_budget_not_found(),
  category_not_found: () => m.budgets_error_category_not_found(),
  budget_exists: () => m.budgets_error_budget_exists(),
  validation_error: () => m.budgets_error_validation(),
  not_found: () => m.budgets_error_generic(),
  method_not_allowed: () => m.budgets_error_generic(),
  internal_error: () => m.budgets_error_generic(),
  service_unavailable: () => m.budgets_error_unavailable(),
};

export function isKnownBudgetsErrorCode(code: string): code is BudgetsErrorCode {
  return (BUDGETS_ERROR_CODES as readonly string[]).includes(code);
}

export function budgetsProblemMessage(
  problem: Pick<BudgetsProblem, "code" | "error" | "limit">,
): string {
  return isKnownBudgetsErrorCode(problem.code)
    ? MESSAGES[problem.code](problem)
    : problem.error;
}

/** Text for a thrown error (API unreachable, not configured). */
export function budgetsFailureMessage(error: unknown): string {
  return error instanceof BudgetsNotConfiguredError
    ? m.budgets_error_not_configured()
    : m.budgets_error_unavailable();
}
