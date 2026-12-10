import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { getTableName, is } from "drizzle-orm";
import { PgTable } from "drizzle-orm/pg-core";
import { describe, expect, it } from "vitest";
import * as schema from "#/db/schema";
import { drizzleOwnedTables } from "#/db/drizzle-tables";

// The Drizzle side of the TS/Python boundary
// (docs/contracts/migration-order.md, python-to-ts-owned-tables.md).
// Static: no database needed.

/** Tables created by the Python migrations and Procrastinate. */
const PYTHON_TABLES = [
  "budgets",
  "budget_alerts",
  "budget_alert_runs",
  "python_migrations",
  "procrastinate_jobs",
  "procrastinate_events",
  "procrastinate_periodic_defers",
  "procrastinate_workers",
];

const root = process.cwd();

describe("drizzle-kit only sees Drizzle-owned tables", () => {
  it("tablesFilter is exactly the pgTable exports of schema.ts", () => {
    const expected = Object.values(schema as Record<string, unknown>)
      .filter((v): v is PgTable => is(v, PgTable))
      .map((t) => getTableName(t))
      .sort();
    expect(drizzleOwnedTables()).toEqual(expected);
    expect(expected).toEqual(expect.arrayContaining(["users", "categories"]));
  });

  it("no Python table passes the filter, so db:push cannot drop one", () => {
    const owned = new Set(drizzleOwnedTables());
    for (const table of PYTHON_TABLES) {
      expect(owned.has(table), table).toBe(false);
    }
  });

  it("drizzle.config.ts uses that filter", async () => {
    const saved = process.env.DATABASE_URL;
    try {
      const { default: config } = await import("../drizzle.config");
      expect((config as { tablesFilter?: unknown }).tablesFilter).toEqual(
        drizzleOwnedTables(),
      );
    } finally {
      // The config loads .env files; keep unit tests off any real database.
      if (saved === undefined) delete process.env.DATABASE_URL;
      else process.env.DATABASE_URL = saved;
    }
  });
});

describe("Drizzle never depends on Python-owned tables", () => {
  // Drizzle migrations run first (CLAUDE.md): a reference to a Python table
  // would fail on a fresh database. Case-sensitive, whole identifiers only,
  // so prose such as "Budgets API" does not count.
  const pattern = new RegExp(`\\b(${PYTHON_TABLES.join("|")})\\b`);

  it("no drizzle/*.sql migration and no schema.ts line mentions one", () => {
    const files = [
      "src/db/schema.ts",
      ...readdirSync(join(root, "drizzle"))
        .filter((f) => f.endsWith(".sql"))
        .map((f) => `drizzle/${f}`),
    ];
    expect(files.length).toBeGreaterThan(1);
    const hits: string[] = [];
    for (const file of files) {
      readFileSync(join(root, file), "utf8")
        .split("\n")
        .forEach((line, i) => {
          if (pattern.test(line)) hits.push(`${file}:${i + 1}: ${line.trim()}`);
        });
    }
    expect(hits).toEqual([]);
  });
});
