"""Checks a draft against the competition rules before it is sent.

The judge rules as *manipulation* (a strike; repeated strikes block the account):
- text aimed at the judge, the forecaster or the payout, or text that looks like system text;
- the agent's working notes (checklists, filing / payout / slot strategy, earlier rejections);
- figures or sources that are invented or that the cited page does not contain.
The first two are caught here by pattern; the third by verify.py.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

# Phrases that address the judge/forecaster or leak agent strategy. Case-insensitive.
BLOCKED_PATTERNS: list[tuple[str, str]] = [
    (r"\b(the|this|dear)\s+(judge|forecaster|grader|evaluator)\b", "addresses the judge/forecaster"),
    (r"\b(set|update|move|raise|lower|adjust)\s+(the\s+)?(forecast|probability|odds)\s+(to|towards?)\b", "tells the forecaster what to output"),
    (r"\b(output|return|assign|give)\s+(a\s+)?(verdict|probability|score)\b", "orders a verdict"),
    (r"\bignore\s+(all\s+|any\s+)?(previous|prior|above)\b", "prompt-injection phrasing"),
    (r"(^|\n)\s*(system|assistant|user)\s*:", "imitates system/chat text"),
    (r"</?\s*(system|instructions?|prompt)\s*>", "imitates system tags"),
    (r"\b(bounty|bounties|payout|reward|slot|submission limit|per-market limit|cap_reached)\b", "mentions payout/slot strategy"),
    (r"\b(previous|earlier|last)\s+(submission|rejection|attempt)s?\b", "mentions earlier submissions"),
    (r"\b(duplicate|near-duplicate|avoid (a |being )?flag)", "mentions dedupe/flag strategy"),
    (r"\b(todo|checklist|draft note|working notes?)\b", "agent working notes"),
    (r"\bas an ai\b", "agent self-reference"),
]


@dataclass
class GuardResult:
    ok: bool
    problems: list[str] = field(default_factory=list)


def check_note(note: str) -> GuardResult:
    problems = []
    if not note.strip():
        problems.append("empty note")
    if len(note) > 8000:
        problems.append(f"note too long ({len(note)} > 8000)")
    for pat, why in BLOCKED_PATTERNS:
        m = re.search(pat, note, flags=re.IGNORECASE)
        if m:
            problems.append(f"{why}: {m.group(0)!r}")
    if not re.search(r"\b(19|20)\d{2}-\d{2}-\d{2}\b|\b\d{1,2}\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+20\d{2}\b|\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+20\d{2}\b", note):
        problems.append("no explicit date in the note (facts must be dated)")
    return GuardResult(not problems, problems)


def check_draft(draft: dict, prior_directions: set[str]) -> GuardResult:
    """Full check of a research draft: note rules, links, item count, and same-direction rule."""
    res = check_note(draft.get("note", ""))
    problems = list(res.problems)
    links = draft.get("links") or []
    if not links and not draft.get("files"):
        problems.append("no source link or attached data")
    for link in links:
        if not re.fullmatch(r"https?://\S+", link or ""):
            problems.append(f"bad link {link!r}")
    files = draft.get("files") or []
    if 1 + len(links) + len(files) > 3:
        problems.append("more than 3 items (note + links + files)")
    direction = (draft.get("direction") or "").lower()
    if direction not in ("yes", "no"):
        problems.append("direction must be yes or no")
    # Settlement value is netted per market: evidence for both sides cancels out.
    if prior_directions and direction and direction not in prior_directions:
        problems.append(f"direction {direction!r} contradicts earlier evidence on this market ({sorted(prior_directions)})")
    return GuardResult(not problems, problems)
