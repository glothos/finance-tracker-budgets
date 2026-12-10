import { z } from "zod";
import { db as defaultDb } from "#/db";
import {
  issueBudgetsToken,
  type BudgetsTokenSessionUser,
} from "#/server/budgets-token.server";
import { env } from "#/server/env";

//
// Node side of the GDPR export call to the Python Budgets API (spec E5,
// *Compliance*; docs/contracts/python-to-ts-owned-tables.md "Data export").
// Node never reads the `budgets` / `budget_alerts` tables itself: it asks the
// API, server-to-server, with a budgets token for the exporting user.
//
// The export must never silently lack budgets. Every failure to get them
// (not configured, unreachable, non-2xx, bad body, timeout) is a
// BudgetsExportUnavailableError, which fails the whole export. Only TEST_MODE
// without a configured URL answers with an in-process empty stub (no Python
// API under E2E, spec Q24).

type Db = typeof defaultDb;

export const BUDGETS_EXPORT_PATH = "/budgets-api/v1/export";
export const BUDGETS_EXPORT_TIMEOUT_MS = 10_000;

// Rows are passed through as the API sent them (loose objects): the export is
// what is stored, so a column added on the Python side is not dropped here.
const exportBudgetSchema = z.looseObject({
  id: z.string(),
  category_id: z.string().nullable(),
  limit_minor: z.number().int(),
  created_at: z.string(),
  updated_at: z.string(),
});

const exportAlertSchema = z.looseObject({
  budget_id: z.string(),
  period: z.string(),
  spent_minor: z.number().int(),
  limit_minor: z.number().int(),
  created_at: z.string(),
  sent_at: z.string().nullable(),
});

const budgetsExportSchema = z.object({
  budgets: z.array(exportBudgetSchema),
  budget_alerts: z.array(exportAlertSchema),
});

export type ExportBudget = z.infer<typeof exportBudgetSchema>;
export type ExportAlert = z.infer<typeof exportAlertSchema>;
export type BudgetsExport = z.infer<typeof budgetsExportSchema>;

/** The user's budgets could not be fetched; the export must fail. The
 * message names the cause, never the token or the URL. */
export class BudgetsExportUnavailableError extends Error {
  constructor(reason: string, options?: { cause?: unknown }) {
    super(`Budgets export unavailable: ${reason}`, options);
    this.name = "BudgetsExportUnavailableError";
  }
}

export interface BudgetsExportOptions {
  /** Base URL of the Budgets API (no trailing slash needed). Default
   * env.budgetsApiUrl; null = not configured. */
  baseUrl?: string | null;
  /** Default env.isTestMode. */
  testMode?: boolean;
  timeoutMs?: number;
  /** Clock and key for the token; defaults as in issueBudgetsToken. */
  now?: Date;
  secret?: string;
  db?: Db;
}

/** The user's budgets and alert history from E5, exactly as sent. */
export async function fetchBudgetsExport(
  user: BudgetsTokenSessionUser,
  opts: BudgetsExportOptions = {},
): Promise<BudgetsExport> {
  const baseUrl = opts.baseUrl === undefined ? env.budgetsApiUrl : opts.baseUrl;
  const testMode = opts.testMode ?? env.isTestMode;

  if (!baseUrl) {
    if (testMode) return { budgets: [], budget_alerts: [] };
    throw new BudgetsExportUnavailableError("BUDGETS_API_URL is not configured");
  }

  const { token } = await issueBudgetsToken(user, {
    db: opts.db,
    now: opts.now,
    secret: opts.secret,
  });
  const url = `${baseUrl.replace(/\/+$/, "")}${BUDGETS_EXPORT_PATH}`;

  let body: unknown;
  try {
    const res = await fetch(url, {
      method: "GET",
      headers: { Authorization: `Bearer ${token}`, Accept: "application/json" },
      signal: AbortSignal.timeout(opts.timeoutMs ?? BUDGETS_EXPORT_TIMEOUT_MS),
    });
    if (!res.ok) {
      // Drain so the connection can be reused; the body is not trusted.
      await res.body?.cancel().catch(() => {});
      throw new BudgetsExportUnavailableError(`HTTP ${res.status}`);
    }
    body = await res.json();
  } catch (error) {
    if (error instanceof BudgetsExportUnavailableError) throw error;
    const reason =
      error instanceof Error && error.name === "TimeoutError"
        ? "request timed out"
        : error instanceof SyntaxError
          ? "response is not JSON"
          : "request failed";
    throw new BudgetsExportUnavailableError(reason, { cause: error });
  }

  const parsed = budgetsExportSchema.safeParse(body);
  if (!parsed.success) {
    throw new BudgetsExportUnavailableError("response does not match the contract");
  }
  return parsed.data;
}
