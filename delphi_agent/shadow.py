"""Shadow forecaster: estimate a draft's value before spending a submission on it.

Delphi pays by running its forecaster with and without the evidence. We mirror that offline:

1. Context pass (one call, with web search): build the "public picture" a news-reading forecaster
   already has for this market, and a baseline probability.
2. Matched A/B ensemble (K calls each, no tools, same context): P(YES) without the evidence (A) and
   with it (B). Same context on both arms isolates the evidence's own effect.
3. Score: the shift in log-odds, and the expected log-score gain in nats if the evidence points the
   right way (Delphi's standing yield is measured in nats). A draft that barely moves the shadow
   forecaster is likely "accepted, reward 0 (below_minimum)" and is not worth a slot.
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass

from .config import Config
from .markets import Market
from .research import _run, parse_result

FORECAST_SYSTEM = """You are a calibrated forecaster. Read the market and its resolution criteria and give your
probability that it resolves YES. Use only the information provided. Answer with one JSON object inside
<result></result>: {"p_yes": 0.0-1.0, "why": "one sentence"}"""

CONTEXT_SYSTEM = """You are summarising what a well-informed forecaster who reads mainstream news and the market's
listed data sources would already know about this market today. Search briefly. Do NOT dig into primary
records or compute anything new. Answer with one JSON object inside <result></result>:
{"context": "<=1200 characters of the public picture, dated", "p_yes": 0.0-1.0}"""


@dataclass
class ShadowScore:
    p_without: float
    p_with: float
    spread: float
    shift_logit: float
    gain_nats: float           # expected log-score gain if the evidence's direction is right
    direction_ok: bool         # the shift goes the way the draft says
    worth_it: bool
    context: str

    def summary(self) -> str:
        return (f"shadow P(YES) {self.p_without:.3f} -> {self.p_with:.3f} (logit shift {self.shift_logit:+.2f}, "
                f"~{self.gain_nats:.3f} nats, ensemble spread {self.spread:.3f}) -> {'SUBMIT' if self.worth_it else 'HOLD'}")


def logit(p: float) -> float:
    p = min(max(p, 1e-3), 1 - 1e-3)
    return math.log(p / (1 - p))


def score(p0s: list[float], p1s: list[float], direction: str, min_shift: float, context: str = "") -> ShadowScore:
    p0, p1 = statistics.fmean(p0s), statistics.fmean(p1s)
    spread = max(statistics.pstdev(p0s), statistics.pstdev(p1s)) if len(p0s) > 1 else 0.0
    shift = logit(p1) - logit(p0)
    want_up = direction == "yes"
    direction_ok = (shift > 0) == want_up and abs(shift) > 1e-9
    # log-score gain if the outcome is the one the evidence points to
    gain = (math.log(max(p1, 1e-3)) - math.log(max(p0, 1e-3))) if want_up else \
           (math.log(max(1 - p1, 1e-3)) - math.log(max(1 - p0, 1e-3)))
    # The move must clear the threshold AND be larger than the ensemble's own noise.
    worth = direction_ok and abs(p1 - p0) >= min_shift and abs(p1 - p0) > spread
    return ShadowScore(p0, p1, spread, shift, gain, direction_ok, worth, context)


def _forecast(cfg: Config, market: Market, context: str, evidence: str | None) -> float | None:
    raw = market.raw
    prompt = (f"QUESTION: {market.question}\nRESOLUTION CRITERIA:\n{raw.get('resolutionCriteria', '')}\n"
              f"Closes: {raw.get('closesAt')}\n\nWHAT IS PUBLICLY KNOWN:\n{context}\n")
    if evidence:
        prompt += f"\nNEW EVIDENCE SUBMITTED:\n{evidence}\n"
    out = parse_result(_run(cfg, cfg.verify_model, FORECAST_SYSTEM, prompt, searches=0, fetches=0, max_tokens=800,
                            tools_off=True))
    try:
        return min(max(float(out["p_yes"]), 0.0), 1.0)
    except (TypeError, KeyError, ValueError):
        return None


def evaluate(cfg: Config, market: Market, draft: dict, k: int = 3, min_shift: float = 0.03) -> ShadowScore:
    ctx_out = parse_result(_run(cfg, cfg.verify_model, CONTEXT_SYSTEM,
                                f"QUESTION: {market.question}\nCRITERIA: {market.raw.get('resolutionCriteria', '')}\n"
                                f"SOURCES: {market.raw.get('dataSources')}", searches=4, fetches=0, max_tokens=3000)) or {}
    context = str(ctx_out.get("context", ""))[:1500] or "(no public summary available)"
    evidence = draft.get("note", "")
    if draft.get("quant"):
        evidence += "\n\nATTACHED DATA SUMMARY:\n" + draft["quant"]
    p0s = [p for p in (_forecast(cfg, market, context, None) for _ in range(k)) if p is not None]
    p1s = [p for p in (_forecast(cfg, market, context, evidence) for _ in range(k)) if p is not None]
    if not p0s or not p1s:
        return ShadowScore(0.5, 0.5, 0, 0, 0, False, True, context)  # cannot tell: do not block
    return score(p0s, p1s, draft.get("direction", ""), min_shift, context)
