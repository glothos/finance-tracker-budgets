// @vitest-environment node
// Required: TanStack Start's import protection mocks server modules in jsdom (client) environment.

// Node side of the GDPR export call to the Budgets API (spec E5, *Compliance*;
// docs/contracts/python-to-ts-owned-tables.md "Data export";
// docs/contracts/ts-to-python-token.md). The Python endpoint is tested in
// backend/tests/test_budgets_export.py.
//
// The Budgets API is the mock in tests/helpers/mock-budgets-api.ts: a real
// HTTP server, so `fetchBudgetsExport` runs its real fetch. The unit-test
// database is PGlite and no Python API runs here (spec Q24).
//
// Rule under test: the export never silently lacks budgets. Any failure to
// get them is a BudgetsExportUnavailableError; only TEST_MODE without a
// configured URL uses the in-process empty stub.

import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";
import { eq } from "drizzle-orm";
import { db, schema } from "../src/db/index.ts";
import {
  BUDGETS_EXPORT_PATH,
  BudgetsExportUnavailableError,
  fetchBudgetsExport,
  type BudgetsExport,
} from "../src/server/budgets-export.server.ts";
import {
  BUDGETS_TOKEN_AUDIENCE,
  BUDGETS_TOKEN_ISSUER,
} from "../src/server/budgets-token.server.ts";
import {
  EXPORT_PATH,
  startMockBudgetsApi,
  unreachableBudgetsApiUrl,
  type MockBudgetsApi,
  type MockOverride,
} from "./helpers/mock-budgets-api.ts";

const SECRET = "export-test-secret-that-is-at-least-32-chars";
const NOW = new Date("2027-01-15T12:00:00.000Z");
const USER_ID = "budgets-export-user";
const SESSION_USER = { id: USER_ID, session_version: 4 };

const SAMPLE: BudgetsExport = {
  budgets: [
    {
      id: "b-1",
      category_id: "c-1",
      limit_minor: 50_000,
      created_at: "2026-12-01T10:00:00+00:00",
      updated_at: "2026-12-02T10:00:00+00:00",
    },
    {
      id: "b-2",
      category_id: null,
      limit_minor: 1_000,
      created_at: "2026-12-03T10:00:00+00:00",
      updated_at: "2026-12-03T10:00:00+00:00",
    },
  ],
  budget_alerts: [
    {
      budget_id: "b-1",
      period: "2026-12-01",
      spent_minor: 3_000_000_000,
      limit_minor: 50_000,
      created_at: "2026-12-20T08:00:00+00:00",
      sent_at: null,
    },
  ],
};

let api: MockBudgetsApi;

function call(overrides: Record<string, unknown> = {}) {
  return fetchBudgetsExport(SESSION_USER, {
    baseUrl: api.url,
    testMode: false,
    now: NOW,
    secret: SECRET,
    ...overrides,
  });
}

beforeAll(async () => {
  api = await startMockBudgetsApi(SECRET);
  await db.insert(schema.users).values({
    id: USER_ID,
    username: USER_ID,
    email: `${USER_ID}@example.com`,
    password_hash: "x",
    session_version: SESSION_USER.session_version,
  });
});

afterEach(() => api.reset());

afterAll(async () => {
  await api.close();
  await db.delete(schema.users).where(eq(schema.users.id, USER_ID));
});

describe("budgets export: the call", () => {
  it("GETs the export path with a valid budgets token for the exporting user", async () => {
    await call();

    expect(BUDGETS_EXPORT_PATH).toBe(EXPORT_PATH);
    expect(api.requests).toHaveLength(1);
    const [request] = api.requests;
    expect(request.method).toBe("GET");
    expect(request.path).toBe(EXPORT_PATH);
    // Non-null claims = the mock verified the signature, iss and aud.
    expect(request.claims).toMatchObject({
      iss: BUDGETS_TOKEN_ISSUER,
      aud: BUDGETS_TOKEN_AUDIENCE,
      sub: USER_ID,
      sv: SESSION_USER.session_version,
      iat: Math.floor(NOW.getTime() / 1000),
    });
  });

  it("returns the user's budgets and alerts exactly as the API sent them", async () => {
    api.setExport(USER_ID, SAMPLE);
    api.setExport("someone-else", { budgets: [], budget_alerts: [] });

    expect(await call()).toEqual(SAMPLE);
  });

  it("accepts an empty export", async () => {
    expect(await call()).toEqual({ budgets: [], budget_alerts: [] });
  });

  it("joins the base URL and path without a double slash", async () => {
    api.setExport(USER_ID, SAMPLE);

    expect(await call({ baseUrl: `${api.url}/` })).toEqual(SAMPLE);
    expect(api.requests[0].path).toBe(EXPORT_PATH);
  });
});

describe("budgets export: fails loudly", () => {
  const brokenApi: [string, MockOverride][] = [
    ["500", { status: 500, body: { code: "internal_error" } }],
    ["503", { status: 503, body: { code: "service_unavailable" } }],
    ["404 (wrong base URL / proxy)", { status: 404, body: { code: "not_found" } }],
    ["non-JSON body", { raw: "<html>bad gateway</html>" }],
    ["body is null", { status: 200, body: null }],
    ["body is an array", { status: 200, body: [] }],
    ["budgets missing", { status: 200, body: { budget_alerts: [] } }],
    ["budget_alerts missing", { status: 200, body: { budgets: [] } }],
    ["budgets not an array", { status: 200, body: { budgets: {}, budget_alerts: [] } }],
    [
      "malformed budget row",
      { status: 200, body: { budgets: [{ id: 1 }], budget_alerts: [] } },
    ],
    [
      "malformed alert row",
      { status: 200, body: { budgets: [], budget_alerts: [{ budget_id: "b" }] } },
    ],
  ];

  it.each(brokenApi)("throws BudgetsExportUnavailableError on %s", async (_, override) => {
    api.respondWith(override);

    await expect(call()).rejects.toBeInstanceOf(BudgetsExportUnavailableError);
    expect(api.requests).toHaveLength(1);
  });

  it("throws when the API rejects the token (401)", async () => {
    await expect(
      call({ secret: "a-different-secret-that-is-32-chars-long" }),
    ).rejects.toBeInstanceOf(BudgetsExportUnavailableError);
    expect(api.requests[0].claims).toBeNull();
  });

  it("throws when nothing listens at the URL", async () => {
    const url = await unreachableBudgetsApiUrl();

    await expect(call({ baseUrl: url })).rejects.toBeInstanceOf(
      BudgetsExportUnavailableError,
    );
  });

  it("times out instead of hanging the export", async () => {
    api.respondWith({ hang: true });
    const started = Date.now();

    await expect(call({ timeoutMs: 100 })).rejects.toBeInstanceOf(
      BudgetsExportUnavailableError,
    );
    expect(Date.now() - started).toBeLessThan(5_000);
  });

  it("never puts the token in the error", async () => {
    api.respondWith({ status: 500, body: {} });

    const error = await call().catch((e: unknown) => e);

    expect(error).toBeInstanceOf(BudgetsExportUnavailableError);
    const token = api.requests[0].authorization?.replace(/^Bearer /, "");
    expect(token).toBeTruthy();
    expect(String((error as Error).message)).not.toContain(token);
    expect(JSON.stringify(error)).not.toContain(token);
  });

  it("throws without a request when no URL is configured outside TEST_MODE", async () => {
    await expect(
      call({ baseUrl: null, testMode: false }),
    ).rejects.toBeInstanceOf(BudgetsExportUnavailableError);
    expect(api.requests).toHaveLength(0);
  });
});

describe("budgets export: TEST_MODE stub", () => {
  it("returns empty lists without a request when TEST_MODE has no URL", async () => {
    api.setExport(USER_ID, SAMPLE);

    const result = await call({ baseUrl: null, testMode: true });

    expect(result).toEqual({ budgets: [], budget_alerts: [] });
    expect(api.requests).toHaveLength(0);
  });

  it("still calls a configured URL in TEST_MODE", async () => {
    api.setExport(USER_ID, SAMPLE);

    expect(await call({ testMode: true })).toEqual(SAMPLE);
    expect(api.requests).toHaveLength(1);
  });
});
