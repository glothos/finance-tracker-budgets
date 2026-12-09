import { createServerFn } from "@tanstack/react-start";
import {
  issueBudgetsToken,
  type IssuedBudgetsToken,
} from "#/server/budgets-token.server";
import { resolveSessionUser } from "#/server/session";

//
// Client-callable surface for the Python Budgets API. The browser calls the
// API directly with `Authorization: Bearer <token>`; this only issues the
// token (docs/contracts/ts-to-python-token.md). Fetch a new one when the
// current one is near `expiresAt` or after a 401 from the API.

export const getBudgetsToken = createServerFn({ method: "GET" }).handler(
  async (): Promise<IssuedBudgetsToken> =>
    issueBudgetsToken(await resolveSessionUser()),
);
