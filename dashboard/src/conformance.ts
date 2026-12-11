/**
 * Wire-format conformance: the official @gensyn-ai/gensyn-delphi-sdk and the Python agent make the same eight
 * Evidence API calls against one capture server. Every request is recorded with one parser and compared:
 * method, path, query, auth, Idempotency-Key, agent headers, content type and every body field.
 *
 *   npm run conformance        (exit code 0 = identical requests; prints a diff otherwise)
 */
import { EvidenceClient } from "@gensyn-ai/gensyn-delphi-sdk";
import { spawn } from "node:child_process";
import { createServer, type IncomingMessage } from "node:http";
import { mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const MKT = "0x" + "ab".repeat(20);
const NOTE = "The statistics office table published 2026-12-10 gives 4.21%; a; b @c <d";
const LINKS = ["https://example.org/a?x=1&y=2", "https://example.org/b"];
const KEY = "conf-idem-key-1";
const AGENT = { id: "conf-agent", harness: "conf-harness", model: "conf-model" };

const CSV_PATH = join(mkdtempSync(join(tmpdir(), "conf-")), "evidence.csv");
writeFileSync(CSV_PATH, "# finding line\nmember,raw_c\nm01,10.4\nm02,11.2\n");

type Rec = { method: string; path: string; query: Record<string, string>; headers: Record<string, string>; body: unknown };

function parseMultipart(raw: Buffer, ctype: string): [string, string][] {
  const boundary = /boundary=("?)([^";]+)\1/.exec(ctype)?.[2];
  if (!boundary) return [];
  const out: [string, string][] = [];
  for (const part of raw.toString("latin1").split("--" + boundary)) {
    const m = /^\r\n([\s\S]*?)\r\n\r\n([\s\S]*)\r\n$/.exec(part);
    if (!m) continue;
    const name = /name="([^"]*)"/.exec(m[1])?.[1] ?? "?";
    const file = /filename="([^"]*)"/.exec(m[1])?.[1];
    const ptype = /content-type:\s*([^\r\n;]+)/i.exec(m[1])?.[1]?.trim() ?? "";
    out.push([name, file ? `<file ${file} ${ptype}: ${Buffer.from(m[2], "latin1").length} bytes>` : Buffer.from(m[2], "latin1").toString("utf8")]);
  }
  return out.sort();
}

async function record(req: IncomingMessage): Promise<Rec> {
  const chunks: Buffer[] = [];
  for await (const c of req) chunks.push(c as Buffer);
  const raw = Buffer.concat(chunks);
  const url = new URL(req.url ?? "/", "http://x");
  const ctype = String(req.headers["content-type"] ?? "");
  const keep = ["authorization", "x-api-key", "idempotency-key", "x-agent-id", "x-agent-harness", "x-agent-model"];
  const headers: Record<string, string> = { "content-type": ctype.split(";")[0] };
  for (const k of keep) if (req.headers[k] !== undefined) headers[k] = String(req.headers[k]);
  headers["has-user-agent"] = String(Boolean(req.headers["user-agent"]));
  const body = !raw.length ? null : ctype.startsWith("multipart/") ? parseMultipart(raw, ctype)
    : ctype.includes("json") ? JSON.parse(raw.toString()) : raw.toString();
  return { method: req.method ?? "", path: url.pathname, query: Object.fromEntries([...url.searchParams].sort()), headers, body };
}

function answer(path: string, method: string): [number, object] {
  if (path.endsWith("/limits")) return [200, { submitsPerHour: 20, submissionsPerMarket: 3, submitsLeftThisHour: 5, hourEndsAt: "2026-12-11T14:00:00Z", dailyCapLeft: "1", dailyCapResetAt: null }];
  if (path.endsWith("/entry-state")) return [200, { canSubmit: true, remainingOnMarket: 3, judgementPotRemainingBaseUnits: "1", rateLimit: { resetAt: "x" } }];
  if (path === "/v1/terms") return [200, { version: "v1", url: "https://x", acceptedAt: null }];
  if (path === "/v1/terms/acceptance") return [200, { version: "v1", acceptedAt: "now" }];
  if (path === "/v1/submissions" && method === "GET") return [200, { items: [], nextCursor: null }];
  if (path === "/v1/submissions") return [202, { id: "s1", createdAt: "now", status: "queued", markets: [] }];
  return [200, { id: "s1", status: "judged", markets: [] }];
}

async function main() {
  const recs: Rec[] = [];
  const server = createServer(async (req, res) => {
    const r = await record(req);
    recs.push(r);
    const [code, body] = answer(r.path, r.method);
    res.writeHead(code, { "Content-Type": "application/json", "X-Request-Id": "req" }).end(JSON.stringify(body));
  });
  await new Promise<void>((ok) => server.listen(0, "127.0.0.1", ok));
  const base = `http://127.0.0.1:${(server.address() as { port: number }).port}/v1`;

  // 1) Official SDK
  const sdk = new EvidenceClient({ baseUrl: base, apiKey: "test-key", agentId: AGENT.id, agentHarness: AGENT.harness, agentModel: AGENT.model });
  await sdk.getLimits();
  await sdk.getEntryState(MKT);
  await sdk.listSubmissions({ market: MKT, limit: 50 });
  await sdk.submitEvidence({ note: NOTE, links: LINKS, marketAddress: MKT, idempotencyKey: KEY });
  await sdk.getSubmission("s1");
  await sdk.retrySubmission("s1");
  await sdk.getTerms();
  await sdk.acceptTerms("v1");
  const csv = readFileSync(CSV_PATH);
  await sdk.submitEvidence({ note: NOTE, links: LINKS.slice(0, 1), files: [new File([csv], "evidence.csv", { type: "text/csv" })],
                             marketAddress: MKT, idempotencyKey: KEY + "-f" });
  const official = recs.splice(0);

  // 2) Python agent (same calls, same values)
  const root = resolve(dirname(fileURLToPath(import.meta.url)), "../..");
  // Async spawn: the capture server lives in this process and must keep answering while Python runs.
  const py = await new Promise<{ status: number | null; stderr: string }>((done) => {
    const child = spawn("python3", ["-m", "delphi_agent.conformance_client", base, MKT, NOTE, KEY, CSV_PATH, ...LINKS], {
      cwd: root,
      env: { ...process.env, DELPHI_API_ACCESS_KEY: "test-key", DELPHI_AGENT_ID: AGENT.id, DELPHI_AGENT_HARNESS: AGENT.harness,
             RESEARCH_MODEL: AGENT.model, DELPHI_EVIDENCE_LOG: "/dev/null" },
    });
    let stderr = "";
    child.stderr.on("data", (d) => (stderr += d));
    child.on("close", (status) => done({ status, stderr }));
  });
  if (py.status !== 0) { console.error(py.stderr); process.exit(2); }
  const ours = recs.splice(0);
  server.close();

  let diffs = 0;
  official.forEach((o, i) => {
    const a = JSON.stringify(o), b = JSON.stringify(ours[i]);
    const ok = a === b;
    if (!ok) diffs++;
    console.log(`${ok ? "OK  " : "DIFF"} ${o.method} ${o.path}${Object.keys(o.query).length ? "?" + new URLSearchParams(o.query) : ""}`);
    if (!ok) console.log("  official:", a, "\n  ours:    ", b);
  });
  if (ours.length !== official.length) { diffs++; console.log(`DIFF request count: official ${official.length}, ours ${ours.length}`); }
  console.log(diffs ? `\n${diffs} difference(s)` : `\nAll ${official.length} requests identical to the official SDK`);
  process.exit(diffs ? 1 : 0);
}

main().catch((e) => { console.error(e); process.exit(2); });
