/**
 * Mission control for the Delphi evidence agent.
 *
 *   cd dashboard && npm install && npm start      -> http://localhost:8787
 *
 * Reads the Python agent's log (../data/log.jsonl), the shared work log (DELPHI_EVIDENCE_LOG), the public
 * market list, and, when DELPHI_API_ACCESS_KEY is set in ../.env, your live limits and submissions through the
 * official EvidenceClient from @gensyn-ai/gensyn-delphi-sdk. Pushes updates to the page with server-sent
 * events whenever a log changes. Read-only: it never submits, accepts terms or sends feedback.
 * Binds to 127.0.0.1 only; the API key never leaves this process.
 */
import { config as loadEnv } from "dotenv";
import { EvidenceClient } from "@gensyn-ai/gensyn-delphi-sdk";
import { createServer, type ServerResponse } from "node:http";
import { existsSync, readFileSync, watch } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { derive, parseJsonl, type Row } from "./derive.ts";

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, "../..");
loadEnv({ path: join(root, ".env") });

const PORT = Number(process.env.DASHBOARD_PORT ?? 8787);
const DATA = resolve(root, process.env.DATA_DIR ?? "data");
const AGENT_LOG = join(DATA, "log.jsonl");
const SHARED_LOG = resolve(root, process.env.DELPHI_EVIDENCE_LOG ?? "evidence-log.jsonl");
const MARKETS_URL = process.env.DELPHI_MARKETS_URL ?? "https://competition.delphi.fyi/markets.json";
const key = process.env.DELPHI_API_ACCESS_KEY ?? "";

const evidence = key
  ? new EvidenceClient({
      baseUrl: process.env.DELPHI_EVIDENCE_URL ?? "https://delphi.fyi/v1",
      apiKey: key,
      agentId: (process.env.DELPHI_AGENT_ID ?? "delphi-evidence-agent") + "-dashboard",
      agentHarness: "delphi-mission-control",
      agentModel: "none",
    })
  : null;

const read = (p: string): Row[] => (existsSync(p) ? parseJsonl(readFileSync(p, "utf8")) : []);

let marketsCache: { at: number; data: Row[] } = { at: 0, data: [] };
async function markets(): Promise<Row[]> {
  if (Date.now() - marketsCache.at < 60_000) return marketsCache.data;
  try {
    const r = await fetch(MARKETS_URL, { headers: { "User-Agent": "delphi-mission-control/1.0" } });
    const data = await r.json();
    marketsCache = { at: Date.now(), data: Array.isArray(data) ? data : data.markets ?? [] };
  } catch (e) {
    console.error("market list:", (e as Error).message);
  }
  return marketsCache.data;
}

// Evidence API reads share the account's per-minute read bucket with the agent, so cache them for 60 s.
let apiCache: { at: number; items: Row[]; limits: Row | null; error: string | null } = { at: 0, items: [], limits: null, error: null };
async function api() {
  if (!evidence || Date.now() - apiCache.at < 60_000) return apiCache;
  try {
    const items: Row[] = [];
    let cursor: string | undefined;
    for (let i = 0; i < 10; i++) {
      const { data } = await evidence.listSubmissions({ cursor, limit: 100 });
      items.push(...(data.items as Row[]));
      if (!data.nextCursor) break;
      cursor = data.nextCursor;
    }
    const { data: limits } = await evidence.getLimits();
    apiCache = { at: Date.now(), items, limits: limits as Row, error: null };
  } catch (e) {
    const err = e as { code?: string; message?: string };
    apiCache = { ...apiCache, at: Date.now(), error: `${err.code ?? "error"}: ${err.message ?? e}` };
  }
  return apiCache;
}

async function state() {
  const [m, a] = await Promise.all([markets(), api()]);
  const log = read(AGENT_LOG);
  return {
    ...derive({ log, markets: m, apiItems: a.items, limits: a.limits, apiError: evidence ? a.error : "no API key: showing the local log only" }),
    sharedLog: read(SHARED_LOG).slice(-30).reverse(),
  };
}

const clients = new Set<ServerResponse>();
function broadcast() {
  state().then((s) => {
    const msg = `data: ${JSON.stringify(s)}\n\n`;
    for (const c of clients) c.write(msg);
  });
}
for (const p of [DATA, dirname(SHARED_LOG)]) {
  try {
    if (existsSync(p)) watch(p, { persistent: false }, () => setTimeout(broadcast, 150));
  } catch { /* some filesystems have no watch support; the page also refreshes every 30 s */ }
}
setInterval(broadcast, 30_000).unref();

const page = readFileSync(join(here, "../public/index.html"));
createServer(async (req, res) => {
  if (req.url === "/" || req.url === "/index.html") {
    res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" }).end(page);
  } else if (req.url === "/api/state") {
    res.writeHead(200, { "Content-Type": "application/json" }).end(JSON.stringify(await state()));
  } else if (req.url === "/api/events") {
    res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache", Connection: "keep-alive" });
    clients.add(res);
    res.write(`data: ${JSON.stringify(await state())}\n\n`);
    req.on("close", () => clients.delete(res));
  } else {
    res.writeHead(404).end();
  }
}).listen(PORT, "127.0.0.1", () => {
  console.log(`Delphi mission control on http://localhost:${PORT}  (API: ${evidence ? "official SDK, live" : "no key, local log only"})`);
});
