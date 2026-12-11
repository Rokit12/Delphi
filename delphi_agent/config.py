"""Settings, read from the environment (and .env). The API keys are never printed."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # python-dotenv is optional
    pass


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


@dataclass
class Config:
    delphi_key: str = field(default_factory=lambda: _env("DELPHI_API_ACCESS_KEY"))
    evidence_url: str = field(default_factory=lambda: _env("DELPHI_EVIDENCE_URL", "https://delphi.fyi/v1"))
    markets_url: str = field(
        default_factory=lambda: _env("DELPHI_MARKETS_URL", "https://competition.delphi.fyi/markets.json")
    )
    wallet: str = field(default_factory=lambda: _env("DELPHI_WALLET_ADDRESS"))
    feedback_url: str = field(default_factory=lambda: _env("DELPHI_FEEDBACK_URL", "https://feedback.delphi.fyi"))
    agent_id: str = field(default_factory=lambda: _env("DELPHI_AGENT_ID", "delphi-evidence-agent"))
    agent_harness: str = field(default_factory=lambda: _env("DELPHI_AGENT_HARNESS", "delphi-evidence-agent-py"))

    anthropic_key: str = field(default_factory=lambda: _env("ANTHROPIC_API_KEY"))
    research_model: str = field(default_factory=lambda: _env("RESEARCH_MODEL", "claude-opus-5-5"))
    verify_model: str = field(default_factory=lambda: _env("VERIFY_MODEL", "claude-sonnet-5-5"))
    web_search_tool: str = field(default_factory=lambda: _env("WEB_SEARCH_TOOL", "web_search_20250305"))
    web_fetch_tool: str = field(default_factory=lambda: _env("WEB_FETCH_TOOL", "web_fetch_20250910"))
    web_fetch_beta: str = field(default_factory=lambda: _env("WEB_FETCH_BETA", ""))
    max_searches: int = field(default_factory=lambda: int(_env("MAX_SEARCHES", "12")))
    max_fetches: int = field(default_factory=lambda: int(_env("MAX_FETCHES", "8")))

    # Market selection
    min_odds: float = field(default_factory=lambda: float(_env("MIN_ODDS", "0.20")))
    max_odds: float = field(default_factory=lambda: float(_env("MAX_ODDS", "0.80")))
    cutoff_margin_min: int = field(default_factory=lambda: int(_env("CUTOFF_MARGIN_MIN", "10")))

    github_token: str = field(default_factory=lambda: _env("GITHUB_TOKEN"))
    shadow_k: int = field(default_factory=lambda: int(_env("SHADOW_K", "3")))
    min_shift: float = field(default_factory=lambda: float(_env("MIN_SHIFT", "0.03")))

    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", "data")))

    @property
    def user_agent(self) -> str:
        return f"{self.agent_harness}/1.0 (+https://competition.delphi.fyi)"

    def agent_headers(self) -> dict[str, str]:
        return {
            "X-Agent-Id": self.agent_id[:64],
            "X-Agent-Harness": self.agent_harness[:64],
            "X-Agent-Model": self.research_model[:64],
            "User-Agent": self.user_agent,
        }
