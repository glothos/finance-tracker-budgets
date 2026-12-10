import { describe, expect, it, vi } from "vitest";
import {
  BUDGETS_API_PREFIX,
  BudgetsNotConfiguredError,
  BudgetsUnavailableError,
  createBudgetsClient,
  type BudgetsAccess,
} from "#/lib/budgets-client";
import {
  BUDGETS_ERROR_CODES,
  budgetsFailureMessage,
  budgetsProblemMessage,
} from "#/lib/budgets-errors";
import { m } from "#/paraglide/messages";

// docs/contracts/browser-to-python-api.md, "Client rules".

const API = "https://budgets.example.com";
const NOW_S = 1_800_000_000;

function problem(status: number, code: string, extra: object = {}) {
  return new Response(
    JSON.stringify({
      type: `urn:finance-tracker:problem:${code}`,
      title: code,
      status,
      detail: `detail for ${code}`,
      instance: "/budgets-api/v1/budgets",
      error: `detail for ${code}`,
      code,
      ...extra,
    }),
    { status, headers: { "Content-Type": "application/problem+json" } },
  );
}

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function setup(
  responses: Array<Response | Error>,
  access: Partial<BudgetsAccess> = {},
) {
  let tokenNo = 0;
  const getAccess = vi.fn(async () => ({
    token: `token-${++tokenNo}`,
    expiresAt: NOW_S + 300,
    apiUrl: API,
    ...access,
  }));
  const fetch = vi.fn(async (_url: string, _init?: RequestInit) => {
    const next = responses.shift();
    if (!next) throw new Error("unexpected fetch");
    if (next instanceof Error) throw next;
    return next;
  });
  let nowMs = NOW_S * 1000;
  const client = createBudgetsClient({
    getAccess,
    fetch: fetch as unknown as typeof globalThis.fetch,
    now: () => nowMs,
  });
  return {
    client,
    getAccess,
    fetch,
    advance: (s: number) => {
      nowMs += s * 1000;
    },
  };
}

function headersOf(init: RequestInit | undefined): Record<string, string> {
  return (init?.headers ?? {}) as Record<string, string>;
}

const LIST = {
  period: "2026-12-01",
  max_budgets: 3,
  budgets: [
    {
      id: "b1",
      category_id: "c1",
      limit_minor: 50000,
      spent_minor: 1234,
      remaining_minor: 48766,
      over_budget: false,
    },
  ],
};

describe("budgets client", () => {
  it("calls the public origin with the prefix, bearer token and no cookies", async () => {
    const { client, fetch } = setup([json(LIST)]);
    const result = await client.list("2026-12");
    expect(result).toEqual(LIST);

    const [url, init] = fetch.mock.calls[0]!;
    expect(url).toBe(`${API}${BUDGETS_API_PREFIX}/budgets?month=2026-12`);
    expect(init?.method).toBe("GET");
    expect(init?.credentials).toBe("omit");
    expect(init?.cache).toBe("no-store");
    const headers = headersOf(init);
    expect(headers.Authorization).toBe("Bearer token-1");
    expect(headers["Content-Type"]).toBeUndefined();
    expect(init?.body).toBeUndefined();
  });

  it("sends JSON bodies for create and update, and maps 204 on delete", async () => {
    const budget = LIST.budgets[0];
    const { client, fetch } = setup([
      json(budget, 201),
      json(budget),
      new Response(null, { status: 204 }),
    ]);
    expect(await client.create({ category_id: "c1", limit_minor: 50000 })).toEqual(
      budget,
    );
    expect(await client.update("b1", { limit_minor: 100 })).toEqual(budget);
    expect(await client.remove("b1")).toEqual({ deleted: true });

    const [createUrl, createInit] = fetch.mock.calls[0]!;
    expect(createUrl).toBe(`${API}/budgets-api/v1/budgets`);
    expect(createInit?.method).toBe("POST");
    expect(JSON.parse(createInit?.body as string)).toEqual({
      category_id: "c1",
      limit_minor: 50000,
    });
    expect(headersOf(createInit)["Content-Type"]).toBe(
      "application/json",
    );
    expect(fetch.mock.calls[1]![0]).toBe(`${API}/budgets-api/v1/budgets/b1`);
    expect(fetch.mock.calls[1]![1]?.method).toBe("PATCH");
    expect(fetch.mock.calls[2]![1]?.method).toBe("DELETE");
  });

  it("escapes ids in the path", async () => {
    const { client, fetch } = setup([new Response(null, { status: 204 })]);
    await client.remove("../export");
    expect(fetch.mock.calls[0]![0]).toBe(`${API}/budgets-api/v1/budgets/..%2Fexport`);
  });

  it("returns a problem document as { error, code, limit, status }", async () => {
    const { client } = setup([problem(403, "budget_limit_reached", { limit: 3 })]);
    expect(await client.create({ category_id: "c1", limit_minor: 1 })).toEqual({
      error: "detail for budget_limit_reached",
      code: "budget_limit_reached",
      limit: 3,
      status: 403,
    });
  });

  it("keeps validation errors[]", async () => {
    const errors = [{ field: "limit_minor", message: "must be an integer" }];
    const { client } = setup([problem(422, "validation_error", { errors })]);
    const result = await client.create({ category_id: "c1", limit_minor: 1 });
    expect(result).toMatchObject({ code: "validation_error", errors });
  });

  it("reuses the token until it is near expiry, then fetches a new one", async () => {
    const { client, getAccess, fetch, advance } = setup([
      json(LIST),
      json(LIST),
      json(LIST),
    ]);
    await client.list("2026-12");
    await client.list("2026-12");
    expect(getAccess).toHaveBeenCalledTimes(1);

    advance(300 - 29); // inside the 30 s refresh margin
    await client.list("2026-12");
    expect(getAccess).toHaveBeenCalledTimes(2);
    expect(
      headersOf(fetch.mock.calls[2]![1]).Authorization,
    ).toBe("Bearer token-2");
  });

  it("shares one token request between concurrent calls", async () => {
    const { client, getAccess } = setup([json(LIST), json(LIST)]);
    await Promise.all([client.list("2026-12"), client.list("2026-11")]);
    expect(getAccess).toHaveBeenCalledTimes(1);
  });

  it("on 401 fetches a new token once and retries once", async () => {
    const { client, getAccess, fetch } = setup([
      problem(401, "unauthorized"),
      json(LIST),
    ]);
    expect(await client.list("2026-12")).toEqual(LIST);
    expect(getAccess).toHaveBeenCalledTimes(2);
    expect(fetch).toHaveBeenCalledTimes(2);
    expect(
      headersOf(fetch.mock.calls[1]![1]).Authorization,
    ).toBe("Bearer token-2");
  });

  it("returns the second 401 instead of looping", async () => {
    const { client, fetch } = setup([
      problem(401, "unauthorized"),
      problem(401, "unauthorized"),
    ]);
    expect(await client.list("2026-12")).toMatchObject({
      code: "unauthorized",
      status: 401,
    });
    expect(fetch).toHaveBeenCalledTimes(2);
  });

  it("throws BudgetsUnavailableError on network failure (CORS, CSP, down)", async () => {
    const { client } = setup([new TypeError("Failed to fetch")]);
    await expect(client.list("2026-12")).rejects.toBeInstanceOf(
      BudgetsUnavailableError,
    );
  });

  it("throws when an error body is not a problem document", async () => {
    const { client: c1 } = setup([
      new Response("<html>502 Bad Gateway</html>", { status: 502 }),
    ]);
    await expect(c1.list("2026-12")).rejects.toBeInstanceOf(BudgetsUnavailableError);

    // FastAPI's default shape has no `error`/`code` (spec R33).
    const { client: c2 } = setup([json({ detail: "Not Found" }, 404)]);
    await expect(c2.list("2026-12")).rejects.toBeInstanceOf(BudgetsUnavailableError);
  });

  it("throws BudgetsNotConfiguredError without calling fetch when apiUrl is null", async () => {
    const { client, fetch } = setup([], { apiUrl: null });
    await expect(client.list("2026-12")).rejects.toBeInstanceOf(
      BudgetsNotConfiguredError,
    );
    expect(fetch).not.toHaveBeenCalled();
  });
});

describe("budgets error messages", () => {
  it("every API error code has its own Paraglide message, not the English fallback", () => {
    for (const code of BUDGETS_ERROR_CODES) {
      const text = budgetsProblemMessage({
        code,
        error: "ENGLISH FALLBACK",
        limit: 3,
      });
      expect(text, code).not.toBe("ENGLISH FALLBACK");
      expect(text.length, code).toBeGreaterThan(0);
    }
  });

  it("the limit message carries the API's number and names no plan (spec Q28)", () => {
    const text = budgetsProblemMessage({
      code: "budget_limit_reached",
      error: "x",
      limit: 7,
    });
    expect(text).toBe(m.budgets_error_limit_reached({ limit: 7 }));
    expect(text).toContain("7");
    expect(text).not.toMatch(/pro|upgrade|plan/i);
  });

  it("an unknown code falls back to the API's English text", () => {
    expect(
      budgetsProblemMessage({ code: "brand_new_code", error: "Something new." }),
    ).toBe("Something new.");
  });

  it("thrown errors map to unavailable / not configured", () => {
    expect(budgetsFailureMessage(new BudgetsNotConfiguredError("x"))).toBe(
      m.budgets_error_not_configured(),
    );
    expect(budgetsFailureMessage(new BudgetsUnavailableError("x"))).toBe(
      m.budgets_error_unavailable(),
    );
  });
});
