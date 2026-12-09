"""Run the Budgets API:  uv run python -m finance_backend

Listens on 127.0.0.1:PORT (default 3001; the Node app uses 3000).
"""

from __future__ import annotations

import uvicorn

from finance_backend.settings import get_settings


def main() -> None:
    uvicorn.run("finance_backend.app:app", host="127.0.0.1", port=get_settings().port)


if __name__ == "__main__":
    main()
