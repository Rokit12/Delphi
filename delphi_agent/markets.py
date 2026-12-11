"""Read the competition market list and rank the markets worth researching."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from .config import Config


def parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


@dataclass
class Market:
    raw: dict[str, Any]

    @property
    def address(self) -> str:
        return self.raw["address"]

    @property
    def question(self) -> str:
        return self.raw.get("question", "")

    @property
    def yes(self) -> float:
        odds = self.raw.get("odds") or {}
        try:
            return float(odds.get("yes"))
        except (TypeError, ValueError):
            return 0.5

    @property
    def cutoff(self) -> datetime | None:
        return parse_ts(self.raw.get("evidenceCutoffAt"))

    @property
    def closes(self) -> datetime | None:
        return parse_ts(self.raw.get("closesAt"))

    @property
    def judgement_pot_left(self) -> int:
        pots = self.raw.get("potsRemaining") or self.raw.get("pots") or {}
        try:
            return int(pots.get("judgement") or pots.get("judgment") or 0)
        except (TypeError, ValueError):
            return 0

    def is_open(self, now: datetime, margin_min: int) -> bool:
        if self.raw.get("status") != "open" or self.raw.get("evidenceOpen") is False:
            return False
        cut = self.cutoff
        return cut is None or cut - timedelta(minutes=margin_min) > now

    def score(self) -> float:
        """Uncertainty x money left. Markets near 50% with a full pot come first."""
        p = self.yes
        return 4 * p * (1 - p) * (self.judgement_pot_left / 1e6 + 1)

    def brief(self) -> str:
        cut = self.cutoff.strftime("%m-%d %H:%MZ") if self.cutoff else "?"
        return f"{self.address}  yes={self.yes:.2f}  pot={self.judgement_pot_left/1e6:5.2f}  cutoff={cut}  {self.question[:90]}"


def fetch_markets(cfg: Config, session: requests.Session | None = None) -> list[Market]:
    s = session or requests.Session()
    r = s.get(cfg.markets_url, headers={"User-Agent": cfg.user_agent}, timeout=60)
    r.raise_for_status()
    data = r.json()
    items = data if isinstance(data, list) else data.get("markets", [])
    return [Market(m) for m in items if isinstance(m, dict) and m.get("address")]


def candidates(markets: list[Market], cfg: Config, now: datetime | None = None) -> list[Market]:
    now = now or datetime.now(timezone.utc)
    keep = [m for m in markets if m.is_open(now, cfg.cutoff_margin_min) and cfg.min_odds <= m.yes <= cfg.max_odds]
    return sorted(keep, key=lambda m: m.score(), reverse=True)
