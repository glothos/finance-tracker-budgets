"""The budget month (spec "General rules", Q1: UTC).

Computed in Python from the injected clock and passed to SQL as bound
parameters; never `CURRENT_DATE` or `now()`, which follow the session zone.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime


@dataclass(frozen=True)
class Month:
    start: date  # first day, inclusive
    end: date  # first day of the next month, exclusive

    @classmethod
    def containing(cls, unix_seconds: int) -> Month:
        today = datetime.fromtimestamp(unix_seconds, UTC).date()
        start = today.replace(day=1)
        if start.month == 12:
            end = date(start.year + 1, 1, 1)
        else:
            end = date(start.year, start.month + 1, 1)
        return cls(start=start, end=end)
