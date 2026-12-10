import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

// docs/contracts/shared-config.md: a variable a loader reads but its
// .env.example does not mention fails nothing; the next person just cannot
// discover it. Both loaders are read as text so this runs with no env.

const root = process.cwd();
const read = (path: string) => readFileSync(join(root, path), "utf8");

/** Names that appear as `NAME=` or `# NAME=` at the start of a line. */
function documented(example: string): Set<string> {
  return new Set(
    [...example.matchAll(/^#?\s*([A-Z][A-Z0-9_]*)=/gm)].map((m) => m[1]!),
  );
}

/** Run modes set by tooling (Vite, Vitest, Playwright), not settings. */
const NODE_NOT_SETTINGS = new Set(["NODE_ENV", "TEST_MODE"]);

describe(".env.example files list every variable their loader reads", () => {
  it("every key of envSchema in src/server/env.ts is in .env.example", () => {
    const source = read("src/server/env.ts");
    const schema = source.match(/const envSchema = z\.object\(\{([\s\S]*?)\n\}\);/);
    expect(schema, "envSchema not found").not.toBeNull();
    const keys = [...schema![1]!.matchAll(/^\s+([A-Z][A-Z0-9_]*):/gm)].map(
      (m) => m[1]!,
    );
    expect(keys).toContain("BUDGETS_API_PUBLIC_URL");

    const example = documented(read(".env.example"));
    const missing = keys.filter(
      (k) => !NODE_NOT_SETTINGS.has(k) && !example.has(k),
    );
    expect(missing).toEqual([]);
  });

  it("every field of the Python settings classes is in backend/.env.example", () => {
    const source = read("backend/finance_backend/settings.py");
    // pydantic-settings maps a field `cors_origins` to CORS_ORIGINS.
    const fields = [
      ...source.matchAll(/^ {4}([a-z][a-z0-9_]*)\s*:\s*[A-Za-z]/gm),
    ].map((m) => m[1]!.toUpperCase());
    expect(fields).toEqual(
      expect.arrayContaining(["DATABASE_URL", "BUDGETS_TOKEN_SECRET", "CORS_ORIGINS"]),
    );

    const example = documented(read("backend/.env.example"));
    expect(fields.filter((f) => !example.has(f))).toEqual([]);
  });
});
