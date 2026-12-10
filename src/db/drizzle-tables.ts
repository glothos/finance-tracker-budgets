import { getTableName, is } from "drizzle-orm";
import { PgTable } from "drizzle-orm/pg-core";
import * as schema from "./schema";

//
// The tables Drizzle owns: exactly the pgTable exports of schema.ts. Used as
// drizzle-kit's `tablesFilter` (drizzle.config.ts) so `db:push`/`db:pull`
// only ever see these. The Python Budgets API's tables (budgets,
// budget_alerts, budget_alert_runs, python_migrations, Procrastinate's
// tables) live in the same database and schema; without the filter
// `db:push` would offer to drop them (docs/contracts/python-to-ts-owned-tables.md,
// CLAUDE.md "Migrations and schema changes").
//
// No "#/" imports: drizzle-kit loads this through drizzle.config.ts.

export function drizzleOwnedTables(): string[] {
  return Object.values(schema as Record<string, unknown>)
    .filter((value): value is PgTable => is(value, PgTable))
    .map((table) => getTableName(table))
    .sort();
}
