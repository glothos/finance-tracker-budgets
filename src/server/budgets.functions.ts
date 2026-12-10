import { createServerFn } from "@tanstack/react-start";
import {
  issueBudgetsToken,
  type IssuedBudgetsToken,
} from "#/server/budgets-token.server";
import { env } from "#/server/env";
import { resolveSessionUser } from "#/server/session";

//
// Client-callable surface for the Python Budgets API. The browser calls the
// API directly with `Authorization: Bearer <token>`; this only issues the
// token (docs/contracts/ts-to-python-token.md) and tells the client where the
// API is (BUDGETS_API_PUBLIC_URL, a separate origin: spec Q15). Fetch a new
// token when the current one is near `expiresAt` or after a 401 from the API.

export interface BudgetsAccess extends IssuedBudgetsToken {
  /** Public origin of the Budgets API, no path. null = not configured. */
  apiUrl: string | null;
}

export const getBudgetsToken = createServerFn({ method: "GET" }).handler(
  async (): Promise<BudgetsAccess> => ({
    ...(await issueBudgetsToken(await resolveSessionUser())),
    apiUrl: env.budgetsApiPublicUrl,
  }),
);
