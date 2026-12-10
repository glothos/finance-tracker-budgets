//
// Browser client for the Python Budgets API
// (docs/contracts/browser-to-python-api.md). The API lives on its own origin
// (BUDGETS_API_PUBLIC_URL, spec Q15), so every call is a cross-origin fetch
// with `Authorization: Bearer <token>` and no cookies.
//
// Return convention, same as the app's server functions: success data, or
// `{ error, code, limit?, errors?, status }` for any problem document, so
// route code branches with `"error" in result`. Throws only when the API
// cannot be reached, is not configured, or answers with something that is
// not a problem document.
//
// No server-only imports: this module runs in the browser.

export const BUDGETS_API_PREFIX = "/budgets-api/v1";

/** Refresh the token this many seconds before its `exp`, so a request never
 * leaves with a token that expires in flight. */
const TOKEN_REFRESH_MARGIN_S = 30;

export interface Budget {
  id: string;
  /** null = the category was deleted (orphaned budget). */
  category_id: string | null;
  limit_minor: number;
  spent_minor: number;
  remaining_minor: number;
  over_budget: boolean;
}

export interface BudgetList {
  /** First day of the month the amounts are for, `YYYY-MM-01`. */
  period: string;
  /** null = unlimited. */
  max_budgets: number | null;
  budgets: Budget[];
}

export interface BudgetsProblem {
  error: string;
  code: string;
  status: number;
  limit?: number;
  errors?: Array<{ field: string; message: string }>;
}

export type BudgetsResult<T> = T | BudgetsProblem;

/** What `getBudgetsToken` returns (src/server/budgets.functions.ts). */
export interface BudgetsAccess {
  token: string;
  /** Unix seconds. */
  expiresAt: number;
  apiUrl: string | null;
}

/** The API could not be reached (network, CORS, CSP) or answered with
 * something that is not a problem document. */
export class BudgetsUnavailableError extends Error {
  override name = "BudgetsUnavailableError";
}

/** BUDGETS_API_PUBLIC_URL is not set on the server. */
export class BudgetsNotConfiguredError extends Error {
  override name = "BudgetsNotConfiguredError";
}

export interface BudgetsClientOptions {
  getAccess: () => Promise<BudgetsAccess>;
  fetch?: typeof fetch;
  /** Milliseconds since the epoch; injectable for tests. */
  now?: () => number;
}

export interface BudgetsClient {
  list(month: string): Promise<BudgetsResult<BudgetList>>;
  create(input: {
    category_id: string;
    limit_minor: number;
  }): Promise<BudgetsResult<Budget>>;
  update(
    id: string,
    input: { category_id?: string; limit_minor?: number },
  ): Promise<BudgetsResult<Budget>>;
  remove(id: string): Promise<BudgetsResult<{ deleted: true }>>;
}

export function isBudgetsProblem(value: unknown): value is BudgetsProblem {
  return (
    typeof value === "object" &&
    value !== null &&
    "error" in value &&
    typeof value.error === "string" &&
    "code" in value &&
    typeof value.code === "string"
  );
}

function toProblem(body: unknown, status: number): BudgetsProblem | null {
  if (!isBudgetsProblem(body)) return null;
  const problem: BudgetsProblem = {
    error: body.error,
    code: body.code,
    status,
  };
  const extra = body as { limit?: unknown; errors?: unknown };
  if (typeof extra.limit === "number") problem.limit = extra.limit;
  if (Array.isArray(extra.errors)) {
    problem.errors = extra.errors as BudgetsProblem["errors"];
  }
  return problem;
}

export function createBudgetsClient(opts: BudgetsClientOptions): BudgetsClient {
  const doFetch = opts.fetch ?? ((...args) => globalThis.fetch(...args));
  const now = opts.now ?? Date.now;
  let cached: BudgetsAccess | null = null;
  let pending: Promise<BudgetsAccess> | null = null;

  async function access(forceRefresh: boolean): Promise<BudgetsAccess> {
    const fresh =
      cached &&
      cached.expiresAt - TOKEN_REFRESH_MARGIN_S > Math.floor(now() / 1000);
    if (!forceRefresh && fresh && cached) return cached;
    // Concurrent queries share one token request.
    pending ??= opts.getAccess().finally(() => {
      pending = null;
    });
    cached = await pending;
    return cached;
  }

  async function send(
    method: string,
    path: string,
    body: unknown,
    forceRefresh: boolean,
  ): Promise<Response> {
    const { token, apiUrl } = await access(forceRefresh);
    if (!apiUrl) {
      throw new BudgetsNotConfiguredError("BUDGETS_API_PUBLIC_URL is not set.");
    }
    const headers: Record<string, string> = {
      Accept: "application/json, application/problem+json",
      Authorization: `Bearer ${token}`,
    };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    try {
      return await doFetch(`${apiUrl}${BUDGETS_API_PREFIX}${path}`, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
        credentials: "omit",
        cache: "no-store",
      });
    } catch (cause) {
      throw new BudgetsUnavailableError("Budgets API unreachable.", { cause });
    }
  }

  async function request<T>(
    method: string,
    path: string,
    body?: unknown,
  ): Promise<BudgetsResult<T>> {
    let res = await send(method, path, body, false);
    if (res.status === 401) {
      // The token may have been revoked or expired early: one new token, one
      // retry. A second 401 is returned to the caller as a problem.
      res = await send(method, path, body, true);
    }
    if (res.status === 204) return { deleted: true } as T;

    let parsed: unknown;
    try {
      parsed = await res.json();
    } catch (cause) {
      throw new BudgetsUnavailableError(
        `Budgets API answered ${res.status} without a JSON body.`,
        { cause },
      );
    }
    if (res.ok) return parsed as T;
    const problem = toProblem(parsed, res.status);
    if (!problem) {
      throw new BudgetsUnavailableError(
        `Budgets API answered ${res.status} without a problem document.`,
      );
    }
    return problem;
  }

  return {
    list: (month) =>
      request<BudgetList>(
        "GET",
        `/budgets?month=${encodeURIComponent(month)}`,
      ),
    create: (input) => request<Budget>("POST", "/budgets", input),
    update: (id, input) =>
      request<Budget>("PATCH", `/budgets/${encodeURIComponent(id)}`, input),
    remove: (id) =>
      request<{ deleted: true }>(
        "DELETE",
        `/budgets/${encodeURIComponent(id)}`,
      ),
  };
}
