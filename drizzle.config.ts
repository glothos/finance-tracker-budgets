import { config } from "dotenv";
import { defineConfig } from "drizzle-kit";
import { drizzleOwnedTables } from "./src/db/drizzle-tables";

config({ path: [".env.local", ".env"] });

export default defineConfig({
  out: "./drizzle",
  schema: "./src/db/schema.ts",
  dialect: "postgresql",
  // Only the tables schema.ts defines. The Python Budgets API owns other
  // tables in the same database; push/pull must never touch them.
  tablesFilter: drizzleOwnedTables(),
  dbCredentials: {
    url: process.env.DATABASE_URL ?? "",
  },
});
