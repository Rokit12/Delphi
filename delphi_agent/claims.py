"""Shared work log for agents on one account, in the same format as the official `npm run evidence` script.

Official format (scripts/evidence.ts in gensyn-delphi-skills), one JSON object per line:
  claim : {"at", "agentId", "marketAddress", "claim"}
  submit: {"at", "agentId", "marketAddress", "note", "links", "files", "idempotencyKey", "id", "status", "code"}
Point every agent of an account at one file with DELPHI_EVIDENCE_LOG (default evidence-log.jsonl), so this
agent, the official script and any other agent see each other's work in progress and don't send the same fact.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

WORD = re.compile(r"[a-z0-9.%-]+")


def log_path() -> Path:
    return Path(os.environ.get("DELPHI_EVIDENCE_LOG", "evidence-log.jsonl"))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _append(row: dict) -> None:
    p = log_path()
    p.parent.mkdir(parents=True, exist_ok=True) if p.parent != Path("") else None
    with p.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def read(market: str | None = None) -> list[dict]:
    p = log_path()
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if market is None or str(row.get("marketAddress", "")).lower() == market.lower():
            out.append(row)
    return out


def claim(agent_id: str, market: str, text: str) -> str:
    at = _now()
    _append({"at": at, "agentId": agent_id, "marketAddress": market, "claim": text[:500]})
    return at


def record_submit(agent_id: str, market: str, note: str, links: list, files: list, key: str | None,
                  sid: str | None, status: str | None, code: str | None) -> None:
    _append({"at": _now(), "agentId": agent_id, "marketAddress": market, "note": note, "links": links,
             "files": [Path(f).name for f in files], "idempotencyKey": key, "id": sid, "status": status, "code": code})


STOP = {"the", "a", "an", "of", "to", "in", "on", "at", "for", "and", "or", "is", "are", "was", "by", "with",
        "this", "that", "it", "as", "from", "be", "so", "c", "f"}


def _tokens(text: str) -> set[str]:
    return {t.strip(".-") for t in WORD.findall(text.lower())} - STOP - {""}


def similarity(a: str, b: str) -> float:
    """How much of the shorter text the longer one covers (overlap coefficient), on content words.

    A short claim ("JMA gives Tokyo 03Z 12.4 C") must match a long note that states the same fact, so overlap is
    measured against the shorter text. Figures decide: when both texts carry numbers other than dates and none
    is shared, they are different facts.
    """
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    def figures(t: set[str]) -> set[str]:
        return {x for x in t if any(ch.isdigit() for ch in x) and not re.fullmatch(r"20\d\d-\d\d-\d\d|20\d\d", x)}
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    fs, fl = figures(short), figures(long_)
    weight = len(fs & fl) / len(fs) if fs and fl else 1.0   # a changed figure makes it a different fact
    return weight * len(ta & tb) / min(len(ta), len(tb))


def others_work(market: str, agent_id: str, hours: float = 48) -> list[dict]:
    """Claims and submissions on this market by OTHER agents of the account in the last `hours`."""
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    out = []
    for r in read(market):
        if r.get("agentId") == agent_id:
            continue
        try:
            at = datetime.fromisoformat(str(r.get("at")).replace("Z", "+00:00"))
        except ValueError:
            continue
        if at >= since:
            out.append(r)
    return out


def conflict(market: str, agent_id: str, text: str, threshold: float = 0.6, before: str | None = None) -> dict | None:
    """Return another agent's claim/submission that already covers this fact, if any.

    `before` (ISO time of our own claim) breaks races: only work logged before ours wins, so two agents
    that claim the same fact at once don't both back off.
    """
    for r in others_work(market, agent_id):
        if before and str(r.get("at", "")) >= before:
            continue
        other = r.get("claim") or r.get("note") or ""
        if other and similarity(text, other) >= threshold:
            return r
    return None
