/**
 * Pure functions that turn the agent's logs, the market list and the Evidence API answers into the dashboard
 * state. No I/O here, so it is unit-tested in test/derive.test.ts.
 */

export type Row = Record<string, any>;

export interface MarketView {
  address: string;
  question: string;
  category: string;
  yes: number;
  quantP: number | null;
  quantAdapter: string | null;
  edge: number | null;            // quant P(YES) minus market odds
  potLeft: number;                // USDC.e
  cutoff: string | null;
  minutesToCutoff: number | null;
  open: boolean;
  submitted: number;
  accepted: number;
  rewards: number;
}

export interface State {
  generatedAt: string;
  funnel: { stage: string; count: number }[];
  verdicts: Record<string, number>;
  rewards: { judgment: number; held: number; paid: number; voided: number; settlementUpTo: number };
  activity: { judged: number; markets: number; needJudged: number; needMarkets: number; met: boolean };
  markets: MarketView[];
  timeline: { at: string; market: string; question: string; verdict: string; reward: number; state: string; reason: string; id: string }[];
  shadow: { market: string; pWithout: number; pWith: number; worth: boolean }[];
  limits: Row | null;
  apiError: string | null;
}

export const usdc = (base: unknown): number => {
  const n = Number(base);
  return Number.isFinite(n) ? n / 1_000_000 : 0;
};

/** Latest result per submission id from the agent log, merged with the API list when it is available. */
export function results(log: Row[], apiItems: Row[]): Map<string, Row> {
  const byId = new Map<string, Row>();
  for (const r of log) if (r.kind === "result" && r.id) byId.set(r.id, { ...r.result, _market: r.market, _at: r.at });
  for (const s of apiItems) if (s.id && s.markets?.length) byId.set(s.id, { ...(byId.get(s.id) ?? {}), ...s });
  return byId;
}

export function derive(input: {
  log: Row[]; markets: Row[]; apiItems: Row[]; limits: Row | null; apiError: string | null; now?: Date;
}): State {
  const now = input.now ?? new Date();
  const { log, markets, apiItems } = input;
  const count = (k: string) => log.filter((r) => r.kind === k).length;
  const res = results(log, apiItems);

  const verdicts: Record<string, number> = {};
  const rewards = { judgment: 0, held: 0, paid: 0, voided: 0, settlementUpTo: 0 };
  const perMarket = new Map<string, { submitted: number; accepted: number; rewards: number }>();
  const judgedByMarket = new Map<string, number>();
  const timeline: State["timeline"] = [];
  const question = new Map(markets.map((m) => [String(m.address).toLowerCase(), String(m.question ?? "")]));

  for (const r of log.filter((x) => x.kind === "submitted")) {
    const k = String(r.market).toLowerCase();
    const pm = perMarket.get(k) ?? { submitted: 0, accepted: 0, rewards: 0 };
    pm.submitted += 1;
    perMarket.set(k, pm);
  }
  for (const [id, s] of res) {
    for (const line of s.markets ?? []) {
      const v = String(line.verdict ?? s.status ?? "pending");
      verdicts[v] = (verdicts[v] ?? 0) + 1;
      const amt = usdc(line.bounty?.amount);
      const st = String(line.bounty?.state ?? "none");
      if (st !== "voided") rewards.judgment += amt;
      if (st === "held") rewards.held += amt;
      if (st === "paid") rewards.paid += amt;
      if (st === "voided") rewards.voided += amt;
      rewards.settlementUpTo += usdc(line.settlementUpTo);
      const k = String(line.marketAddress ?? s._market ?? "").toLowerCase();
      const pm = perMarket.get(k) ?? { submitted: 0, accepted: 0, rewards: 0 };
      if (v === "accepted") pm.accepted += 1;
      if (st !== "voided") pm.rewards += amt;
      perMarket.set(k, pm);
      if (line.verdict && line.verdict !== "manipulation") judgedByMarket.set(k, (judgedByMarket.get(k) ?? 0) + 1);
      timeline.push({ at: String(s._at ?? s.createdAt ?? ""), market: k, question: question.get(k) ?? "", verdict: v,
                      reward: amt, state: st, reason: String(line.reason ?? ""), id });
    }
  }
  timeline.sort((a, b) => b.at.localeCompare(a.at));

  const judged = [...judgedByMarket.values()].reduce((a, b) => a + b, 0);
  const activity = { judged, markets: judgedByMarket.size, needJudged: 10, needMarkets: 3,
                     met: judged >= 10 && judgedByMarket.size >= 3 };

  const quant = new Map<string, Row>();
  for (const r of log) if (r.kind === "quant") quant.set(String(r.market).toLowerCase(), r);

  const views: MarketView[] = markets
    .filter((m) => ["open", "awaiting_settlement"].includes(String(m.status)) || perMarket.has(String(m.address).toLowerCase()))
    .map((m) => {
      const k = String(m.address).toLowerCase();
      const q = quant.get(k);
      const yes = Number(m.odds?.yes ?? 0.5);
      const cutoff = m.evidenceCutoffAt ?? null;
      const mins = cutoff ? Math.round((Date.parse(cutoff) - now.getTime()) / 60000) : null;
      const pm = perMarket.get(k) ?? { submitted: 0, accepted: 0, rewards: 0 };
      const quantP = typeof q?.p === "number" ? q.p : null;
      return {
        address: m.address, question: String(m.question ?? ""), category: String(m.categoryLabel ?? m.category ?? ""),
        yes, quantP, quantAdapter: q?.adapter ?? null, edge: quantP === null ? null : quantP - yes,
        potLeft: usdc(m.potsRemaining?.judgement ?? m.pots?.judgement), cutoff, minutesToCutoff: mins,
        open: m.status === "open" && m.evidenceOpen !== false && (mins === null || mins > 0), ...pm,
      };
    })
    .sort((a, b) => Number(b.open) - Number(a.open) || (a.minutesToCutoff ?? 1e9) - (b.minutesToCutoff ?? 1e9));

  const funnel = [
    { stage: "Researched", count: count("draft") },
    { stage: "Passed rule guard", count: count("draft") - count("blocked") - log.filter((r) => r.kind === "draft" && r.draft?.action !== "submit").length },
    { stage: "Passed value gate", count: log.filter((r) => r.kind === "shadow" && r.score?.worth_it).length },
    { stage: "Submitted", count: count("submitted") },
    { stage: "Accepted", count: verdicts.accepted ?? 0 },
    { stage: "Paid a reward", count: timeline.filter((t) => t.reward > 0).length },
  ].map((f) => ({ ...f, count: Math.max(0, f.count) }));

  const shadow = log.filter((r) => r.kind === "shadow").slice(-12).map((r) => ({
    market: String(r.market), pWithout: Number(r.score?.p_without ?? 0), pWith: Number(r.score?.p_with ?? 0),
    worth: Boolean(r.score?.worth_it),
  }));

  return { generatedAt: now.toISOString(), funnel, verdicts, rewards, activity, markets: views, timeline: timeline.slice(0, 50),
           shadow, limits: input.limits, apiError: input.apiError };
}

export function parseJsonl(text: string): Row[] {
  const out: Row[] = [];
  for (const line of text.split("\n")) {
    if (!line.trim()) continue;
    try { out.push(JSON.parse(line)); } catch { /* skip a partly written line */ }
  }
  return out;
}
