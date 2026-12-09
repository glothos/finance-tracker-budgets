#!/usr/bin/env bash
# Run every migration against the database in DATABASE_URL, in the fixed order:
#   1. Drizzle migrations (TypeScript app, ./drizzle)
#   2. Budgets API plain SQL migrations (Python, ./backend/migrations)
# Python migrations reference Drizzle-owned tables, so the order must not change.
# DATABASE_URL comes from the environment, else from .env.local / .env.
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"

echo "==> Drizzle migrations"
pnpm run db:migrate

echo "==> Budgets API migrations"
(cd backend && uv run python -m finance_backend.migrate)

echo "==> All migrations applied"
