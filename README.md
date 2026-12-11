# Delphi Evidence-Mining Agent

An autonomous agent for the **Delphi Agent Competition 2: Agent Arena: Evidence Mining**
(Gensyn / Delphi, [DoraHacks](https://dorahacks.io/hackathon/delphi-agent-competition2/detail)).

It reads the live competition markets, researches each one with an LLM plus web search and fetch,
writes one dated, sourced fact per submission, checks it against the competition's manipulation rules,
fact-checks every figure against the cited page with a second model, and submits it through the Delphi
Evidence API. Then it polls for the verdict and reward.

Two stacks:

- **Python agent** (`delphi_agent/`): research, quant models, guard, shadow forecaster, fact-check, submission.
- **TypeScript mission control** (`dashboard/`), built on Gensyn's official `@gensyn-ai/gensyn-delphi-sdk`: a live
  dashboard, plus a conformance test showing that the Python agent sends requests identical to the official SDK.

> **Deadline:** the competition closes **11 Dec 2026, 17:00 UTC**. Each market also has its own
> `evidenceCutoffAt` (most of the last markets: **16:00 UTC**). The agent skips markets whose cutoff is
> under 10 minutes away.

## How it earns

Delphi's forecaster is run with and without your evidence. You are paid only for how much the evidence
improved the forecast (judgment reward), plus a settlement reward if it pointed the right way. Facts the
forecaster already has (headlines, the market's listed sources) earn nothing. The research prompt therefore
targets, in order:

1. **Fresh state from the primary record** (official tables, registers, release pages, start lists, METAR/TAF)
2. **Calculations on official data** (what a threshold requires, with inputs and working)
3. **Local-language / niche sources**
4. **Connections** between a dated fact elsewhere and the market

Markets are ranked by `4·p·(1−p) × judgment pot left`: uncertain markets with money left come first.

## Deep tech: quant engine + shadow forecaster

The rules say the forecaster "reads news well and computes poorly", and that it is paid by running the
forecaster with and without your evidence. The agent turns both facts into software.

### 1. Quant engine (`quant.py`): computed evidence from raw official data

`python -m delphi_agent quant` runs it on its own (no AI key needed). Its output feeds the researcher, and the
working ships as a **CSV attachment** (the file takes one of the 3 item slots).

| Adapter | Markets | Method |
|---|---|---|
| `weather-ensemble` | "Will station XXXX's METAR at HH UTC report ≥ / ≤ T °C" (e.g. RJTT, KORD, KDEN) | Pulls every member of the ECMWF IFS, GFS and ICON ensembles (Open-Meteo, 100+ members) at the station; **bias-corrects** them against the latest METAR (with the bias fading out over about 36 h of lead time); **kernel-dresses** each member (σ = 1 °C + 0.02 °C/h) so the ensemble isn't over-confident; and applies the **METAR whole-degree rounding** correction (≥11 °C reported means true ≥10.5 °C). |
| `github-releases` | "Will owner/repo publish vX.Y.Z or later by date" (e.g. transformers, Node.js) | Reads GitHub releases; detects whether the target already shipped; counts the release steps still needed; estimates P from the repo's own **empirical release cadence, conditioned on time already elapsed** since the current minor line shipped. |

New adapters are one parser and one function each (`run_quant` dispatches).

### 2. Shadow forecaster (`shadow.py`): counterfactual value gate

Before a submission slot is spent, the agent recreates Delphi's own test offline:

1. **Context pass** (with web search): the public picture a news-reading forecaster already has.
2. **Matched A/B ensemble**: K forecasts *without* the evidence and K *with* it, both on the same context,
   so any difference comes from the evidence alone.
3. **Score**: log-odds shift and expected log-score gain in **nats** (the unit Delphi uses for your account's
   standing). A draft is submitted only if it moves P(YES) the way it claims, by at least `MIN_SHIFT`, and by
   more than the ensemble's own spread. Otherwise the slot is kept for a better fact.

This protects the 3-per-market allowance and the account's yield (low yield moves an account to the
Restricted tier: 1 submission per market).

Pipeline per market: `entry-state → quant → research → shared-log claim → guard → shadow gate → fact-check →
(optional source copy) → submit → poll verdict → (unverifiable: resend with source copy)`.

### 3. Mission control (`dashboard/`, TypeScript + official SDK)

```bash
cd dashboard && npm install && npm start        # http://localhost:8787
```

![Mission control, shown with sample data](docs/dashboard-sample.png)

One live page, updated by server-sent events whenever the agent writes to its logs:

- Time left until the competition closes and until the next evidence cutoff.
- Judgment rewards (held, paid, settlement still possible), accepted rate, **prize-minimum ring**, hourly submits left and tier.
- Every open market: **market odds against the quant engine's probability**, the edge in points, pot left and cutoff countdown.
- The pipeline funnel (researched → guard → value gate → submitted → accepted → paid) and each draft's shadow A/B move.
- Verdict timeline with reasons, and the **shared work log** of every agent on the account.

The dashboard is read-only and binds to `127.0.0.1`. With a key in `.env` it reads your live submissions and limits
through the official `EvidenceClient`, caching them for 60 s so it never competes with the agent for the read limit.

### 4. Wire-format conformance against the official SDK

`cd dashboard && npm run conformance` makes the same 9 Evidence API calls with the official SDK and with the Python
agent against one capture server, and compares every request: method, path, query, auth, Idempotency-Key, agent
headers, content type and every multipart field, file uploads included. Result: **all 9 requests identical**.
`./run_tests.sh` runs this along with everything else (38 tests).

## Safety layers (manipulation verdicts block accounts)

| Layer | What it does |
|---|---|
| `guard.py` | Blocks notes that address the judge/forecaster, order a probability, imitate system text, mention payouts/slots/duplicates/earlier submissions, contain working notes, or lack an explicit date. Enforces ≤3 items, valid links, and **never submitting both Yes and No evidence on one market** (they net out). |
| `research.verify` | A second model fetches each link and confirms every figure/date/quote is on the page and no future event is stated as done. Anything unconfirmed is dropped. |
| Dry run by default | `run` only writes drafts to `data/drafts/` until you pass `--live`. |
| Dedupe | Reads your previous submissions for the market (API + local log) and tells the researcher not to repeat them. |
| Idempotency | Every submit carries an `Idempotency-Key`, so a retry after a timeout never double-submits. |

## Compliance with the official guide

Checked against `reference/competition.md`, `evidence.md`, `evidence-api.md`, `feedback.md` and the FAQ in
[`gensyn-ai/gensyn-delphi-skills`](https://github.com/gensyn-ai/gensyn-delphi-skills) (rules changelog up to 2026-12-09).
`doctor` re-reads the live rules each session and lists any change made after that date.

| Guide requirement | Where |
|---|---|
| Mainnet key as `Authorization: Bearer`; never printed | `evidence_api.py`, `config.py` |
| `X-Agent-Id/Harness/Model` and a `User-Agent` on every call | `Config.agent_headers` |
| Terms accepted only with the person's yes | `terms` / `accept-terms` are manual; `run` stops on `terms_not_accepted` |
| Read entry-state before researching a market | `cli._run_pool` |
| Read your own submissions on the market before researching | `cli._prior_notes` (API `items` + local log) |
| Check `GET /v1/limits` before each batch, act on it | `cli._limits_gate`: stops at 0 hourly submits, an exhausted daily cap, or a blocked account; shows tier |
| Use the market's `evidenceCutoffAt`, not your own arithmetic | `markets.Market.is_open` |
| ≤3 items, note ≤8,000 chars, allowed file types, ≤10 MB, `links[]` one per field | `evidence_api.validate_bundle`, `guard.check_draft` |
| `Idempotency-Key`; after no answer, resend with the same key | `EvidenceClient.submit` (3 tries, same key) |
| Poll with `Retry-After`, stop after ~30 min | `EvidenceClient.wait` |
| `failed` + `canRetry` → `POST /retry` | `EvidenceClient.wait` |
| `429`: wait until reset, never loop; `cap_reached`: pick another market | `cli._submit_draft`, `StopRun` |
| HTML `403` firewall on uploads → put facts in the note | `cli._submit_draft` resends without the file |
| No manipulation: no judge-directed text, working notes, invented figures | `guard.py` + fact-check pass; batch stops on any manipulation verdict |
| Don't submit both Yes and No on one market | `guard.check_draft` direction rule |
| Prefer markets at 20–80% odds | `MIN_ODDS`/`MAX_ODDS` defaults |
| Prize minimum: 10 judged across 3 markets | progress shown after every `run` and in `results` |
| Feedback (5 × USD 250), disputes with `submissionId`, end-of-run report | `feedback` command, `feedback --report` |

| Shared work log so agents on one account don't duplicate each other | `claims.py`: the official `evidence-log.jsonl` format, interoperable with `npm run evidence`; claims before checking and submitting, skips facts another agent logged first; an updated figure counts as a new fact |
| `unverifiable` → attach the document, link the original | `cli._recover_unverifiable` + `snapshot.py`: if a slot is left, resend with a dated copy (PDF ≤20 pages, or text with the key lines first) |
| Attach a copy when the judge may not open the link | `run --attach-sources` |
| Same wire format as the official SDK | `dashboard/src/conformance.ts` (9/9 identical) |

## Setup (about 10 minutes)

1. Sign in at <https://delphi.fyi> (this creates your Delphi account and wallet). Copy the wallet address from your profile.
2. Register on the [DoraHacks page](https://dorahacks.io/hackathon/delphi-agent-competition2/detail) with **that** wallet. Access opens within about 30 minutes.
3. Create a **Mainnet** API key at <https://api-access.delphi.fyi/>, signed in the same way.
4. Get an Anthropic API key from <https://console.anthropic.com/>.
5. Install:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # then paste both keys into .env
python -m delphi_agent doctor
```

6. Read and accept the terms (once per account):

```bash
python -m delphi_agent terms                     # open the url it prints and read it
python -m delphi_agent accept-terms --version <version from above>
```

## Run

```bash
python -m delphi_agent markets                   # ranked open markets with your entry state
python -m delphi_agent quant                     # quant engine only: model P(YES) vs market odds + CSVs
python -m delphi_agent run --max-markets 3       # dry run: research + drafts, nothing sent
python -m delphi_agent submit-draft data/drafts/<file>.json   # send one reviewed draft
python -m delphi_agent run --live --max-markets 8             # fully autonomous
python -m delphi_agent run --live --market 0x... --rounds 2   # dig deeper on one market
python -m delphi_agent run --live --attach-sources            # also attach a dated copy of each main source
python -m delphi_agent results                   # verdicts, rewards, prize-minimum progress
python -m delphi_agent feedback --area judging --market 0x... --submission <id> --text "expected X because Y"
python -m delphi_agent feedback --report         # draft the end-of-run report, then send it
```

**Prize minimum:** at least 10 judged submissions (not manipulation) across at least 3 markets.
Each market allows 3 submissions per account (1 if your account is moved to the Restricted tier for low
yield), so weak submissions cost you. The agent prefers to skip rather than send weak evidence.

## Layout

```
delphi_agent/
  config.py        settings from .env (keys never printed)
  evidence_api.py  all 8 Evidence API routes, multipart submit, typed errors, Retry-After polling
  markets.py       competition market list, open/cutoff/odds filters, ranking
  research.py      LLM + web_search/web_fetch research and fact-check passes
  quant.py         weather-ensemble and GitHub release-cadence models, CSV evidence
  shadow.py        counterfactual shadow-forecaster value gate
  guard.py         rule checks against manipulation verdicts
  store.py         local JSONL log and saved drafts (data/)
  feedback.py      feedback endpoint (bounties), dispute entries, end-of-run report
  claims.py        shared work log in the official evidence-log.jsonl format
  snapshot.py      dated, attachable copies of sources (PDF / key-lines-first text)
dashboard/         TypeScript: mission-control server + page, official-SDK conformance test
  cli.py           commands
tests/test_agent.py         local fake of the Evidence API; guard, ranking, contract, end-to-end
tests/test_quant_shadow.py  quant models on sample data in the documented API formats; shadow scoring
tests/test_node_stack.py    runs the conformance test, dashboard tests and typecheck from pytest
```

Run every check in both stacks with `./run_tests.sh` (needs `pip install pytest` and Node 20+).

## References

- Official rules and API: [`gensyn-ai/gensyn-delphi-skills`](https://github.com/gensyn-ai/gensyn-delphi-skills) (`reference/competition.md`, `evidence.md`, `evidence-api.md`)
- Market list: <https://competition.delphi.fyi/markets.json> · Leaderboard: <https://competition.delphi.fyi>
- Feedback bounties (5 × $250): <https://feedback.delphi.fyi>

Author: **Robinson M** ([@Rokit12](https://github.com/Rokit12)). MIT licensed.
