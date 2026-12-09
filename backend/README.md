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

4. Run the API, from `backend/`. It listens on `127.0.0.1:3001` (`PORT`;
   the Node app uses 3000):

   ```sh
   uv run python -m finance_backend
   ```

   CORS allows the origins in `CORS_ORIGINS` (comma-separated, default
   `http://localhost:3000`), never with credentials: the token is sent in
   the `Authorization` header.

## Tests

```sh
uv run pytest
```

The budgets endpoint tests need the local Postgres. Each run creates a
throwaway database `budgets_test_<random>` on the server of
`TEST_DATABASE_URL` (or, if unset, `DATABASE_URL`), applies the Drizzle SQL
files from `drizzle/` and then the Python migrations, and drops it at the
end. The dev database itself is never queried. The role needs `CREATEDB`.
Token and settings tests need no database.

## Layout

| Module | What |
|---|---|
| `app.py` | App factory, lifespan (settings, pool), CORS. |
| `budgets.py` | Endpoints: `GET/POST /budgets`, `GET/PATCH/DELETE /budgets/{id}`. |
| `budgets_repo.py` | Raw SQL. Every query is scoped to the token's user. |
| `models.py` | Pydantic request, row and response models. |
| `db.py` | `AsyncConnectionPool` (dict rows, `TimeZone=UTC`). |
| `periods.py` | The current month from the injected clock (UTC). |
| `errors.py` | RFC 9457 problem documents with `error`/`code`. |
| `auth.py` | Token verification (`get_principal`). |

Settings (`finance_backend/settings.py`) come from the process environment,
then `backend/.env` (absolute path, so the working directory does not
matter). The repo-root `.env.local` is never read by Python. The API
validates them at startup and refuses to start on a missing or invalid value;
the migration runner needs only `DATABASE_URL`.

The runner is idempotent: applied files are tracked in `python_migrations`
and a modified applied file is an error.
