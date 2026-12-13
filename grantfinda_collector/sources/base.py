"""What every source module receives: polite fetcher, today's date, state lookups and budgets."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Optional

from ..http import PoliteFetcher


class PageBudget:
    """Cap on HTML pages fetched per run (watchlist pages and aggregator articles)."""

    def __init__(self, limit: int):
        self.limit = limit
        self.used = 0

    def take(self) -> bool:
        if self.used >= self.limit:
            return False
        self.used += 1
        return True


@dataclass
class SourceContext:
    fetcher: PoliteFetcher
    today: date
    budget: PageBudget
    # is_known(item_id, content_hash) -> True when the item was processed before with the same content
    is_known: Callable[[str, str], bool] = lambda _id, _hash: False
    official_domains: set = field(default_factory=set)
    base_dir: Optional[str] = None
