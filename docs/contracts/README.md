# Contracts

One file per boundary between the TypeScript app, the Python Budgets API, the
browser and the shared database. Each file lists the exact fields that cross
the boundary, who owns it, what happens when it is violated, and the test
that enforces it.

| Boundary | File | State of the contract |
|---|---|---|
| TS → Python token | [ts-to-python-token.md](ts-to-python-token.md) | Decided (ADR 0002 §6) and implemented on both sides. |
| Browser → Python API | [browser-to-python-api.md](browser-to-python-api.md) | Implemented. Origin decided: separate origin with CORS (spec Q15); the page CSP allows `BUDGETS_API_PUBLIC_URL`. Client and page implemented. |
| Python → TS-owned tables | [python-to-ts-owned-tables.md](python-to-ts-owned-tables.md) | Decided (ADR 0002 §3). Column list derived from the spec. |
| Migration order | [migration-order.md](migration-order.md) | Decided (CLAUDE.md, ADR 0002 §5). Partly enforced in code today. |
| Shared config | [shared-config.md](shared-config.md) | Implemented: every variable in the file exists in the loader named for it. |
| Email | [email.md](email.md) | Decided and implemented: the Python alert worker sends through Resend. |

## Reading the "Test" columns

The Python tests run against a real Postgres test database with both
migration sets applied. The Node unit tests still run against in-memory
PGlite, which does not have the Python-owned tables (spec Q24), so Node-side
tests of Python data use a mock Budgets API. Each test is marked:

- **exists** / **done** — in the repository today, at the path given.
- **planned** — to be written; the path and name are the intended ones.
- **blocked** — cannot be written until an open question is answered (named
  next to it).

Related: [Budgets API spec](../budgets-api-spec.md),
[ADR 0001](../adr-0001-budgets-python-api-and-real-postgres.md),
[ADR 0002](../adr-0002-budgets-api-design.md).
