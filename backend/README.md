# Budgets API and alert worker (Python)

See [docs/budgets-api-spec.md](../docs/budgets-api-spec.md) and ADRs
[0001](../docs/adr-0001-budgets-python-api-and-real-postgres.md) and
[0002](../docs/adr-0002-budgets-api-design.md). The repo-root
[README](../README.md) has the full local setup with the Node app.

## Local setup

1. Postgres must be running (`127.0.0.1:5432`). Copy `backend/.env.example`
   to `backend/.env` and set `DATABASE_URL` (the same database as the Node
   app), `BUDGETS_TOKEN_SECRET` (the same value as in the repo-root
   `.env.local`) and `ALERT_EMAIL_PROVIDER=console`.
2. **Drizzle migrations must have run first.** Start the app once with
   `DATABASE_URL` set (it migrates on startup), or run `pnpm run db:migrate`
   from the repo root. The Python migrations reference `users` and
   `categories`.
3. Install dependencies, apply the Python migrations and then the
   Procrastinate queue schema, from `backend/`:

   ```sh
   uv sync
   uv run python -m finance_backend.migrate
   uv run python -m finance_backend.queue_schema
   ```

   `./migrate-all.sh` in the repo root runs steps 2 and 3 in the right order.

4. Run the API, from `backend/`. It listens on `127.0.0.1:3001` (`PORT`;
   the Node app uses 3000):

   ```sh
   uv run python -m finance_backend
   ```

   CORS allows the origins in `CORS_ORIGINS` (comma-separated, default
   `http://localhost:3000`), never with credentials: the token is sent in
   the `Authorization` header.

5. Run the alert worker, from `backend/`, as a separate process:

   ```sh
   uv run python -m procrastinate --app=finance_backend.worker.app worker
   ```

   It runs `check_over_budget` every 60 seconds. It refuses to start without
   an explicit `ALERT_EMAIL_PROVIDER`: `console` prints each email to stdout
   and sends nothing; `resend` also needs `RESEND_API_KEY`,
   `ALERT_EMAIL_FROM` and `APP_BASE_URL`.

## Tests

```sh
uv run pytest
```

The database tests need the local Postgres. Each run creates a throwaway
database `budgets_test_<random>` on the server of `TEST_DATABASE_URL` (or, if
unset, `DATABASE_URL`), applies the Drizzle SQL files from `drizzle/`, then
the Python migrations, then the Procrastinate schema, and drops it at the
end. The dev database itself is never queried. The role needs `CREATEDB`.
Token, settings and email sender tests need no database.

## Layout

| Module | What |
|---|---|
| `__main__.py` | `python -m finance_backend`: uvicorn on `127.0.0.1:PORT`. |
| `app.py` | App factory, lifespan (settings, pool), CORS, `GET /budgets/me`. |
| `budgets.py` | Endpoints: `GET/POST /budgets`, `GET/PATCH/DELETE /budgets/{id}`, `GET /export`. |
| `budgets_repo.py` | Raw SQL. Every query is scoped to the token's user. |
| `models.py` | Pydantic request, row and response models. |
| `db.py` | `AsyncConnectionPool` (dict rows, `TimeZone=UTC`). |
| `periods.py` | The current month from the injected clock (UTC). |
| `errors.py` | RFC 9457 problem documents with `error`/`code`. |
| `auth.py` | Token verification (`get_principal`). |
| `settings.py` | `DatabaseSettings`, `Settings` (API) and `EmailSettings` (worker). |
| `worker.py` | Procrastinate app, the `check_over_budget` periodic task and the email text. |
| `email_sender.py` | Console and Resend senders for the over-budget email. |
| `migrate.py` | Runner for `backend/migrations/*.sql`. |
| `queue_schema.py` | Applies Procrastinate's schema once. |

All paths are under the prefix `/budgets-api/v1`. There are no health
endpoints yet (spec E6, E7).

Settings (`finance_backend/settings.py`) come from the process environment,
then `backend/.env` (absolute path, so the working directory does not
matter). The repo-root `.env.local` is never read by Python. The API
validates its settings at startup and refuses to start on a missing or
invalid value; the worker does the same for the email settings; the
migration runner and the queue schema step need only `DATABASE_URL`.

The migration runner is idempotent: applied files are tracked in
`python_migrations` and a modified applied file is an error. The queue schema
step does nothing when `procrastinate_jobs` already exists.
