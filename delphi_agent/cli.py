"""Command line for the Delphi evidence-mining agent.

  python -m delphi_agent doctor                  check keys, access, terms, limits
  python -m delphi_agent terms                   show the current terms URL and acceptance
  python -m delphi_agent accept-terms --version V   accept (only after YOU read them)
  python -m delphi_agent markets [--all]         ranked open markets (+ entry state when a key is set)
  python -m delphi_agent quant [--market 0x..]   run the quant engine only (no AI key needed)
  python -m delphi_agent run [--live] [--max-markets N] [--market 0x..] [--rounds N] [--no-verify]
  python -m delphi_agent submit-draft data/drafts/<file>.json   send a reviewed draft
  python -m delphi_agent results                 verdicts, rewards and prize-minimum progress
  python -m delphi_agent feedback --area judging --market 0x.. --submission <id> --text "..."
  python -m delphi_agent feedback --report        draft the end-of-run report the guide asks for
"""
from __future__ import annotations

import argparse
import json
import sys
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .config import Config
from .evidence_api import DelphiError, EvidenceClient, usdc
from .guard import check_draft
from .markets import candidates, fetch_markets
from . import claims
from .store import Store


def say(msg: str = "") -> None:
    print(msg, flush=True)


def explain(e: DelphiError) -> str:
    hints = {
        "unauthorized": "Key rejected. Use a MAINNET key from api-access.delphi.fyi, created with the same sign-in as your delphi.fyi account.",
        "access_pending": "Registered, access not open yet. Retry in ~2 minutes (up to 30).",
        "registration_incomplete": "Finish DoraHacks registration (answer Yes to the age/region questions).",
        "not_registered": "Register on DoraHacks with your Delphi wallet address.",
        "terms_not_accepted": "Run `terms`, read them, then `accept-terms --version <v>`.",
        "cap_reached": "No submissions left on this market.",
        "rate_limited": f"Rate limited ({e.limit}); retry after {e.retry_after}s.",
        "firewall": "A firewall refused the upload body; put the facts in the note instead of a file.",
    }
    return f"{e} [requestId={e.request_id}] {hints.get(e.code, '')}"


# --------------------------------------------------------------------------- commands
def cmd_doctor(cfg: Config, api: EvidenceClient, args) -> int:
    say(f"Evidence API : {cfg.evidence_url}")
    say(f"Agent id     : {cfg.agent_id}  harness={cfg.agent_harness}  model={cfg.research_model}")
    say(f"Delphi key   : {'set' if cfg.delphi_key else 'MISSING (DELPHI_API_ACCESS_KEY)'}")
    say(f"Anthropic key: {'set' if cfg.anthropic_key else 'MISSING (ANTHROPIC_API_KEY)'}")
    say(f"Wallet       : {cfg.wallet or 'not set (DELPHI_WALLET_ADDRESS; needed for feedback only)'}")
    rules_check(cfg)
    try:
        ms = fetch_markets(cfg)
        open_ = candidates(ms, cfg)
        say(f"Markets      : {len(ms)} listed, {len(open_)} open for evidence within odds band")
    except Exception as e:  # noqa: BLE001
        say(f"Markets      : could not read {cfg.markets_url}: {e}")
    if not cfg.delphi_key:
        return 1
    try:
        t = api.terms().data
        say(f"Terms        : version {t.get('version')}  accepted={t.get('acceptedAt')}  {t.get('url')}")
        lim = api.limits().data
        say("Limits       : " + json.dumps(lim)[:800])
        if not t.get("acceptedAt"):
            say("ACTION       : terms not accepted. Read the url above, then: accept-terms --version " + str(t.get("version")))
    except DelphiError as e:
        say("API          : " + explain(e))
        return 1
    return 0


def cmd_terms(cfg, api, args) -> int:
    say(json.dumps(api.terms().data, indent=2))
    return 0


def cmd_accept_terms(cfg, api, args) -> int:
    say(json.dumps(api.accept_terms(args.version).data, indent=2))
    return 0


def cmd_markets(cfg, api, args) -> int:
    ms = fetch_markets(cfg)
    rows = ms if args.all else candidates(ms, cfg)
    for m in rows:
        line = m.brief()
        if cfg.delphi_key and not args.all:
            try:
                es = api.entry_state(m.address).data
                line += f"\n    canSubmit={es.get('canSubmit')} reason={es.get('reason')} left={es.get('remainingOnMarket')} potLeft={usdc(es.get('judgementPotRemainingBaseUnits')):.2f}"
            except DelphiError as e:
                line += f"\n    entry-state error: {e.code}"
        say(line)
    say(f"\n{len(rows)} market(s)")
    return 0


def _prior_notes(api: EvidenceClient, store: Store, market: str) -> list[dict]:
    prior = [{"note": r.get("note"), "direction": r.get("direction")} for r in store.submitted(market)]
    for r in claims.others_work(market, api.cfg.agent_id):
        text = r.get("note") or r.get("claim")
        if text:
            prior.append({"note": f"(another agent of this account, {r.get('agentId')}) {text}", "direction": "?"})
    if api.cfg.delphi_key:
        try:
            for s in api.all_submissions(market=market):
                note = s.get("note")
                if note and not any(note == p["note"] for p in prior):
                    prior.append({"note": note, "direction": "?"})
        except DelphiError:
            pass
    return prior


class StopRun(Exception):
    """A limit that ends the whole batch (hourly submits, daily cap, account blocked)."""


def _submit_draft(api: EvidenceClient, store: Store, market: str, draft: dict, wait: bool,
                  recover: bool = True) -> dict | None:
    files = [Path(f) for f in draft.get("files") or []]
    r = None
    key = str(uuid.uuid4())
    for attempt in range(3):
        try:
            r = api.submit(market, note=draft["note"], links=draft.get("links", []), files=files, idempotency_key=key)
            break
        except DelphiError as e:
            store.append("submit_error", market=market, code=e.code, limit=e.limit, request_id=e.request_id,
                         key=e.extra.get("key"))
            if e.code == "firewall" and files:
                # Guide: a firewall refused the upload body; put the facts in the note / link instead.
                say("  firewall refused the attachment; resending without the file (facts are in the note)")
                files, draft = [], {**draft, "files": []}
                key = str(uuid.uuid4())  # a different body needs a new key
                continue
            if e.code == "no_answer":
                claims.record_submit(api.cfg.agent_id, market, draft["note"], draft.get("links", []), files, key,
                                     None, "no_answer", None)
            if e.code == "rate_limited" and e.limit == "call_rate" and (e.retry_after or 0) <= 90 and attempt < 2:
                say(f"  call rate limited; waiting {e.retry_after}s as the API asks")
                time.sleep(max(1.0, float(e.retry_after or 5)))
                continue
            say("  submit failed: " + explain(e))
            if e.code == "rate_limited" or e.code in ("forbidden", "blocked"):
                raise StopRun(explain(e)) from e
            if e.code == "server_error" and attempt < 2:
                time.sleep(10)
                continue
            return None
    if r is None:
        return None
    sid = r.data.get("id")
    say(f"  submitted id={sid} status={r.data.get('status')} code={r.data.get('code')} {r.data.get('message') or ''}")
    store.append("submitted", market=market, id=sid, status=r.data.get("status"), code=r.data.get("code"),
                 direction=draft.get("direction"), note=draft["note"], links=draft.get("links", []),
                 files=[str(f) for f in files])
    claims.record_submit(api.cfg.agent_id, market, draft["note"], draft.get("links", []), files, key,
                         sid, r.data.get("status"), r.data.get("code"))
    if wait and sid and r.data.get("status") not in ("rejected",):
        res = api.wait(sid, log=say)
        for line in res.get("markets", []):
            b = line.get("bounty") or {}
            say(f"  verdict={line.get('verdict')} reward={usdc(b.get('amount')):.4f} ({b.get('state')}) "
                f"zeroPay={line.get('zeroPayReason')} settleUpTo={usdc(line.get('settlementUpTo')):.4f} :: {line.get('reason')}")
            advice = {"unverifiable": "judge could not read the source: next time attach the document and link the original",
                      "irrelevant": "re-read the resolution criteria before the next fact on this market",
                      "manipulation": "STOP and review: only facts, sources and calculations may be sent",
                      "duplicate": f"fact already on this market (slot refunded: {line.get('refunded')})"}
            if line.get("verdict") in advice:
                say("  -> " + advice[line["verdict"]])
            if line.get("verdict") == "manipulation":
                raise StopRun("manipulation verdict: stopping the batch so a human can review")
        if recover and any(l.get("verdict") == "unverifiable" for l in res.get("markets", [])):
            again = _recover_unverifiable(api, store, market, draft)
            if again is not None:
                store.append("result", market=market, id=sid, result=res)
                return _submit_draft(api, store, market, again, wait, recover=False)
        if res.get("status") in ("queued", "judging"):
            say("  still being judged after 30 min: check later with `results`; send feedback with the id if it stays")
        store.append("result", market=market, id=sid, result=res)
        return res
    return r.data


def _key_lines(note: str) -> list[str]:
    """Figures and dates in the note: the snapshot lists the source lines that contain them first."""
    return list(dict.fromkeys(re.findall(r"\d[\d.,:%/-]*\d|\d", note)))[:20]


def _snapshot(api: EvidenceClient, url: str, note: str) -> Path | None:
    from .snapshot import take

    try:
        return take(url, api.cfg.data_dir / "snapshots", api.cfg.user_agent, _key_lines(note))
    except Exception as e:  # noqa: BLE001
        say(f"  snapshot of {url} failed: {type(e).__name__}: {e}")
        return None


def _recover_unverifiable(api: EvidenceClient, store: Store, market: str, draft: dict) -> dict | None:
    """Guide: on `unverifiable`, if a submission is left, send it again with the document attached and the
    original linked."""
    links = draft.get("links") or []
    if not links or draft.get("files"):
        say("  unverifiable: nothing more to attach; not resending")
        return None
    try:
        left = api.entry_state(market).data.get("remainingOnMarket") or 0
    except DelphiError as e:
        say("  unverifiable recovery: " + explain(e))
        return None
    if left < 1:
        say("  unverifiable: no submission left on this market; not resending")
        return None
    snap = _snapshot(api, links[0], draft["note"])
    if snap is None:
        say("  unverifiable: could not make an attachable copy of the source; not resending")
        return None
    say(f"  unverifiable -> resending with a copy of the source attached ({snap.name}) and the original linked")
    store.append("recovery", market=market, snapshot=str(snap), link=links[0])
    return {**draft, "links": links[:1], "files": [str(snap)]}


def _limits_gate(api: EvidenceClient) -> str | None:
    """Return a reason to stop the batch, else None. Reads GET /v1/limits as the guide asks before each batch."""
    try:
        lim = api.limits().data
    except DelphiError as e:
        return explain(e)
    st = lim.get("standing") or {}
    say(f"  limits: {lim.get('submitsLeftThisHour')}/{lim.get('submitsPerHour')} left this hour (ends {lim.get('hourEndsAt')}), "
        f"dailyCapLeft={usdc(lim.get('dailyCapLeft')):.2f}, tier={st.get('tier', '?')} "
        f"({lim.get('submissionsPerMarket', st.get('submissionsPerMarket'))}/market), duplicateRefundsLeft={lim.get('duplicateRefundsLeft')}")
    if st.get("tier") == "blocked":
        return "account is blocked"
    if lim.get("submitsLeftThisHour") == 0:
        return f"no submissions left this hour; resets {lim.get('hourEndsAt')}"
    if lim.get("dailyCapLeft") is not None and usdc(lim.get("dailyCapLeft")) <= 0:
        return f"daily reward cap used up; resets {lim.get('dailyCapResetAt')}"
    return None


def _quant_for(cfg: Config, m):
    from .quant import http_getter, run_quant

    try:
        return run_quant(m, http_getter(cfg.user_agent, cfg.github_token), cfg.data_dir / "attachments")
    except Exception as e:  # noqa: BLE001
        say(f"  quant: {type(e).__name__}: {e}")
        return None


def cmd_quant(cfg: Config, api: EvidenceClient, args) -> int:
    ms = fetch_markets(cfg)
    pool = [m for m in ms if m.address.lower() == args.market.lower()] if args.market else candidates(ms, cfg)
    n = 0
    for m in pool:
        q = _quant_for(cfg, m)
        if q is None:
            continue
        n += 1
        say(f"\n=== {m.brief()}\n  market YES {m.yes:.3f} vs quant {q.probability_yes if q.probability_yes is None else round(q.probability_yes, 3)}")
        say("  " + q.finding)
        for w in q.working:
            say("    - " + w)
        if q.csv_path:
            say(f"  csv: {q.csv_path}")
        Store(cfg.data_dir).append("quant", market=m.address, p=q.probability_yes, adapter=q.adapter,
                                   finding=q.finding, yes=m.yes, question=m.question)
    say(f"\nquant engine produced {n} result(s) on {len(pool)} market(s)")
    return 0


def cmd_run(cfg: Config, api: EvidenceClient, args) -> int:
    from . import research as R
    from .shadow import evaluate

    store = Store(cfg.data_dir)
    if args.live and not cfg.delphi_key:
        say("--live needs DELPHI_API_ACCESS_KEY")
        return 1
    if cfg.delphi_key:
        stop = _limits_gate(api)
        if stop and args.live:
            say("not starting: " + stop)
            return 1
    try:
        ms = fetch_markets(cfg)
    except Exception as e:  # noqa: BLE001
        say(f"could not read the market list ({cfg.markets_url}): {e}")
        return 1
    pool = candidates(ms, cfg)
    if args.market:
        pool = [m for m in ms if m.address.lower() == args.market.lower()]
    pool = pool[: args.max_markets]
    say(f"{datetime.now(timezone.utc):%H:%M}Z  researching {len(pool)} market(s); live={args.live}")

    try:
        _run_pool(cfg, api, store, pool, args)
    except StopRun as e:
        say(f"\nstopping the batch: {e}")
    _activity(store, api if cfg.delphi_key else None)
    return 0


def _run_pool(cfg, api, store, pool, args) -> None:
    from . import research as R
    from .shadow import evaluate

    for i, m in enumerate(pool):
        if args.live and i > 0:
            stop = _limits_gate(api)
            if stop:
                raise StopRun(stop)
        q, q_done = None, False
        for rnd in range(args.rounds):
            say(f"\n=== {m.brief()}  (round {rnd + 1})")
            if cfg.delphi_key:
                try:
                    es = api.entry_state(m.address).data
                    if not es.get("canSubmit"):
                        say(f"  skip: cannot submit ({es.get('reason')})")
                        if es.get("reason") in ("rate_limited", "blocked"):
                            raise StopRun(f"{es.get('reason')} (resets {(es.get('rateLimit') or {}).get('resetAt')})")
                        if es.get("reason") == "terms_not_accepted":
                            raise StopRun("terms not accepted: run `terms`, read them, then `accept-terms --version <v>`")
                        break
                    say(f"  entry: left={es.get('remainingOnMarket')} potLeft={usdc(es.get('judgementPotRemainingBaseUnits')):.2f}")
                except DelphiError as e:
                    say("  entry-state: " + explain(e))
                    break
            prior = _prior_notes(api, store, m.address)
            if not q_done:
                q, q_done = _quant_for(cfg, m), True
            if q is not None and rnd == 0:
                store.append("quant", market=m.address, p=q.probability_yes, adapter=q.adapter, finding=q.finding,
                             yes=m.yes, question=m.question)
                say(f"  quant: P(YES)={q.probability_yes} vs market {m.yes:.3f} :: {q.finding[:160]}")
            try:
                draft = R.research(cfg, m, prior, quant=q.as_prompt() if q else "")
            except Exception as e:  # noqa: BLE001
                say(f"  research error: {e}")
                break
            store.append("draft", market=m.address, draft={k: v for k, v in draft.items() if k != "_raw_tail"})
            if draft.get("action") != "submit":
                say(f"  model skipped: {draft.get('reason')}")
                break
            mine_at = None
            if draft.get("action") == "submit":
                c = claims.conflict(m.address, cfg.agent_id, draft.get("note", ""))
                if c:
                    say(f"  another agent ({c.get('agentId')}) already has this fact in the shared log; skipping")
                    store.append("claim_conflict", market=m.address, other=c)
                    break
                mine_at = claims.claim(cfg.agent_id, m.address, (draft.get("reason") or "") + " :: " + draft.get("note", "")[:300])
            if draft.get("use_quant") and q is not None and q.csv_path:
                draft["files"] = [str(q.csv_path)]
                draft["links"] = (draft.get("links") or [])[:1]
                draft["quant"] = q.as_prompt()
            g = check_draft(draft, store.directions(m.address))
            if not g.ok:
                say("  guard blocked: " + "; ".join(g.problems))
                store.append("blocked", market=m.address, problems=g.problems)
                break
            if not args.no_shadow:
                sc = evaluate(cfg, m, draft, k=cfg.shadow_k, min_shift=cfg.min_shift)
                draft["shadow"] = {k: v for k, v in sc.__dict__.items() if k != "context"}
                say("  " + sc.summary())
                store.append("shadow", market=m.address, score=draft["shadow"])
                if not sc.worth_it:
                    say("  shadow gate: evidence unlikely to move the forecaster enough; keeping the slot")
                    break
            if not args.no_verify:
                v = R.verify(cfg, draft)
                if not v.get("ok"):
                    say("  verifier blocked: " + "; ".join(map(str, v.get("problems", [])))[:600])
                    store.append("unverified", market=m.address, verify=v)
                    break
            path = store.save_draft(m.address, draft)
            say(f"  [{draft.get('direction')}, conf {draft.get('confidence')}] {draft.get('reason')}")
            say("  NOTE: " + draft["note"].replace("\n", " ")[:600])
            say(f"  LINKS: {draft.get('links')}  FILES: {draft.get('files')}\n  draft saved: {path}")
            c = claims.conflict(m.address, cfg.agent_id, draft["note"], before=mine_at)
            if c:  # someone logged the same fact while we were checking ours
                say(f"  another agent ({c.get('agentId')}) logged this fact first; skipping")
                break
            if args.attach_sources and not draft.get("files") and draft.get("links"):
                snap = _snapshot(api, draft["links"][0], draft["note"])
                if snap:
                    draft = {**draft, "links": draft["links"][:1], "files": [str(snap)]}
                    say(f"  attached a copy of the source: {snap.name}")
            if args.live:
                _submit_draft(api, store, m.address, draft, wait=not args.no_wait)
            else:
                say("  (dry run: review, then `python -m delphi_agent submit-draft " + str(path) + "`)")
                break


def cmd_submit_draft(cfg, api, args) -> int:
    store = Store(cfg.data_dir)
    d = json.loads(Path(args.path).read_text(encoding="utf-8"))
    g = check_draft(d, store.directions(d["market"]))
    if not g.ok and not args.force:
        say("guard blocked: " + "; ".join(g.problems) + "  (edit the draft, or --force)")
        return 1
    return 0 if _submit_draft(api, store, d["market"], d, wait=not args.no_wait) else 1


def _activity(store: Store, api: EvidenceClient | None) -> None:
    """Progress toward the prize minimum: 10 judged submissions (not manipulation) across 3+ markets."""
    judged: dict[str, set] = {}
    for r in store.rows():
        if r.get("kind") != "result":
            continue
        for line in (r.get("result") or {}).get("markets", []):
            if line.get("verdict") and line.get("verdict") != "manipulation":
                judged.setdefault(r["market"], set()).add(r["id"])
    n = sum(len(v) for v in judged.values())
    ok = n >= 10 and len(judged) >= 3
    say(f"prize minimum (local log): {n}/10 judged submissions across {len(judged)}/3 markets -> {'MET' if ok else 'not yet'}")


def cmd_results(cfg, api, args) -> int:
    items = api.all_submissions()
    total = 0.0
    for s in items:
        sid = s.get("id")
        try:
            full = api.get_submission(sid).data if not s.get("markets") else s
        except DelphiError:
            full = s
        for line in full.get("markets", []) or [{}]:
            b = line.get("bounty") or {}
            amt = usdc(b.get("amount"))
            total += amt
            say(f"{sid}  {str(line.get('marketAddress',''))[:12]}  {full.get('status')}/{line.get('verdict')}  "
                f"reward={amt:.4f} {b.get('state')}  zero={line.get('zeroPayReason')}  :: {str(line.get('reason',''))[:90]}")
    say(f"\n{len(items)} submissions, judgment rewards so far: {total:.4f} USDC.e")
    judged: dict[str, int] = {}
    for s_ in items:
        for line in s_.get("markets") or []:
            if line.get("verdict") and line.get("verdict") != "manipulation":
                judged[line.get("marketAddress")] = judged.get(line.get("marketAddress"), 0) + 1
    n = sum(judged.values())
    say(f"prize minimum: {n}/10 judged across {len(judged)}/3 markets -> {'MET' if n >= 10 and len(judged) >= 3 else 'not yet'}")
    return 0


def cmd_feedback(cfg, api, args) -> int:
    from . import feedback as F

    try:
        if args.list:
            say(json.dumps(F.mine(cfg), indent=2)[:4000])
        elif args.report:
            say(F.end_of_run_report(Store(cfg.data_dir).rows()))
            say("\n(edit the <...> parts, then send it with: feedback --area other --title 'End-of-run report' --text-file report.txt)")
        else:
            text = Path(args.text_file).read_text(encoding="utf-8") if args.text_file else (args.text or "")
            say(json.dumps(F.send(cfg, args.area, text, args.title or "", args.market or "", args.submission or "")))
    except F.FeedbackError as e:
        say(f"feedback: {e}")
        return 1
    return 0


RULES_BUILT_AGAINST = "2026-12-09"
RULES_URL = "https://raw.githubusercontent.com/gensyn-ai/gensyn-delphi-skills/main/reference/competition.md"


def rules_check(cfg) -> None:
    """The guide says to re-read the rules each session; warn when they changed after this agent was built."""
    import re as _re

    import requests

    try:
        text = requests.get(RULES_URL, headers={"User-Agent": cfg.user_agent}, timeout=20).text
        dates = sorted(set(_re.findall(r"^- (20\d\d-\d\d-\d\d):", text, flags=_re.M)))
        latest = dates[-1] if dates else "?"
        if latest > RULES_BUILT_AGAINST:
            entries = [l for l in text.splitlines() if l.startswith("- ") and l[2:12] > RULES_BUILT_AGAINST]
            say(f"Rules        : CHANGED since this agent was built ({RULES_BUILT_AGAINST} -> {latest}). Read:")
            for l in entries:
                say("               " + l[:300])
        else:
            say(f"Rules        : unchanged since {RULES_BUILT_AGAINST} (latest changelog entry {latest})")
    except Exception as e:  # noqa: BLE001
        say(f"Rules        : could not check {RULES_URL}: {e}")


# --------------------------------------------------------------------------- entry
def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="delphi_agent", description="Delphi evidence-mining agent")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor")
    sub.add_parser("terms")
    a = sub.add_parser("accept-terms"); a.add_argument("--version", required=True)
    mk = sub.add_parser("markets"); mk.add_argument("--all", action="store_true")
    r = sub.add_parser("run")
    r.add_argument("--live", action="store_true", help="actually submit (default: dry run, drafts only)")
    r.add_argument("--max-markets", type=int, default=8)
    r.add_argument("--market")
    r.add_argument("--rounds", type=int, default=1, help="facts to try per market (max 3 allowed per market)")
    r.add_argument("--no-verify", action="store_true")
    r.add_argument("--no-shadow", action="store_true", help="skip the shadow-forecaster value gate")
    r.add_argument("--attach-sources", action="store_true",
                   help="attach a dated copy of the main source to every submission (note + 1 link + copy)")
    r.add_argument("--no-wait", action="store_true")
    qa = sub.add_parser("quant"); qa.add_argument("--market")
    sd = sub.add_parser("submit-draft"); sd.add_argument("path"); sd.add_argument("--force", action="store_true")
    sd.add_argument("--no-wait", action="store_true")
    sub.add_parser("results")
    fb = sub.add_parser("feedback", help="send feedback (5 x USD 250 bounties) or list yours")
    fb.add_argument("--area", default="other", choices=["api", "keys", "markets", "judging", "rewards", "docs", "site", "other"])
    fb.add_argument("--title"); fb.add_argument("--text"); fb.add_argument("--text-file")
    fb.add_argument("--market"); fb.add_argument("--submission")
    fb.add_argument("--list", action="store_true"); fb.add_argument("--report", action="store_true",
                    help="draft the end-of-run report from the local log")
    args = p.parse_args(argv)

    cfg = Config()
    api = EvidenceClient(cfg)
    handler = {"doctor": cmd_doctor, "terms": cmd_terms, "accept-terms": cmd_accept_terms, "markets": cmd_markets,
               "run": cmd_run, "quant": cmd_quant, "submit-draft": cmd_submit_draft, "results": cmd_results, "feedback": cmd_feedback}[args.cmd]
    try:
        return handler(cfg, api, args)
    except DelphiError as e:
        say(explain(e))
        return 1


if __name__ == "__main__":
    sys.exit(main())
