"""The budget month (spec "General rules", Q1).

Computed in Python and passed to SQL as bound parameters; never
`CURRENT_DATE` or `now()`, which follow the session zone. The month is either
the one the client asks for (`?month=YYYY-MM`, the browser's local month) or,
by default, the current UTC month from the injected clock.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime

# ASCII digits only: `\d` would also accept e.g. full-width digits.
_MONTH_RE = re.compile(r"[0-9]{4}-[0-9]{2}")


@dataclass(frozen=True)
class Month:
    start: date  # first day, inclusive
    end: date  # first day of the next month, exclusive

    @classmethod
    def of(cls, year: int, month: int) -> Month:
        """Raises ValueError when the month or its end is not a valid date
        (year 0, month 13, 9999-12)."""
        start = date(year, month, 1)
        end = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
        return cls(start=start, end=end)

    @classmethod
    def containing(cls, unix_seconds: int) -> Month:
        today = datetime.fromtimestamp(unix_seconds, UTC).date()
        return cls.of(today.year, today.month)

    @classmethod
    def parse(cls, text: str) -> Month:
        """`YYYY-MM`, months 0001-01 ..= 9999-11. Raises ValueError."""
        if not _MONTH_RE.fullmatch(text):
            raise ValueError("must be a month in the form YYYY-MM")
        try:
            return cls.of(int(text[:4]), int(text[5:]))
        except ValueError:
            raise ValueError("must be a month between 0001-01 and 9999-11") from None
