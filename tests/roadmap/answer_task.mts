// Independent A2A 1.0 caller for the local knowledge fixture. No SDK or journal access.
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";

const [port, taskId] = process.argv.slice(2);
assert.match(port, /^\d+$/);
assert.ok(taskId);

async function rpc(method: string, params: object, foreign = false) {
  const id = randomUUID();
  const response = await fetch(`http://127.0.0.1:${port}/a2a`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      "A2A-Version": "1.0",
      Authorization: "Bearer " + (foreign ? "test-client-b" : "test-client-a-rotated"),
    },
    redirect: "error",
    signal: AbortSignal.timeout(10000),
    body: JSON.stringify({ jsonrpc: "2.0", id, method, params }),
  });
  assert.equal(response.status, 200);
  const body = await response.json();
  assert.equal(body.jsonrpc, "2.0");
  assert.equal(body.id, id);
  if (foreign) {
    assert.equal(body.error.code, -32001);
    assert.ok(!("result" in body));
    return;
  }
  assert.ok(!("error" in body));
  return body.result;
}

await rpc("GetTask", { id: taskId }, true);
const waiting = await rpc("GetTask", { id: taskId });
assert.equal(waiting.id, taskId);
assert.equal(waiting.status.state, "TASK_STATE_INPUT_REQUIRED");
assert.ok(waiting.contextId);
const { task } = await rpc("SendMessage", {
  message: {
    role: "ROLE_USER",
    messageId: randomUUID(),
    taskId,
    contextId: waiting.contextId,
    parts: [{ text: "counts" }],
  },
});
assert.equal(task.id, taskId);
assert.equal(task.contextId, waiting.contextId);
assert.equal(task.status.state, "TASK_STATE_COMPLETED");
await rpc("GetTask", { id: taskId }, true);
const result = await rpc("GetTask", { id: taskId });
assert.deepEqual(result.artifacts, task.artifacts);
console.log(JSON.stringify(result));
