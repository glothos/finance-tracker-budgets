# Budgets API (Python)

See [docs/budgets-api-spec.md](../docs/budgets-api-spec.md) and ADRs
[0001](../docs/adr-0001-budgets-python-api-and-real-postgres.md) and
[0002](../docs/adr-0002-budgets-api-design.md).

## Local setup

1. Postgres must be running (`127.0.0.1:5432`). Copy `backend/.env.example`
   to `backend/.env` and set `DATABASE_URL` (the same database as the Node
   app) and `BUDGETS_TOKEN_SECRET` (the same value as in the repo-root
   `.env.local`).
2. **Drizzle migrations must have run first.** Start the app once with
   `DATABASE_URL` set (it migrates on startup), or run `pnpm run db:migrate`
   from the repo root. The Python migrations reference `users` and
   `categories`.
3. Install dependencies and apply the Python migrations, from `backend/`:

   ```sh
   uv sync
   uv run python -m finance_backend.migrate
   ```

4. Run the API, from `backend/`:

   ```sh
   uv run uvicorn finance_backend.app:app
   ```

Settings (`finance_backend/settings.py`) come from the process environment,
then `backend/.env` (absolute path, so the working directory does not
matter). The repo-root `.env.local` is never read by Python. The API
validates them at startup and refuses to start on a missing or invalid value;
the migration runner needs only `DATABASE_URL`.

The runner is idempotent: applied files are tracked in `python_migrations`
and a modified applied file is an error.
