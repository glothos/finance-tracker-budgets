import { createHmac } from "node:crypto";
import { db as defaultDb } from "#/db";
import { getEntitlements } from "#/server/billing.server";
import { env } from "#/server/env";

//
// Issues the short-lived token the browser sends to the Python Budgets API
// (docs/contracts/ts-to-python-token.md). HS256 over node:crypto, no JWT
// library. The claim set, its order and the compact JSON serialization are
// pinned by docs/contracts/fixtures/budgets-token.json, which the Python
// verifier also tests against: change both sides in the same release.

type Db = typeof defaultDb;

export const BUDGETS_TOKEN_ISSUER = "finance-tracker-web";
export const BUDGETS_TOKEN_AUDIENCE = "budgets-api";
export const BUDGETS_TOKEN_LIFETIME_S = 300;

export interface BudgetsTokenClaims {
  iss: string;
  aud: string;
  /** users.id */
  sub: string;
  /** Entitlements.maxBudgets; null = unlimited. Never omitted. */
  maxBudgets: number | null;
  /** users.session_version at issue time. */
  sv: number;
  iat: number;
  exp: number;
}

export interface IssuedBudgetsToken {
  token: string;
  /** Unix seconds; equals the token's exp claim. */
  expiresAt: number;
}

/** The fields of resolveSessionUser()'s result that the token needs. */
export interface BudgetsTokenSessionUser {
  id: string;
  session_version: number;
}

const HEADER = JSON.stringify({ alg: "HS256", typ: "JWT" });

function b64url(input: string): string {
  return Buffer.from(input, "utf8").toString("base64url");
}

/** Sign a claim set. Serializes claims in contract order regardless of the
 * input object's key order, so the output is byte-for-byte reproducible. */
export function signBudgetsToken(
  claims: BudgetsTokenClaims,
  secret: string,
): string {
  const { maxBudgets } = claims;
  if (maxBudgets !== null && !(Number.isInteger(maxBudgets) && maxBudgets >= 0)) {
    // Python would reject it anyway; fail here so the cause is visible.
    throw new Error("maxBudgets must be a non-negative integer or null.");
  }
  const ordered: BudgetsTokenClaims = {
    iss: claims.iss,
    aud: claims.aud,
    sub: claims.sub,
    maxBudgets,
    sv: claims.sv,
    iat: claims.iat,
    exp: claims.exp,
  };
  const signingInput = `${b64url(HEADER)}.${b64url(JSON.stringify(ordered))}`;
  const signature = createHmac("sha256", secret)
    .update(signingInput)
    .digest("base64url");
  return `${signingInput}.${signature}`;
}

/**
 * Token for the current session user. `user` is the result of
 * resolveSessionUser(): null (no valid session) is a 401, the same as every
 * other server function. maxBudgets is resolved now, never cached.
 */
export async function issueBudgetsToken(
  user: BudgetsTokenSessionUser | null,
  opts: { db?: Db; now?: Date; secret?: string } = {},
): Promise<IssuedBudgetsToken> {
  if (!user) {
    throw new Response("Unauthorized", { status: 401 });
  }
  const { maxBudgets } = await getEntitlements(user.id, opts.db ?? defaultDb);
  const iat = Math.floor((opts.now ?? new Date()).getTime() / 1000);
  const exp = iat + BUDGETS_TOKEN_LIFETIME_S;
  const token = signBudgetsToken(
    {
      iss: BUDGETS_TOKEN_ISSUER,
      aud: BUDGETS_TOKEN_AUDIENCE,
      sub: user.id,
      maxBudgets,
      sv: user.session_version,
      iat,
      exp,
    },
    opts.secret ?? env.budgetsTokenSecret,
  );
  return { token, expiresAt: exp };
}
