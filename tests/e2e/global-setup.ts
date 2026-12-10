//
// E2E global setup: a fresh test database for every run.
//
//   1. DROP DATABASE <name> WITH (FORCE), then CREATE DATABASE <name>, on the
//      server of E2E_DATABASE_URL (tests/e2e/test-env.ts).
//   2. ./migrate-all.sh against it: Drizzle migrations first, then the Python
//      Budgets API migrations, then the Procrastinate schema (fixed order,
//      CLAUDE.md).
//
// Run by the first webServer in playwright.config.ts, before either server
// starts, rather than as Playwright's `globalSetup`: Playwright starts the
// webServers BEFORE globalSetup, so a reset there would drop the database
// under two connected servers (and on a first run the servers could not
// start at all).
//
//   pnpm exec tsx tests/e2e/global-setup.ts

import { execFileSync } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import pg from "pg";
import { E2E_DATABASE_URL } from "./test-env.ts";

const REPO_ROOT = join(dirname(fileURLToPath(import.meta.url)), "..", "..");

function quoteIdent(name: string): string {
  return `"${name.replaceAll('"', '""')}"`;
}

export async function resetTestDatabase(url: string = E2E_DATABASE_URL): Promise<void> {
  const target = new URL(url);
  const dbName = decodeURIComponent(target.pathname.replace(/^\//, ""));
  // Never drop a database that is not obviously a test database.
  if (!/^[A-Za-z0-9_]+_test$/.test(dbName)) {
    throw new Error(
      `[e2e] refusing to reset "${dbName}": the E2E database name must end in "_test".`,
    );
  }

  // DROP/CREATE DATABASE cannot run inside the target database itself.
  const maintenance = new URL(url);
  maintenance.pathname = "/postgres";
  const client = new pg.Client({ connectionString: maintenance.toString() });
  await client.connect();
  try {
    await client.query(`DROP DATABASE IF EXISTS ${quoteIdent(dbName)} WITH (FORCE)`);
    await client.query(`CREATE DATABASE ${quoteIdent(dbName)}`);
  } finally {
    await client.end();
  }
  console.log(`[e2e] recreated database ${dbName}`);

  execFileSync(join(REPO_ROOT, "migrate-all.sh"), {
    cwd: REPO_ROOT,
    env: { ...process.env, DATABASE_URL: url },
    stdio: "inherit",
  });
}

export default async function globalSetup(): Promise<void> {
  await resetTestDatabase();
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  globalSetup().catch((error: unknown) => {
    console.error(error);
    process.exit(1);
  });
}
