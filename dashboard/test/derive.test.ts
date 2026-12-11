import { test } from "node:test";
import assert from "node:assert/strict";
import { derive, parseJsonl, usdc } from "../src/derive.ts";

const A = "0x" + "ab".repeat(20), B = "0x" + "cd".repeat(20), C = "0x" + "ef".repeat(20);
const now = new Date("2026-12-11T13:00:00Z");
const mk = (address: string, yes: number, cutoff: string, status = "open") =>
  ({ address, question: "Q " + address.slice(2, 4), status, evidenceOpen: true, odds: { yes }, evidenceCutoffAt: cutoff,
     potsRemaining: { judgement: "12500000" } });
const result = (id: string, market: string, verdict: string, amount = "0", state = "none") =>
  ({ kind: "result", id, market, at: "2026-12-11T12:0" + id.slice(-1) + ":00Z",
     result: { id, status: "judged", markets: [{ marketAddress: market, verdict, reason: "r", bounty: { amount, state }, settlementUpTo: "1000000" }] } });

test("usdc and jsonl", () => {
  assert.equal(usdc("2500000"), 2.5);
  assert.equal(usdc(undefined), 0);
  assert.equal(parseJsonl('{"a":1}\n{broken\n\n{"b":2}').length, 2);
});

test("rewards, verdicts, activity minimum and funnel", () => {
  const log = [
    { kind: "draft", draft: { action: "submit" } }, { kind: "draft", draft: { action: "submit" } },
    { kind: "draft", draft: { action: "skip" } }, { kind: "blocked" },
    { kind: "shadow", market: A, score: { p_without: 0.4, p_with: 0.6, worth_it: true } },
    { kind: "submitted", market: A, id: "s1" }, { kind: "submitted", market: B, id: "s2" },
    result("s1", A, "accepted", "2500000", "held"), result("s2", B, "manipulation"),
    { kind: "quant", market: A, p: 0.7, adapter: "weather-ensemble" },
  ];
  const s = derive({ log, markets: [mk(A, 0.43, "2026-12-11T16:00:00Z"), mk(B, 0.6, "2026-12-11T12:00:00Z"), mk(C, 0.5, "2026-12-11T16:00:00Z", "settled")],
                     apiItems: [], limits: null, apiError: null, now });
  assert.equal(s.rewards.judgment, 2.5);
  assert.equal(s.rewards.held, 2.5);
  assert.deepEqual(s.verdicts, { accepted: 1, manipulation: 1 });
  assert.deepEqual(s.activity, { judged: 1, markets: 1, needJudged: 10, needMarkets: 3, met: false }); // manipulation excluded
  const a = s.markets.find((m) => m.address === A)!;
  assert.ok(Math.abs(a.edge! - 0.27) < 1e-9);
  assert.equal(a.minutesToCutoff, 180);
  assert.equal(a.open, true);
  assert.equal(s.markets.find((m) => m.address === B)!.open, false);   // cutoff passed
  assert.equal(s.markets.find((m) => m.address === C), undefined);      // settled, never touched
  assert.deepEqual(s.funnel.map((f) => f.count), [3, 1, 1, 2, 1, 1]);
  assert.equal(s.timeline[0].id, "s2");                                 // newest first
});

test("API items override local results; voided rewards don't count", () => {
  const log = [{ kind: "submitted", market: A, id: "s1" }, result("s1", A, "accepted", "2500000", "held")];
  const api = [{ id: "s1", createdAt: "2026-12-11T12:01:00Z", markets: [{ marketAddress: A, verdict: "accepted",
                 bounty: { amount: "2500000", state: "voided", voidReason: "near_duplicate" }, settlementUpTo: "0" }] }];
  const s = derive({ log, markets: [mk(A, 0.5, "2026-12-11T16:00:00Z")], apiItems: api, limits: null, apiError: null, now });
  assert.equal(s.rewards.judgment, 0);
  assert.equal(s.rewards.voided, 2.5);
});
