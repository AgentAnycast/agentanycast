# Can two builds share one dependency lock?

A release coordinator asks the owner of two offline builds one fixed question.
The owner runs [an A2A executor](release_knowledge.py) with two local, approved
requirements files. Only the owner selects files and supplies their trusted SHA-256
digests. The caller cannot submit paths or arbitrary queries.

- Answer `counts` to get the number of shared packages, four difference counts,
  an equality flag and two ordered file digests. Even digests can identify known
  files. Approve those disclosures before using this pattern.
- With `disclose_names=True` the owner also allows `differences` to include
  changed package names. A scope change or reordered snapshot invalidates pending
  questions. Submit a new question after either change.
- Answer `decline` to end the task without a report. Unknown requests are rejected.

Only single exact pins with one SHA-256 per line are supported. Names are
normalized. Matching pins and hashes alone cannot establish ABI compatibility.
The [delivery check](../../tests/roadmap/build_field_kit.py) independently checks
the exact generated lock against the trusted wheel inventory.

## Replay from the main repository

Use a macOS arm64 Python 3.14 environment with the offline preview installed,
including the CLI next to the Python executable. Keep both verified preview
directories in the sibling dist directory. For extracted field kits use their
respective preview directories instead. These digests identify requirements.txt
in the [tested pair](../../docs/m0-collaboration-baseline.md#knowledge-reuse).
For other pairs obtain approved digests separately.

```sh
unset PYTHONPATH
python -B tests/roadmap/knowledge_reuse.py \
  ../dist/agentanycast-preview-macos-arm64-py314 \
  ../dist/agentanycast-preview-linux-amd64-py312 \
  a51082290777484e6682c958d5b68f688643ef85f3e6ec81647985afffe809df \
  5bc21fc66c3da8edbc2d384c8bddeb488918b380a78527609a316965db5370e0
```

Expect two JSON records with equal reports and different task IDs. The harness
uses the first preview's local binaries for both direct and relayed paths.
It restarts the caller and SQLite-backed service, tries another principal,
changes the policy, and revokes access. The test deliberately enables names
in the final phase and prints those names. Use approved test data only.

This source example uses fixture credentials. Keep it local. Access to existing
artifacts follows the service's own authentication and retention rules.
Restricting future answers cannot recall reports that have already been shared.

## Hand a pending task to TypeScript

Add `--typescript` to the same command with Node.js on PATH (tested with
v25.9.0). The CLI submits an extra task. After restart the harness gives
[the TypeScript client](../../tests/roadmap/answer_task.mts) only a local
port and task ID. It uses the fixture's rotated credential, fetches the context
from the service and answers the pending question. The CLI then retrieves the
same artifact. Both callers check that a second subject cannot read the task
before or after completion. The client uses Node fetch and A2A JSON-RPC,
without reading the Python journal or using the AgentAnycast TypeScript SDK.
This exercises a known task ID. It does not reconcile an unacknowledged send.
