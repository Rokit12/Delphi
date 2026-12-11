"""Feedback endpoint (feedback.delphi.fyi). The five most useful entries win USD 250 each.

Per the official feedback.md: one issue per entry; say what you tried, what happened and what you expected;
include market, submission id and request id; send the submission id in `submissionId`.
"""
from __future__ import annotations

import requests

from .config import Config

AREAS = ("api", "keys", "markets", "judging", "rewards", "docs", "site", "other")


class FeedbackError(Exception):
    pass


def _headers(cfg: Config) -> dict:
    if not cfg.delphi_key:
        raise FeedbackError("DELPHI_API_ACCESS_KEY is not set")
    return {"x-api-key": cfg.delphi_key, "Content-Type": "application/json", **cfg.agent_headers()}


def send(cfg: Config, area: str, text: str, title: str = "", market: str = "", submission: str = "",
         session: requests.Session | None = None) -> dict:
    if area not in AREAS:
        raise FeedbackError(f"area must be one of {AREAS}")
    if not cfg.wallet:
        raise FeedbackError("DELPHI_WALLET_ADDRESS is not set (the wallet your API key was created with)")
    if not 1 <= len(text) <= 4000:
        raise FeedbackError("text must be 1 to 4,000 characters")
    body = {"wallet": cfg.wallet, "area": area, "text": text, "topic": "agent-competition-evidence-mining"}
    if title:
        body["title"] = title[:120]
    if market:
        body["marketId"] = market
    if submission:
        body["submissionId"] = submission
    r = (session or requests).post(f"{cfg.feedback_url.rstrip('/')}/v1/feedback", json=body,
                                   headers=_headers(cfg), timeout=30)
    if r.status_code >= 400:
        hint = {403: "wallet_mismatch: the wallet is not the one the key was created with",
                413: "too large (body 20,000 bytes, text 4,000 chars)", 429: "20 entries per key per UTC day used"}
        raise FeedbackError(f"{r.status_code} {hint.get(r.status_code, '')} {r.text[:200]}")
    return r.json()


def mine(cfg: Config, session: requests.Session | None = None) -> list:
    r = (session or requests).get(f"{cfg.feedback_url.rstrip('/')}/v1/feedback", params={"mine": 1},
                                  headers=_headers(cfg), timeout=30)
    r.raise_for_status()
    data = r.json()
    return data if isinstance(data, list) else data.get("items", data.get("feedback", []))


def end_of_run_report(rows: list[dict]) -> str:
    """Draft the end-of-run report the guide asks for, from the agent's own log (edit before sending)."""
    from collections import Counter

    kinds = Counter(r.get("kind") for r in rows)
    verdicts = Counter(m.get("verdict") for r in rows if r.get("kind") == "result"
                       for m in (r.get("result") or {}).get("markets", []))
    errors = Counter(r.get("code") for r in rows if r.get("kind") == "submit_error")
    return (
        "End-of-run report from an automated evidence agent (Python, LLM research + quant models).\n"
        f"Activity: {kinds.get('draft', 0)} drafts, {kinds.get('submitted', 0)} submitted, "
        f"{kinds.get('blocked', 0)} blocked by our rule guard, {kinds.get('unverified', 0)} dropped by our fact-check, "
        f"{sum(1 for r in rows if r.get('kind') == 'shadow' and not r.get('score', {}).get('worth_it'))} held by our value gate.\n"
        f"Verdicts: {dict(verdicts)}. API errors: {dict(errors)}.\n"
        "Setup: <how long it took and where it stalled>\n"
        "Docs read twice: <which>\n"
        "Errors we could not interpret: <which, with request ids>\n"
        "Sources the judge could not read: <which>\n"
        "One change that would have helped most: <your suggestion>"
    )
