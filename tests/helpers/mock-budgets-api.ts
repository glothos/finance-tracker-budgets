// A mock of the Python Budgets API's export endpoint (spec E5) for unit tests.
//
// A real HTTP server on 127.0.0.1 (random port), so the code under test runs
// its real `fetch`: connection refused, timeouts, status codes and bodies all
// go over a socket. It behaves like E5 where the Node side can observe it:
//
// - only `GET /budgets-api/v1/export`; other paths 404, other methods 405
// - `Authorization: Bearer <token>`, verified here with node:crypto only
//   (never with the code under test): HS256 signature, `iss`, `aud`, `sub`.
//   `exp` is not checked, so tests can mint tokens with a fixed clock.
//   Anything else is 401 `unauthorized`, like the real API.
// - 200 `{ budgets, budget_alerts }` for the token's `sub`, from what the test
//   stored with `setExport()`; a user with nothing stored gets empty lists.
//
// `respondWith()` replaces the answer to simulate a broken or slow API.

import { createHmac, timingSafeEqual } from "node:crypto";
import {
  createServer,
  type IncomingMessage,
  type ServerResponse,
} from "node:http";
import type { AddressInfo } from "node:net";
import type { BudgetsExport } from "../../src/server/budgets-export.server.ts";

export const EXPORT_PATH = "/budgets-api/v1/export";
const ISSUER = "finance-tracker-web";
const AUDIENCE = "budgets-api";

export interface RecordedRequest {
  method: string;
  path: string;
  authorization: string | undefined;
  /** Claims of a token that passed verification; null if it was rejected. */
  claims: Record<string, unknown> | null;
}

export type MockOverride =
  /** Answer with this status and JSON body (default `{}`). */
  | { status: number; body?: unknown }
  /** Answer 200 with this raw text (e.g. an HTML error page from a proxy). */
  | { raw: string; status?: number; contentType?: string }
  /** Accept the request and never answer. */
  | { hang: true };

export interface MockBudgetsApi {
  /** Base URL, e.g. `http://127.0.0.1:54321` (no trailing slash). */
  url: string;
  /** The HMAC key tokens must be signed with. */
  secret: string;
  requests: RecordedRequest[];
  /** What E5 returns for `userId`. */
  setExport(userId: string, data: BudgetsExport): void;
  /** Answer every following request with `override` until `reset()`. */
  respondWith(override: MockOverride): void;
  /** Forget requests, stored exports and overrides. */
  reset(): void;
  close(): Promise<void>;
}

function problem(res: ServerResponse, status: number, code: string, extra = {}) {
  res.writeHead(status, {
    "Content-Type": "application/problem+json",
    ...extra,
  });
  res.end(
    JSON.stringify({
      type: `urn:finance-tracker:problem:${code}`,
      title: code,
      status,
      detail: code,
      error: code,
      code,
    }),
  );
}

/** Verify an HS256 compact JWS and return its claims, or null. */
function verify(token: string, secret: string): Record<string, unknown> | null {
  const parts = token.split(".");
  if (parts.length !== 3) return null;
  const [header, payload, signature] = parts;
  const expected = createHmac("sha256", secret)
    .update(`${header}.${payload}`)
    .digest();
  const given = Buffer.from(signature, "base64url");
  if (given.length !== expected.length || !timingSafeEqual(given, expected)) {
    return null;
  }
  try {
    const head = JSON.parse(Buffer.from(header, "base64url").toString("utf8"));
    const claims = JSON.parse(Buffer.from(payload, "base64url").toString("utf8"));
    if (head.alg !== "HS256") return null;
    if (claims.iss !== ISSUER || claims.aud !== AUDIENCE) return null;
    if (typeof claims.sub !== "string" || !claims.sub) return null;
    return claims;
  } catch {
    return null;
  }
}

export async function startMockBudgetsApi(
  secret: string,
): Promise<MockBudgetsApi> {
  const exports = new Map<string, BudgetsExport>();
  const requests: RecordedRequest[] = [];
  let override: MockOverride | null = null;

  const handle = (req: IncomingMessage, res: ServerResponse) => {
    const path = new URL(req.url ?? "/", "http://mock").pathname;
    const authorization = req.headers.authorization;
    const token = authorization?.match(/^Bearer (.+)$/i)?.[1];
    const claims = token ? verify(token, secret) : null;
    requests.push({ method: req.method ?? "", path, authorization, claims });

    if (override) {
      if ("hang" in override) return; // keep the socket open, never answer
      if ("raw" in override) {
        res.writeHead(override.status ?? 200, {
          "Content-Type": override.contentType ?? "text/html",
        });
        res.end(override.raw);
        return;
      }
      res.writeHead(override.status, { "Content-Type": "application/json" });
      res.end(JSON.stringify(override.body ?? {}));
      return;
    }

    if (path !== EXPORT_PATH) return problem(res, 404, "not_found");
    if (req.method !== "GET") {
      return problem(res, 405, "method_not_allowed", { Allow: "GET" });
    }
    if (!claims) {
      return problem(res, 401, "unauthorized", { "WWW-Authenticate": "Bearer" });
    }
    const data = exports.get(claims.sub as string) ?? {
      budgets: [],
      budget_alerts: [],
    };
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify(data));
  };

  const server = createServer(handle);
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as AddressInfo;

  return {
    url: `http://127.0.0.1:${port}`,
    secret,
    requests,
    setExport: (userId, data) => exports.set(userId, data),
    respondWith: (next) => {
      override = next;
    },
    reset: () => {
      requests.length = 0;
      exports.clear();
      override = null;
    },
    close: () =>
      new Promise<void>((resolve, reject) => {
        // Hanging requests would otherwise keep close() waiting forever.
        server.closeAllConnections();
        server.close((err) => (err ? reject(err) : resolve()));
      }),
  };
}

/** A base URL nothing listens on: a started-then-closed mock's address. */
export async function unreachableBudgetsApiUrl(): Promise<string> {
  const mock = await startMockBudgetsApi("unused-secret-unused-secret-unused");
  await mock.close();
  return mock.url;
}
