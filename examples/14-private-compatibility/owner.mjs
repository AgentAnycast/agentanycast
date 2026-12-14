// Independent single-writer loopback implementation. Uses only Node core.
// Policy checks and commits after request buffering are synchronous.
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { createHash, randomUUID } from "node:crypto";
import { createServer } from "node:http";
import { existsSync, readFileSync, renameSync, writeFileSync } from "node:fs";

process.umask(0o077);
const key = "urn:agentanycast:delegation:1";
const hash = (...items) => createHash("sha256").update(items.join("\0")).digest("hex");
const load = name => JSON.parse(readFileSync(name, "utf8"));
function check(ok) {
  if (!ok) throw new Error("Out of scope");
}
function evaluate(privateId, grant) {
  if (process.env.FIXTURE_SERVICE_HOME) {
    const bridge = fileURLToPath(new URL("../16-independent-job/bridge.py", import.meta.url));
    const run = spawnSync(process.env.FIXTURE_PYTHON, ["-I", bridge],
      { input: grant, timeout: 20000, encoding: "utf8" });
    check(run.status === 0);
    return run.stdout.trim();
  }
  check(typeof privateId === "string" && /^\d{1,12}$/.test(privateId));
  const outcomes = {};
  const builds = new Map([["1.0", x => x], ["1.1", x => String(BigInt(x))]]);
  for (const [version, encode] of builds) {
    outcomes[version] = encode(privateId) === privateId ? "pass" : "identifier-changed";
  }
  return JSON.stringify({ snapshot: "S7", environment: "isolated", checks: outcomes, uncovered: ["production"] });
}
function handle(body, url, authorization) {
  const p = load("policy.json");
  const now = Math.floor(Date.now() / 1000);
  check(["Bearer trial", "Bearer rotated"].includes(authorization) && p.read === true && now < p.retain);
  check(["receipt", "native", "ticket"].includes(p.mode));
  const ticket = p.mode === "ticket";
  check(url === (ticket ? "/tickets/S7" : "/a2a"));
  check(body.jsonrpc === "2.0" && "id" in body && !body.params.tenant);
  const { method, params } = body;
  const scope = hash(p.grant, p.mode, p.sample, p.expires);
  let job = existsSync("case.json") ? load("case.json") : null;
  check(!job || job.scope === scope);
  const writable = p.write === true && now < p.expires;
  const proof = p.mode === "receipt";
  function project() {
    const t = { id: job.task, contextId: job.ctx };
    if (proof) t.metadata = {
      [key]: {
        grant: p.grant, head: job.head, validUntil: p.expires,
        remaining: job.report ? 0 : 2, answer: writable && !job.report,
        effect: job.report ? "recorded" : "none"
      }
    };
    if (job.report) {
      t.status = { state: "TASK_STATE_COMPLETED" };
      t.artifacts = [job.report];
    } else {
      t.status = {
        state: "TASK_STATE_INPUT_REQUIRED",
        message: {
          role: "ROLE_AGENT", messageId: job.prompt,
          parts: [{ text: "Which runner is approved for S7?" }]
        }
      };
    }
    return t;
  }
  if (!ticket && method === "ListTasks") {
    const tasks = job && job.ctx === params.contextId ? [project()] : [];
    return [{ tasks, totalSize: tasks.length, pageSize: params.pageSize ?? 50 }];
  }
  if (method === "GetTask") {
    check(job && (ticket || job.task === params.id));
    return [project()];
  }
  check(method === "SendMessage" && writable);
  const m = params.message;
  check(Object.keys(m).every(k => ["role","parts","contextId","taskId","messageId"].includes(k)));
  const { contextId: ctx, messageId: id, taskId = "" } = m;
  for (const v of [ctx, id]) check(typeof v === "string" && /^[a-zA-Z0-9-]{1,96}$/.test(v));
  check(m.role === "ROLE_USER" && Array.isArray(m.parts) && m.parts.length === 1);
  const { text } = m.parts[0];
  check(typeof text === "string" && Object.keys(m.parts[0]).length === 1 && typeof taskId === "string");
  let question = "";
  if (proof) {
    const terms = params.metadata[key];
    check(terms.grant === p.grant && Object.keys(terms).length === 2 && typeof terms.questionId === "string");
    question = terms.questionId;
  } else check(!params.metadata);
  const intent = hash(id, text);
  const signature = hash(ctx, taskId, intent, question);
  const prior = job?.entries.find(e => e.id === id);
  if (prior) {
    check(prior.signature === signature);
    return [{ task: project() }];
  }
  const stage = job ? "answer" : "start";
  if (job) {
    check(job.ctx === ctx && job.task === taskId && !job.report && text === "isolated");
    check(!proof || job.prompt === question);
    job.report = { artifactId: randomUUID(), parts: [{ text: evaluate(p.sample, p.grant) }] };
    job.runs += 2;
  } else {
    check(!taskId && !question && ["Synthetic service check","Compare SDK 1.0 and 1.1 on S7"].includes(text));
    const task = randomUUID();
    job = { scope, ctx, task, head: hash(key, p.grant, task, ctx), prompt: randomUUID(), entries: [], runs: 0 };
  }
  job.entries.push({ id, signature });
  job.head = hash(job.head, id, intent, question);
  // Publish one snapshot. One process only, no external side effects.
  writeFileSync("new.json", JSON.stringify(job), { mode: 0o600, flush: true });
  renameSync("new.json", "case.json");
  return [{ task: project() }, stage === p.drop];
}

const server = createServer(async (request, response) => {
  try {
    check(request.method === "POST");
    let size = 0;
    const chunks = [];
    for await (const part of request) {
      size += part.length;
      check(size <= 16384);
      chunks.push(part);
    }
    const msg = JSON.parse(Buffer.concat(chunks));
    const [result, drop] = handle(msg, request.url, request.headers.authorization);
    if (drop) return response.destroy();
    response.writeHead(200, { "content-type":"application/json" });
    response.end(JSON.stringify({ jsonrpc: "2.0", id: msg.id, result }));
  } catch {
    response.writeHead(403).end();
  }
});
server.listen(Number(process.env.PORT ?? 0), "127.0.0.1", () => console.log(server.address().port));
