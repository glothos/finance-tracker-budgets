# Budgets API (Python)

See [docs/budgets-api-spec.md](../docs/budgets-api-spec.md) and ADRs
[0001](../docs/adr-0001-budgets-python-api-and-real-postgres.md) and
[0002](../docs/adr-0002-budgets-api-design.md).

## Local setup

1. Postgres must be running (`127.0.0.1:5432`) and `DATABASE_URL` set in the
   repo-root `.env.local` (or the environment).
2. **Drizzle migrations must have run first.** Start the app once with
   `DATABASE_URL` set (it migrates on startup), or run `pnpm run db:migrate`
   from the repo root. The Python migrations reference `users` and
   `categories`.
3. Install dependencies and apply the Python migrations, from `backend/`:

   ```sh
   uv sync
   uv run python -m finance_backend.migrate
   ```

The runner reads `DATABASE_URL` from the environment, falling back to the
repo-root `.env.local`, then `.env`. It is idempotent: applied files are
tracked in `python_migrations` and a modified applied file is an error.
