// @vitest-environment node
// Required: TanStack Start's import protection mocks server modules in jsdom (client) environment.

// Issuing side of docs/contracts/ts-to-python-token.md. The Python verifier
// is tested in backend/tests/test_auth_token.py; the shared fixture
// docs/contracts/fixtures/budgets-token.json ties the two together.
//
// Tokens are decoded and checked here with node:crypto only, never with the
// code under test.

import { createHmac } from "node:crypto";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { eq } from "drizzle-orm";
import { db, schema } from "../src/db/index.ts";
import { getEntitlements } from "../src/server/billing.server.ts";
import {
  BUDGETS_TOKEN_AUDIENCE,
  BUDGETS_TOKEN_ISSUER,
  BUDGETS_TOKEN_LIFETIME_S,
  issueBudgetsToken,
  signBudgetsToken,
} from "../src/server/budgets-token.server.ts";
import { env } from "../src/server/env.ts";

const SECRET = "ts-test-secret-that-is-at-least-32-characters";
const NOW = new Date("2026-03-01T12:00:00.000Z");
const NOW_S = Math.floor(NOW.getTime() / 1000);

const FIXTURE = JSON.parse(
  readFileSync(
    resolve(__dirname, "../docs/contracts/fixtures/budgets-token.json"),
    "utf8",
  ),
) as {
  secret: string;
  now: number;
  header: Record<string, unknown>;
  claims: {
    iss: string;
    aud: string;
    sub: string;
    maxBudgets: number | null;
    sv: number;
    iat: number;
    exp: number;
  };
  token: string;
};

// --------------------------------------------------------------------------
// Independent decoding helpers (node:crypto only)

function b64urlDecode(segment: string): string {
  return Buffer.from(segment, "base64url").toString("utf8");
}

function decode(token: string) {
  const parts = token.split(".");
  expect(parts).toHaveLength(3);
  const [header, payload, signature] = parts;
  return {
    headerRaw: b64urlDecode(header),
    payloadRaw: b64urlDecode(payload),
    header: JSON.parse(b64urlDecode(header)) as Record<string, unknown>,
    claims: JSON.parse(b64urlDecode(payload)) as Record<string, unknown>,
    signature,
    signingInput: `${header}.${payload}`,
  };
}

function expectedSignature(signingInput: string, secret: string): string {
  return createHmac("sha256", secret).update(signingInput).digest("base64url");
}

// --------------------------------------------------------------------------

describe("budgets token issuing", () => {
  let seq = 0;
  let userId: string;

  const insertUser = async (sessionVersion = 0) => {
    seq += 1;
    userId = `budgets-token-user-${seq}`;
    await db.insert(schema.users).values({
      id: userId,
      username: `budgets-token-name-${seq}`,
      password_hash: "x",
      email: `budgets-token-mail-${seq}@example.com`,
      session_version: sessionVersion,
    });
    return readSessionUser(userId);
  };

  // The shape resolveSessionUser() returns: the users row it just validated.
  const readSessionUser = async (id: string) => {
    const rows = await db
      .select({
        id: schema.users.id,
        username: schema.users.username,
        email: schema.users.email,
        email_verified_at: schema.users.email_verified_at,
        session_version: schema.users.session_version,
      })
      .from(schema.users)
      .where(eq(schema.users.id, id))
      .limit(1);
    return rows[0];
  };

  const setSubscription = (plan: "free" | "pro", status: string) =>
    db.insert(schema.subscriptions).values({
      user_id: userId,
      stripe_customer_id: `cus_${userId}`,
      stripe_subscription_id: `sub_${userId}`,
      plan,
      status,
    });

  const issue = async (
    user: Awaited<ReturnType<typeof readSessionUser>> | null,
    opts: { now?: Date; secret?: string } = {},
  ) =>
    issueBudgetsToken(user, {
      db,
      now: opts.now ?? NOW,
      secret: opts.secret ?? SECRET,
    });

  beforeEach(() => {
    userId = "";
  });

  afterEach(async () => {
    await db.delete(schema.subscriptions);
    if (userId) await db.delete(schema.users).where(eq(schema.users.id, userId));
  });

  // ------------------------------------------------------------------------
  // Shape of the token

  it("issues a compact HS256 JWS signed with the shared secret", async () => {
    const user = await insertUser();
    const { token } = await issue(user);

    expect(token).toMatch(/^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/);
    const decoded = decode(token);
    expect(decoded.header).toEqual({ alg: "HS256", typ: "JWT" });
    expect(decoded.signature).toBe(expectedSignature(decoded.signingInput, SECRET));
    expect(decoded.signature).not.toBe(
      expectedSignature(decoded.signingInput, "another-secret-that-is-at-least-32-chars"),
    );
  });

  it("carries exactly the contract claims, in the contract order", async () => {
    const user = await insertUser();
    const { claims, payloadRaw } = decode((await issue(user)).token);

    expect(Object.keys(claims)).toEqual([
      "iss",
      "aud",
      "sub",
      "maxBudgets",
      "sv",
      "iat",
      "exp",
    ]);
    expect(claims).toEqual({
      iss: "finance-tracker-web",
      aud: "budgets-api",
      sub: user.id,
      maxBudgets: env.billing.freeMaxBudgets,
      sv: 0,
      iat: NOW_S,
      exp: NOW_S + 300,
    });
    // Compact JSON, no whitespace: byte-for-byte reproducible.
    expect(payloadRaw).toBe(JSON.stringify(claims));
  });

  it("exports the contract constants", () => {
    expect(BUDGETS_TOKEN_ISSUER).toBe("finance-tracker-web");
    expect(BUDGETS_TOKEN_AUDIENCE).toBe("budgets-api");
    expect(BUDGETS_TOKEN_LIFETIME_S).toBe(300);
  });

  it("never leaks plan, username or email into the browser-readable token", async () => {
    const user = await insertUser();
    await setSubscription("pro", "active");
    const { headerRaw, payloadRaw } = decode((await issue(user)).token);

    for (const leaked of [user.username, user.email!, "pro", "free", "plan"]) {
      expect(payloadRaw).not.toContain(leaked);
      expect(headerRaw).not.toContain(leaked);
    }
  });

  // ------------------------------------------------------------------------
  // Lifetime

  it("sets exp - iat to exactly 300 seconds", async () => {
    const user = await insertUser();
    const { claims } = decode((await issue(user)).token);
    expect((claims.exp as number) - (claims.iat as number)).toBe(300);
  });

  it("uses whole seconds, rounding the clock down", async () => {
    const user = await insertUser();
    const now = new Date("2026-03-01T12:00:00.999Z");
    const { claims } = decode((await issue(user, { now })).token);
    expect(claims.iat).toBe(NOW_S);
    expect(claims.exp).toBe(NOW_S + 300);
    expect(Number.isInteger(claims.iat)).toBe(true);
    expect(Number.isInteger(claims.exp)).toBe(true);
  });

  it("returns the expiry so the client knows when to refresh", async () => {
    const user = await insertUser();
    const result = await issue(user);
    expect(result).toEqual({ token: expect.any(String), expiresAt: NOW_S + 300 });
    expect(decode(result.token).claims.exp).toBe(result.expiresAt);
  });

  // ------------------------------------------------------------------------
  // sv: the session version

  it("sets sv to users.session_version", async () => {
    const user = await insertUser(4);
    expect(decode((await issue(user)).token).claims.sv).toBe(4);
  });

  it("follows session_version after a revocation", async () => {
    const before = await insertUser(0);
    expect(decode((await issue(before)).token).claims.sv).toBe(0);

    // "Log out everywhere" bumps the column; the next validated session
    // carries the new value.
    await db
      .update(schema.users)
      .set({ session_version: 1 })
      .where(eq(schema.users.id, userId));
    const after = await readSessionUser(userId);
    expect(decode((await issue(after)).token).claims.sv).toBe(1);
  });

  // ------------------------------------------------------------------------
  // maxBudgets: always getEntitlements().maxBudgets, resolved at issue time

  it.each([
    ["no subscription", null, null],
    ["pro active", "pro", "active"],
    ["pro trialing", "pro", "trialing"],
    ["pro past_due (grace period)", "pro", "past_due"],
    ["pro canceled", "pro", "canceled"],
    ["pro unpaid", "pro", "unpaid"],
    ["pro incomplete_expired", "pro", "incomplete_expired"],
    ["free active", "free", "active"],
  ] as const)(
    "maxBudgets equals getEntitlements().maxBudgets: %s",
    async (_label, plan, status) => {
      const user = await insertUser();
      if (plan && status) await setSubscription(plan, status);
      const { claims } = decode((await issue(user)).token);
      expect(claims.maxBudgets).toBe((await getEntitlements(user.id, db)).maxBudgets);
    },
  );

  it("maxBudgets is the free limit for free users and null for pro", async () => {
    const user = await insertUser();
    expect(decode((await issue(user)).token).claims.maxBudgets).toBe(
      env.billing.freeMaxBudgets,
    );
    await setSubscription("pro", "past_due");
    // Explicit null, never omitted: Python rejects a missing claim.
    const { claims, payloadRaw } = decode((await issue(user)).token);
    expect(claims.maxBudgets).toBeNull();
    expect(payloadRaw).toContain('"maxBudgets":null');
  });

  it("re-resolves maxBudgets on every issue (no caching between tokens)", async () => {
    const user = await insertUser();
    await setSubscription("pro", "active");
    expect(decode((await issue(user)).token).claims.maxBudgets).toBeNull();

    await db
      .update(schema.subscriptions)
      .set({ status: "canceled" })
      .where(eq(schema.subscriptions.user_id, userId));
    expect(decode((await issue(user)).token).claims.maxBudgets).toBe(
      env.billing.freeMaxBudgets,
    );
  });

  // ------------------------------------------------------------------------
  // No session, no token

  it("refuses to issue without a valid session (401, like other server functions)", async () => {
    let thrown: unknown;
    try {
      await issue(null);
    } catch (error) {
      thrown = error;
    }
    expect(thrown).toBeInstanceOf(Response);
    expect((thrown as Response).status).toBe(401);
  });

  // ------------------------------------------------------------------------
  // Signing primitive and the cross-language fixture

  it("signBudgetsToken produces a token verifiable with node:crypto", () => {
    const token = signBudgetsToken(FIXTURE.claims, SECRET);
    const decoded = decode(token);
    expect(decoded.signature).toBe(expectedSignature(decoded.signingInput, SECRET));
    expect(decoded.claims).toEqual(FIXTURE.claims);
  });

  it("reproduces the cross-language fixture byte for byte", () => {
    expect(signBudgetsToken(FIXTURE.claims, FIXTURE.secret)).toBe(FIXTURE.token);
    expect(decode(FIXTURE.token).header).toEqual(FIXTURE.header);
  });

  it("issues the fixture token end to end from a users row", async () => {
    // The fixture is a free user (maxBudgets 3) with session_version 2.
    expect(env.billing.freeMaxBudgets).toBe(FIXTURE.claims.maxBudgets);
    userId = FIXTURE.claims.sub;
    await db.insert(schema.users).values({
      id: userId,
      username: "fixture-user",
      password_hash: "x",
      session_version: FIXTURE.claims.sv,
    });
    const user = await readSessionUser(userId);

    const { token } = await issue(user, {
      now: new Date(FIXTURE.now * 1000),
      secret: FIXTURE.secret,
    });
    expect(token).toBe(FIXTURE.token);
  });
});
