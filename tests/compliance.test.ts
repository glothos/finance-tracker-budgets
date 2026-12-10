// @vitest-environment node
// Required: TanStack Start's import protection mocks server modules in jsdom (client) environment.

import { describe, it, expect, afterAll, afterEach, beforeAll } from "vitest";
import { eq } from "drizzle-orm";
import { strFromU8, unzipSync } from "fflate";
import { db, schema } from "../src/db/index.ts";
import {
  BudgetsExportUnavailableError,
  type BudgetsExport,
} from "../src/server/budgets-export.server.ts";
import {
  buildExportZip,
  exportDataResponse,
  hardDeleteUser,
  purgeExpiredAiRawResponses,
  sweepExpiredDeletions,
  toCsv,
} from "../src/server/compliance.server.ts";
import { env } from "../src/server/env.ts";
import { storage } from "../src/server/storage.ts";
import {
  startMockBudgetsApi,
  unreachableBudgetsApiUrl,
  type MockBudgetsApi,
} from "./helpers/mock-budgets-api.ts";

const DAY_MS = 24 * 60 * 60 * 1000;

/** Seed a user with one row in every user-owned table plus a stored image. */
async function seedFullUser(userId: string) {
  await db.insert(schema.users).values({
    id: userId,
    username: userId,
    email: `${userId}@example.com`,
    password_hash: "x",
  });
  await db.insert(schema.accounts).values({
    id: `${userId}-acc`,
    user_id: userId,
    name: "Checking",
    currency: "PLN",
  });
  await db.insert(schema.categories).values({
    id: `${userId}-cat`,
    user_id: userId,
    name: "Groceries",
  });
  await db.insert(schema.import_batches).values({
    id: `${userId}-batch`,
    user_id: userId,
    account_id: `${userId}-acc`,
    filename: "statement.csv",
    row_count: 1,
  });
  await db.insert(schema.transactions).values({
    id: `${userId}-txn`,
    user_id: userId,
    account_id: `${userId}-acc`,
    date: "2026-07-01",
    amount_minor: -1234,
    description: "Grocery store",
    category_id: `${userId}-cat`,
    import_batch_id: `${userId}-batch`,
  });
  await db.insert(schema.categorization_rules).values({
    id: `${userId}-rule`,
    user_id: userId,
    pattern: "grocery",
    category_id: `${userId}-cat`,
  });
  const imageKey = `receipts/${userId}/test.jpg`;
  await storage.put(imageKey, new Uint8Array([0xff, 0xd8, 0xff, 0x42]));
  await db.insert(schema.receipts).values({
    id: `${userId}-rcpt`,
    user_id: userId,
    transaction_id: `${userId}-txn`,
    image_path: imageKey,
    ai_raw_response: '{"items":[]}',
  });
  await db.insert(schema.receipt_items).values({
    id: `${userId}-item`,
    receipt_id: `${userId}-rcpt`,
    name: "Milk",
    total_price_minor: 599,
    category_id: `${userId}-cat`,
  });
  await db.insert(schema.ai_usage).values({
    id: `${userId}-usage`,
    user_id: userId,
    kind: "receipt_scan",
    provider: "fake",
    model: "fake",
  });
  await db.insert(schema.subscriptions).values({
    user_id: userId,
    plan: "free",
    status: "active",
  });
  return { imageKey };
}

async function wipeUser(userId: string) {
  // hardDeleteUser is itself under test — clean up with it, it's idempotent.
  await hardDeleteUser(userId);
}

describe("compliance: CSV writer", () => {
  it("quotes every field and escapes embedded quotes", () => {
    const csv = toCsv(
      ["id", "name"],
      [
        ["1", 'say "hi"'],
        ["2", null],
      ],
    );
    expect(csv).toBe('"id","name"\n"1","say ""hi"""\n"2",""');
  });
});

/** What the Budgets API's E5 returns for `userId` (spec *Compliance*). */
function budgetsExportFor(userId: string): BudgetsExport {
  return {
    budgets: [
      {
        id: `${userId}-budget`,
        category_id: `${userId}-cat`,
        limit_minor: 50_000,
        created_at: "2026-12-01T10:00:00+00:00",
        updated_at: "2026-12-02T10:00:00+00:00",
      },
    ],
    budget_alerts: [
      {
        budget_id: `${userId}-budget`,
        period: "2026-12-01",
        spent_minor: 60_000,
        limit_minor: 50_000,
        created_at: "2026-12-20T08:00:00+00:00",
        sent_at: "2026-12-20T08:01:00+00:00",
      },
    ],
  };
}

// The Budgets API for these tests: tests/helpers/mock-budgets-api.ts, a real
// HTTP server that verifies tokens signed with the app's own key.
let budgetsApi: MockBudgetsApi;
let downUrl: string;
const viaMock = () => ({ budgets: { baseUrl: budgetsApi.url, testMode: false } });
const viaDownApi = () => ({ budgets: { baseUrl: downUrl, testMode: false } });

beforeAll(async () => {
  budgetsApi = await startMockBudgetsApi(env.budgetsTokenSecret);
  downUrl = await unreachableBudgetsApiUrl();
});
afterEach(() => budgetsApi.reset());
afterAll(() => budgetsApi.close());

describe("compliance: data export", () => {
  const userId = "export-test-user";
  afterEach(() => wipeUser(userId));

  it("builds a zip with export.json, CSVs, and receipt images", async () => {
    await seedFullUser(userId);
    const zip = await buildExportZip(userId, viaMock());
    const files = unzipSync(zip);

    const json = JSON.parse(strFromU8(files["export.json"]));
    expect(json.user.id).toBe(userId);
    expect(json.transactions).toHaveLength(1);
    expect(json.transactions[0].amount_minor).toBe(-1234);
    expect(json.receipts).toHaveLength(1);
    expect(json.receipts[0].items).toHaveLength(1);
    expect(json.receipts[0].image_file).toBe(`receipts/${userId}-rcpt.jpg`);
    expect(json.categorizationRules).toHaveLength(1);
    expect(json.subscription.plan).toBe("free");

    const txnCsv = strFromU8(files["transactions.csv"]);
    expect(txnCsv).toContain('"Grocery store"');
    expect(txnCsv).toContain('"-12.34"');
    expect(txnCsv).toContain('"Checking"');
    expect(strFromU8(files["receipt_items.csv"])).toContain('"Milk"');
    expect(strFromU8(files["accounts.csv"])).toContain('"Checking"');
    expect(strFromU8(files["categories.csv"])).toContain('"Groceries"');
    expect(strFromU8(files["categorization_rules.csv"])).toContain('"grocery"');

    expect(Array.from(files[`receipts/${userId}-rcpt.jpg`])).toEqual([
      0xff, 0xd8, 0xff, 0x42,
    ]);
  });

  it("includes budgets and alert history from the Budgets API", async () => {
    await seedFullUser(userId);
    const expected = budgetsExportFor(userId);
    budgetsApi.setExport(userId, expected);
    const files = unzipSync(await buildExportZip(userId, viaMock()));

    const json = JSON.parse(strFromU8(files["export.json"]));
    expect(json.budgets).toEqual(expected.budgets);
    expect(json.budgetAlerts).toEqual(expected.budget_alerts);

    const budgetsCsv = strFromU8(files["budgets.csv"]).split("\n");
    expect(budgetsCsv[0]).toBe(
      '"id","category","category_id","limit","limit_minor","created_at","updated_at"',
    );
    expect(budgetsCsv[1]).toBe(
      `"${userId}-budget","Groceries","${userId}-cat","500.00","50000",` +
        '"2026-12-01T10:00:00+00:00","2026-12-02T10:00:00+00:00"',
    );
    const alertsCsv = strFromU8(files["budget_alerts.csv"]).split("\n");
    expect(alertsCsv[0]).toBe(
      '"budget_id","category","period","spent","spent_minor","limit","limit_minor","created_at","sent_at"',
    );
    expect(alertsCsv[1]).toBe(
      `"${userId}-budget","Groceries","2026-12-01","600.00","60000","500.00","50000",` +
        '"2026-12-20T08:00:00+00:00","2026-12-20T08:01:00+00:00"',
    );
  });

  it("asks the Budgets API as the exporting user", async () => {
    await seedFullUser(userId);
    await db
      .update(schema.users)
      .set({ session_version: 7 })
      .where(eq(schema.users.id, userId));

    await buildExportZip(userId, viaMock());

    expect(budgetsApi.requests).toHaveLength(1);
    // Non-null claims = signed with the app's BUDGETS_TOKEN_SECRET.
    expect(budgetsApi.requests[0].claims).toMatchObject({
      sub: userId,
      sv: 7,
    });
  });

  it("fails the whole export when the Budgets API is down", async () => {
    await seedFullUser(userId);

    await expect(buildExportZip(userId, viaDownApi())).rejects.toBeInstanceOf(
      BudgetsExportUnavailableError,
    );
  });

  it("fails the whole export when the Budgets API errors", async () => {
    await seedFullUser(userId);
    budgetsApi.respondWith({ status: 500, body: { code: "internal_error" } });

    await expect(buildExportZip(userId, viaMock())).rejects.toBeInstanceOf(
      BudgetsExportUnavailableError,
    );
  });

  it("uses the empty TEST_MODE stub by default when no Budgets API is configured", async () => {
    await seedFullUser(userId);
    const files = unzipSync(await buildExportZip(userId));

    const json = JSON.parse(strFromU8(files["export.json"]));
    expect(json.budgets).toEqual([]);
    expect(json.budgetAlerts).toEqual([]);
    expect(strFromU8(files["budgets.csv"]).split("\n")).toHaveLength(1);
    expect(strFromU8(files["budget_alerts.csv"]).split("\n")).toHaveLength(1);
    expect(budgetsApi.requests).toHaveLength(0);
  });
});

describe("compliance: export download response", () => {
  const userId = "export-response-user";
  afterEach(() => wipeUser(userId));

  it("returns the zip as an uncacheable attachment", async () => {
    await seedFullUser(userId);
    budgetsApi.setExport(userId, budgetsExportFor(userId));

    const res = await exportDataResponse(userId, viaMock());

    expect(res.status).toBe(200);
    expect(res.headers.get("content-type")).toBe("application/zip");
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(res.headers.get("content-disposition")).toMatch(
      /^attachment; filename="finance-tracker-export-\d{4}-\d{2}-\d{2}\.zip"$/,
    );
    const files = unzipSync(new Uint8Array(await res.arrayBuffer()));
    expect(JSON.parse(strFromU8(files["export.json"])).budgets).toHaveLength(1);
  });

  it("answers 503 with no zip when the Budgets API is down", async () => {
    await seedFullUser(userId);

    const res = await exportDataResponse(userId, viaDownApi());

    expect(res.status).toBe(503);
    expect(res.headers.get("content-type")).not.toBe("application/zip");
    expect(res.headers.get("content-disposition")).toBeNull();
    expect(res.headers.get("cache-control")).toBe("no-store");
    const body = await res.text();
    expect(body).not.toContain(downUrl);
    expect(body).not.toContain("ECONNREFUSED");
  });

  it("answers 503 when the Budgets API sends a bad body", async () => {
    await seedFullUser(userId);
    budgetsApi.respondWith({ raw: "<html>bad gateway</html>" });

    const res = await exportDataResponse(userId, viaMock());

    expect(res.status).toBe(503);
    expect(await res.text()).not.toContain("bad gateway");
  });

  it("does not turn other errors into 503", async () => {
    // No user row: collectUserExport fails before the Budgets API is called.
    await expect(exportDataResponse(userId, viaMock())).rejects.toThrow(
      /user not found/,
    );
    expect(budgetsApi.requests).toHaveLength(0);
  });
});

describe("compliance: account hard delete", () => {
  const userId = "delete-test-user";
  afterEach(() => wipeUser(userId));

  it("removes every row and the stored receipt images", async () => {
    const { imageKey } = await seedFullUser(userId);
    await hardDeleteUser(userId);

    const remaining = await Promise.all([
      db.select().from(schema.users).where(eq(schema.users.id, userId)),
      db.select().from(schema.accounts).where(eq(schema.accounts.user_id, userId)),
      db.select().from(schema.categories).where(eq(schema.categories.user_id, userId)),
      db.select().from(schema.transactions).where(eq(schema.transactions.user_id, userId)),
      db.select().from(schema.import_batches).where(eq(schema.import_batches.user_id, userId)),
      db.select().from(schema.categorization_rules).where(eq(schema.categorization_rules.user_id, userId)),
      db.select().from(schema.receipts).where(eq(schema.receipts.user_id, userId)),
      db.select().from(schema.receipt_items).where(eq(schema.receipt_items.receipt_id, `${userId}-rcpt`)),
      db.select().from(schema.ai_usage).where(eq(schema.ai_usage.user_id, userId)),
      db.select().from(schema.subscriptions).where(eq(schema.subscriptions.user_id, userId)),
    ]);
    for (const rows of remaining) {
      expect.soft(rows).toHaveLength(0);
    }
    expect(await storage.get(imageKey)).toBeNull();
  });
});

describe("compliance: retention and grace-period sweep", () => {
  const userId = "sweep-test-user";
  afterEach(() => wipeUser(userId));

  it("purges ai_raw_response older than 90 days but keeps fresh ones", async () => {
    await seedFullUser(userId);
    await db.insert(schema.receipts).values({
      id: `${userId}-old`,
      user_id: userId,
      ai_raw_response: '{"old":true}',
      created_at: new Date(Date.now() - 91 * DAY_MS),
    });

    const purged = await purgeExpiredAiRawResponses();
    expect(purged).toBe(1);

    const receipts = await db
      .select()
      .from(schema.receipts)
      .where(eq(schema.receipts.user_id, userId));
    const old = receipts.find((r) => r.id === `${userId}-old`);
    const fresh = receipts.find((r) => r.id === `${userId}-rcpt`);
    expect(old?.ai_raw_response).toBeNull();
    expect(fresh?.ai_raw_response).toBe('{"items":[]}');
  });

  it("hard-deletes only accounts whose grace period has elapsed", async () => {
    await seedFullUser(userId);

    // Pending but inside the grace window: untouched.
    await db
      .update(schema.users)
      .set({ deletion_requested_at: new Date(Date.now() - 1 * DAY_MS) })
      .where(eq(schema.users.id, userId));
    expect(await sweepExpiredDeletions()).toBe(0);
    expect(
      await db.select().from(schema.users).where(eq(schema.users.id, userId)),
    ).toHaveLength(1);

    // Past the 14-day grace window: gone.
    await db
      .update(schema.users)
      .set({ deletion_requested_at: new Date(Date.now() - 15 * DAY_MS) })
      .where(eq(schema.users.id, userId));
    expect(await sweepExpiredDeletions()).toBe(1);
    expect(
      await db.select().from(schema.users).where(eq(schema.users.id, userId)),
    ).toHaveLength(0);
  });
});

describe("compliance: export budget section with two users", () => {
  const userA = "export-two-users-a";
  const userB = "export-two-users-b";
  afterEach(async () => {
    await wipeUser(userA);
    await wipeUser(userB);
  });

  it("has A's two budgets, limits and sent alert, and nothing of B's", async () => {
    await seedFullUser(userA);
    await seedFullUser(userB);
    const a: BudgetsExport = {
      budgets: [
        ...budgetsExportFor(userA).budgets,
        {
          id: `${userA}-budget-2`,
          category_id: null,
          limit_minor: 12_000,
          created_at: "2026-12-05T10:00:00+00:00",
          updated_at: "2026-12-05T10:00:00+00:00",
        },
      ],
      budget_alerts: budgetsExportFor(userA).budget_alerts,
    };
    budgetsApi.setExport(userA, a);
    budgetsApi.setExport(userB, budgetsExportFor(userB));

    const files = unzipSync(await buildExportZip(userA, viaMock()));

    expect(budgetsApi.requests.map((r) => r.claims?.sub)).toEqual([userA]);
    const json = JSON.parse(strFromU8(files["export.json"]));
    expect(json.budgets).toEqual(a.budgets);
    expect(json.budgetAlerts).toEqual(a.budget_alerts);
    expect(json.budgetAlerts[0].sent_at).toBe("2026-12-20T08:01:00+00:00");
    expect(strFromU8(files["budgets.csv"]).split("\n")).toEqual([
      '"id","category","category_id","limit","limit_minor","created_at","updated_at"',
      `"${userA}-budget","Groceries","${userA}-cat","500.00","50000",` +
        '"2026-12-01T10:00:00+00:00","2026-12-02T10:00:00+00:00"',
      `"${userA}-budget-2","","","120.00","12000",` +
        '"2026-12-05T10:00:00+00:00","2026-12-05T10:00:00+00:00"',
    ]);
    expect(strFromU8(files["budget_alerts.csv"]).split("\n")).toHaveLength(2);
    for (const name of ["export.json", "budgets.csv", "budget_alerts.csv"]) {
      expect(strFromU8(files[name])).not.toContain(userB);
    }
  });
});

describe("compliance: Budgets API down or 401 fails the whole export", () => {
  const userId = "export-all-or-nothing-user";
  afterEach(() => wipeUser(userId));

  const WRONG_SECRET = "not-the-app-secret-but-at-least-32-characters";
  const failures: [string, () => { budgets: Record<string, unknown> }][] = [
    ["the API is down", viaDownApi],
    // BUDGETS_TOKEN_SECRET differs between Node and Python: the real API
    // rejects the token with 401.
    [
      "the API rejects the token (401, key mismatch)",
      () => ({
        budgets: { baseUrl: budgetsApi.url, testMode: false, secret: WRONG_SECRET },
      }),
    ],
    [
      "the API answers 401",
      () => {
        budgetsApi.respondWith({ status: 401, body: { code: "unauthorized" } });
        return viaMock();
      },
    ],
  ];

  it.each(failures)("when %s: no zip, no partial data, 503", async (_, opts) => {
    await seedFullUser(userId);
    // The API holds budgets for this user that must not be silently dropped.
    budgetsApi.setExport(userId, budgetsExportFor(userId));

    await expect(buildExportZip(userId, opts())).rejects.toBeInstanceOf(
      BudgetsExportUnavailableError,
    );

    const res = await exportDataResponse(userId, opts());
    expect(res.status).toBe(503);
    expect(res.headers.get("content-type")).not.toBe("application/zip");
    expect(res.headers.get("content-disposition")).toBeNull();
    expect(res.headers.get("cache-control")).toBe("no-store");
    const body = new Uint8Array(await res.arrayBuffer());
    // Not a zip (local file header "PK\x03\x04") ...
    expect(Array.from(body.subarray(0, 2))).not.toEqual([0x50, 0x4b]);
    // ... and none of the user's other data, which was readable from the DB.
    const text = new TextDecoder().decode(body);
    for (const data of [userId, `${userId}@example.com`, "Grocery store", "Checking"]) {
      expect(text).not.toContain(data);
    }
  });

  it("the 401 case really is a rejected token, not a mock shortcut", async () => {
    await seedFullUser(userId);

    await expect(
      buildExportZip(userId, {
        budgets: { baseUrl: budgetsApi.url, testMode: false, secret: WRONG_SECRET },
      }),
    ).rejects.toBeInstanceOf(BudgetsExportUnavailableError);
    // The mock verified the signature with the app's key and refused it.
    expect(budgetsApi.requests).toHaveLength(1);
    expect(budgetsApi.requests[0].claims).toBeNull();
  });
});
