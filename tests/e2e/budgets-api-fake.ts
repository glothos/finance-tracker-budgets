import type { Page, Route } from "@playwright/test";

//
// In-browser fake of the Python Budgets API for the Budgets page E2E tests.
//
// The real API cannot run under Playwright yet (spec Q24), so each test
// intercepts the API's public origin with `page.route()`. The origin is the
// one Playwright's web server gets as BUDGETS_API_PUBLIC_URL
// (playwright.config.ts), so the page's CSP connect-src allows it exactly as
// it would allow the real API. Nothing listens there; every request is
// answered here.
//
// It behaves like the spec where the page can observe it: paths under
// /budgets-api/v1, bearer token required, problem+json errors with `error` and
// `code`, CORS headers for the app origin, one budget per category, the
// token's limit. Spending is set by the test (`spent` per budget) because
// computing it is the Python API's job, covered by its own tests.
//
// One instance per page, so parallel tests never share state.

export const BUDGETS_API_ORIGIN = "http://127.0.0.1:3999";
const PREFIX = "/budgets-api/v1";
const APP_ORIGIN = "http://127.0.0.1:3000";

export interface FakeBudget {
  id: string;
  category_id: string | null;
  limit_minor: number;
  spent_minor: number;
}

export interface RecordedCall {
  method: string;
  path: string;
  authorization: string | null;
  body: unknown;
}

export interface BudgetsApiFake {
  budgets: FakeBudget[];
  calls: RecordedCall[];
  /** null = unlimited. */
  maxBudgets: number | null;
  /** Answer the next N requests (not preflights) with this instead. */
  failNext(
    n: number,
    answer: { status: number; code: string; limit?: number } | "network",
  ): void;
  /** Category ids the API should treat as not existing. */
  missingCategories: Set<string>;
}

function problem(status: number, code: string, path: string, extra = {}) {
  const detail = `fake ${code}`;
  return {
    status,
    body: {
      type: `urn:finance-tracker:problem:${code}`,
      title: code,
      status,
      detail,
      instance: path,
      error: detail,
      code,
      ...extra,
    },
  };
}

function view(b: FakeBudget) {
  const remaining = b.limit_minor - b.spent_minor;
  return {
    id: b.id,
    category_id: b.category_id,
    limit_minor: b.limit_minor,
    spent_minor: b.spent_minor,
    remaining_minor: remaining,
    over_budget: b.spent_minor > b.limit_minor,
  };
}

const CORS = {
  "Access-Control-Allow-Origin": APP_ORIGIN,
  "Access-Control-Allow-Methods": "GET, POST, PATCH, DELETE",
  "Access-Control-Allow-Headers": "Authorization, Content-Type",
  "Access-Control-Expose-Headers": "Location",
  "Access-Control-Max-Age": "600",
  Vary: "Origin",
};

export async function installBudgetsApiFake(
  page: Page,
  init: { budgets?: FakeBudget[]; maxBudgets?: number | null } = {},
): Promise<BudgetsApiFake> {
  let nextId = 1;
  let failures: Array<
    { status: number; code: string; limit?: number } | "network"
  > = [];
  const fake: BudgetsApiFake = {
    budgets: init.budgets ?? [],
    calls: [],
    maxBudgets: init.maxBudgets === undefined ? 3 : init.maxBudgets,
    missingCategories: new Set(),
    failNext(n, answer) {
      failures = Array.from({ length: n }, () => answer);
    },
  };

  const handle = async (route: Route) => {
    const request = route.request();
    const method = request.method();
    if (method === "OPTIONS") {
      await route.fulfill({ status: 204, headers: CORS });
      return;
    }

    const url = new URL(request.url());
    const path = url.pathname;
    let body: unknown = null;
    try {
      body = request.postDataJSON();
    } catch {
      body = request.postData();
    }
    fake.calls.push({
      method,
      path,
      authorization: (await request.allHeaders()).authorization ?? null,
      body,
    });

    const reply = (status: number, json?: unknown, problemDoc = false) =>
      route.fulfill({
        status,
        headers: {
          ...CORS,
          "Content-Type": problemDoc
            ? "application/problem+json"
            : "application/json",
        },
        body: json === undefined ? "" : JSON.stringify(json),
      });
    const fail = (status: number, code: string, extra = {}) => {
      const p = problem(status, code, path, extra);
      return reply(p.status, p.body, true);
    };

    const forced = failures.shift();
    if (forced === "network") {
      await route.abort("connectionrefused");
      return;
    }
    if (forced) {
      await fail(
        forced.status,
        forced.code,
        forced.limit === undefined ? {} : { limit: forced.limit },
      );
      return;
    }

    if (!/^Bearer [\w-]+\.[\w-]+\.[\w-]+$/.test(
      fake.calls.at(-1)!.authorization ?? "",
    )) {
      await fail(401, "unauthorized");
      return;
    }

    const collection = `${PREFIX}/budgets`;
    const idMatch = path.match(new RegExp(`^${collection}/([^/]+)$`));

    if (path === collection && method === "GET") {
      const month = url.searchParams.get("month") ?? "";
      if (!/^\d{4}-\d{2}$/.test(month)) {
        await fail(422, "validation_error", {
          errors: [{ field: "month", message: "bad month" }],
        });
        return;
      }
      await reply(200, {
        period: `${month}-01`,
        max_budgets: fake.maxBudgets,
        budgets: fake.budgets.map(view),
      });
      return;
    }

    if (path === collection && method === "POST") {
      const input = body as { category_id?: unknown; limit_minor?: unknown };
      if (
        typeof input?.category_id !== "string" ||
        !Number.isInteger(input.limit_minor)
      ) {
        await fail(422, "validation_error", {
          errors: [{ field: "body", message: "bad body" }],
        });
        return;
      }
      if (fake.maxBudgets !== null && fake.budgets.length >= fake.maxBudgets) {
        await fail(403, "budget_limit_reached", { limit: fake.maxBudgets });
        return;
      }
      if (fake.missingCategories.has(input.category_id)) {
        await fail(404, "category_not_found");
        return;
      }
      if (fake.budgets.some((b) => b.category_id === input.category_id)) {
        await fail(409, "budget_exists");
        return;
      }
      const created: FakeBudget = {
        id: `00000000-0000-4000-8000-${String(nextId++).padStart(12, "0")}`,
        category_id: input.category_id,
        limit_minor: input.limit_minor as number,
        spent_minor: 0,
      };
      fake.budgets.push(created);
      await reply(201, view(created));
      return;
    }

    if (idMatch) {
      const budget = fake.budgets.find((b) => b.id === idMatch[1]);
      if (method === "PATCH") {
        if (!budget) {
          await fail(404, "budget_not_found");
          return;
        }
        const input = body as { category_id?: string; limit_minor?: number };
        if (input.category_id !== undefined) {
          if (fake.missingCategories.has(input.category_id)) {
            await fail(404, "category_not_found");
            return;
          }
          if (
            fake.budgets.some(
              (b) => b.id !== budget.id && b.category_id === input.category_id,
            )
          ) {
            await fail(409, "budget_exists");
            return;
          }
          budget.category_id = input.category_id;
        }
        if (input.limit_minor !== undefined) {
          budget.limit_minor = input.limit_minor;
        }
        await reply(200, view(budget));
        return;
      }
      if (method === "DELETE") {
        if (!budget) {
          await fail(404, "budget_not_found");
          return;
        }
        fake.budgets = fake.budgets.filter((b) => b !== budget);
        await route.fulfill({ status: 204, headers: CORS });
        return;
      }
    }

    await fail(404, "not_found");
  };

  await page.route(`${BUDGETS_API_ORIGIN}/**`, handle);
  return fake;
}
