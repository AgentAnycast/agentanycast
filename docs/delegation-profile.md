# Optional A2A receipt profile

This local text-only preview lets an authorized caller compare accepted inputs after the service removes message history. Prefer an existing operation ledger when it already supplies equivalent evidence.

## Owner obligations

Bind a stable grant to the authenticated subject, tenant, service, capability, contract, limits and exact target. Never reassign it. Authorize every write, replay, read and artifact request. A reference carries no authority by itself. Read and write windows can differ.

Serialize acceptance per task. Assign the initial task ID. Require the same task and context on replies, plus a fresh question ID whenever the question changes. Check ownership, latest question, grant and budget atomically. Return the existing task for an identical accepted operation. Reject changed inputs using the same ID. Reserve before dispatch. When the business effect is uncertain, query the original system before proceeding.

## Wire representation

Set `AGENTANYCAST_WORK_GRANT` from the first non-streaming SendMessage. Use 1–96 ASCII letters, digits, periods, underscores or hyphens. In `params.metadata` send an empty questionId for the initial request or the current question messageId for a reply.

```json
{"urn:agentanycast:delegation:1":{"grant":"s7-check-23","questionId":""}}
```

GetTask returns `Task.metadata`. The head is lowercase hex. validUntil is a Unix write deadline in seconds. remaining counts authorized checks. The owner recomputes answer from the latest question and rights. effect is none, unknown or recorded.

```json
{"urn:agentanycast:delegation:1":{"grant":"s7-check-23","head":"<hex>","validUntil":1893456000,"answer":true,"remaining":2,"effect":"none"}}
```

Compute H as lowercase SHA-256 of the exact UTF-8 strings separated by single zero bytes, with no final separator. Reject embedded NUL and preserve Unicode, whitespace and line endings. Use the prior digest as hex text.

```text
head0 = H("urn:agentanycast:delegation:1", grant, taskId, contextId)
intent = H(messageId, exactText)
headN = H(headN-1, messageId, intent, questionId)
```

Fold each accepted user message exactly once in acceptance order. The owner derives this from committed data. Protect even low-entropy digests. This comparison relies on a trusted service and provides no independent signature.

## Caller decisions

- With only a bound task and short matching history, plain Work shows `task-only` and unknown evidence for the last attempt. No new revision or automatic confirmation.
- With only a list match, do not infer a binding. Use `work reference` for local reconciliation.
- A matching receipt and visible history give `owner-receipt`. Still check expiry, budget, question and host permissions before answering.
- A changed task, mixed grant, missing receipt or conflicting history blocks action. Never silently switch modes.
- A recorded effect still needs independent artifact and business validation. Reconcile operations before restoring writes after backup.

The optional submission plugin deduplicates initial submissions. It does not implement the full rolling receipt or downstream execution guarantee.
