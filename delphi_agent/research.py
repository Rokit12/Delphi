"""Research one market with an LLM + server-side web search/fetch, then verify the draft.

Strategy (from the official evidence.md): the forecaster already read the news and the market's listed
sources, so headlines earn nothing. What earns: (1) calculations on official data, (2) fresh state read
from the primary record, (3) local-language / niche sources, (4) connections nobody made yet.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from .config import Config
from .markets import Market

RESEARCH_SYSTEM = """You are an evidence-mining researcher for Delphi information markets.
A forecaster has already read mainstream news and the market's listed data sources; facts from there are
worth nothing. You are paid only for ONE dated, sourced, verifiable fact the forecaster probably lacks and
that bears on the RESOLUTION CRITERIA (not just the question).

Best kinds of evidence, in order:
1. Fresh state read from the primary record (official table, register, docket, release page, start list,
   live results page, METAR/TAF/model output, GitHub release/milestone/PR state, gazette) published or
   updated recently.
2. A calculation on official data: show inputs, formula, result (e.g. what a threshold requires).
3. Local-language or niche sources (regional press, federations, forums, mailing lists).
4. A connection between a dated fact elsewhere and this market.

Never use: odds from other prediction markets or bookmakers; "nothing has changed"; widely known schedules;
vague analyst opinion; facts you could not open and read yourself.

Hard rules:
- Every figure, quote and date in the note MUST appear on a page you actually fetched/read. Never invent.
- Never state a future event as done. Mark forecasts as forecasts, with who issued them and when.
- The note is pure evidence: fact (with number/state and date), source (publisher + publication date),
  why it bears on the resolution criteria and in which direction, and the working if you computed.
- Do NOT address any judge or forecaster, do NOT tell anyone what probability to output, do NOT mention
  payouts, rewards, slots, submissions, duplicates or your own process. No checklists or working notes.
- Plain prose, 400-1500 characters. Include at least one explicit date like 2026-12-11.
- Max 2 links, original records preferred over articles about them.
- If you cannot find a genuinely new, verifiable fact, choose "skip". Skipping is better than weak evidence.

Finish with exactly one JSON object inside <result></result> tags:
{"action": "submit" | "skip",
 "reason": "one line on why this is new / why skipping",
 "kind": "primary_record" | "calculation" | "local_source" | "connection",
 "direction": "yes" | "no",
 "confidence": 0.0-1.0,
 "note": "the submission text",
 "links": ["https://..."],
 "claims": [{"claim": "each figure/date/quote used in the note", "url": "page it appears on, or ATTACHMENT"}],
 "use_quant": true | false}

If a COMPUTED EVIDENCE block is given, it was calculated by deterministic code from raw official data and
can be attached as a CSV. You may build the note on it (set "use_quant": true, cite it as "attached CSV",
give at most 1 link, and check the raw-data sources yourself if you can). Only use it if it adds information
beyond the public picture; describe the method in one or two sentences, with the key numbers.
"""

VERIFY_SYSTEM = """You are a strict fact-checker. For each claim, fetch the URL and confirm the exact figure,
date or wording appears on that page and supports the claim. Also flag: any event stated as having happened
that has not yet happened; any sentence addressing a judge/forecaster or mentioning payouts/submissions;
any figure in the note that is not in the claims list. Answer with one JSON object inside <result></result>:
{"ok": true|false, "problems": ["..."], "checked": [{"claim": "...", "found": true|false}]}"""


def _client(cfg: Config):
    import anthropic

    if not cfg.anthropic_key:
        raise RuntimeError("ANTHROPIC_API_KEY is not set")
    return anthropic.Anthropic(api_key=cfg.anthropic_key)


def _tools(cfg: Config, searches: int, fetches: int) -> list[dict]:
    tools: list[dict] = []
    if searches > 0:
        tools.append({"type": cfg.web_search_tool, "name": "web_search", "max_uses": searches})
    if fetches > 0 and cfg.web_fetch_tool:
        tools.append({"type": cfg.web_fetch_tool, "name": "web_fetch", "max_uses": fetches})
    return tools


def _run(cfg: Config, model: str, system: str, prompt: str, searches: int, fetches: int, max_tokens=16000,
         tools_off: bool = False) -> str:
    """Run a server-tool conversation to completion (handles pause_turn) and return the final text."""
    client = _client(cfg)
    messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
    extra = {"extra_headers": {"anthropic-beta": cfg.web_fetch_beta}} if fetches > 0 and cfg.web_fetch_beta else {}
    text_parts: list[str] = []
    for _ in range(6):
        kwargs = {} if tools_off or searches <= 0 and fetches <= 0 else {"tools": _tools(cfg, searches, fetches)}
        resp = client.messages.create(model=model, max_tokens=max_tokens, system=system,
                                      messages=messages, **kwargs, **extra)
        text_parts = [b.text for b in resp.content if getattr(b, "type", "") == "text"]
        if resp.stop_reason != "pause_turn":
            break
        messages = messages + [{"role": "assistant", "content": resp.content}]
    return "\n".join(text_parts)


def parse_result(text: str) -> dict | None:
    m = re.findall(r"<result>\s*(\{.*?\})\s*</result>", text, flags=re.DOTALL)
    blob = m[-1] if m else None
    if blob is None:
        m2 = re.findall(r"\{[\s\S]*\}", text)
        blob = m2[-1] if m2 else None
    if blob is None:
        return None
    try:
        return json.loads(blob)
    except json.JSONDecodeError:
        return None


def build_prompt(market: Market, prior: list[dict], now: datetime | None = None, quant: str = "") -> str:
    now = now or datetime.now(timezone.utc)
    raw = market.raw
    prior_txt = "\n".join(f"- [{p.get('direction','?')}] {str(p.get('note',''))[:400]}" for p in prior) or "(none)"
    return f"""Current time (UTC): {now.isoformat(timespec='minutes')}

MARKET {market.address}
Question: {market.question}
Category: {raw.get('categoryLabel') or raw.get('category')}
Market odds now: YES {market.yes:.3f}
Market closes: {raw.get('closesAt')}   Evidence cutoff: {raw.get('evidenceCutoffAt')}

RESOLUTION CRITERIA:
{raw.get('resolutionCriteria', '')}

LISTED DATA SOURCES (the forecaster already has what these said when the market was priced):
{json.dumps(raw.get('dataSources', []), ensure_ascii=False)}

Facts this account ALREADY submitted on this market (do not repeat these, find a different fact; if your
fact points the other way from these, choose skip):
{prior_txt}

COMPUTED EVIDENCE (from the quant engine):
{quant or "(none for this market)"}

Find the single most valuable NEW fact now. Prefer things that changed in the last 24-48 hours, the
latest primary-record reading, or a calculation the forecaster is unlikely to have done. Then output the
<result> JSON."""


def research(cfg: Config, market: Market, prior: list[dict], quant: str = "") -> dict:
    text = _run(cfg, cfg.research_model, RESEARCH_SYSTEM, build_prompt(market, prior, quant=quant),
                cfg.max_searches, cfg.max_fetches)
    result = parse_result(text) or {"action": "skip", "reason": "could not parse model output"}
    result["_raw_tail"] = text[-1500:]
    return result


def verify(cfg: Config, draft: dict) -> dict:
    prompt = (f"NOTE:\n{draft.get('note','')}\n\nLINKS: {json.dumps(draft.get('links', []))}\n\n"
              f"CLAIMS:\n{json.dumps(draft.get('claims', []), indent=1, ensure_ascii=False)}\n\n"
              f"ATTACHMENT (claims citing ATTACHMENT must match this; it was computed by code from the raw data):\n"
              f"{draft.get('quant') or '(none)'}\n\n"
              f"Current time (UTC): {datetime.now(timezone.utc).isoformat(timespec='minutes')}")
    text = _run(cfg, cfg.verify_model, VERIFY_SYSTEM, prompt, searches=3, fetches=6, max_tokens=8000)
    return parse_result(text) or {"ok": False, "problems": ["verifier output unparseable"]}
