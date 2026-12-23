"""Request limiter.

Contract: allow(n) returns True only when n is within the documented, inclusive
range 0..100, and False otherwise.
"""

from __future__ import annotations


def allow(n: int) -> bool:
    # BUG: the upper bound is checked but the lower bound is not, so negative
    # counts are wrongly allowed.
    if n > 100:
        return False
    return True
