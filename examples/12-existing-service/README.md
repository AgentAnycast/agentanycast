# Continue a task on an existing A2A service

Use the authorized route you already have. No peer daemon or relay is needed for this loopback example. Use the matching standalone macOS arm64 Python 3.14 client archive. Verify its SHA-256 through a trusted channel, extract privately, then run from agentanycast-client.

```sh
unset PYTHONPATH
shasum -a 256 -c SHA256SUMS
python3.14 -m venv ../offline
p="$PWD/../offline/bin/python"
"$p" -I -m pip --isolated install --no-cache-dir --no-index --find-links wheels --require-hashes -r requirements.txt
"$p" -I -m pip check
"$p" -B paired_tools.py --no-nodes
```

## Set up a service

Have the host inject a fresh short-lived AGENTANYCAST_A2A_TOKEN. Use a stable service and subject, plus AGENTANYCAST_A2A_TENANT when applicable. Keep the journal directory private and use one journal per authorization scope.

```sh
export AGENTANYCAST_A2A_URL=http://127.0.0.1:8100/a2a
export AGENTANYCAST_A2A_SERVICE=partner/diagnostics
export AGENTANYCAST_A2A_SUBJECT=operator
export AGENTANYCAST_A2A_JOURNAL="$HOME/.agentanycast/partner/operator.sqlite"
cli="$PWD/../offline/bin/agentanycast"
"$cli" task check
```

## Inspect the original operation

Use a disposable service. Supply approved text on stdin and close input. Give each operation a unique stable ID. Query the original journal and service if the response is lost. Never blindly repeat the submit step.

```sh
"$cli" task submit job-17 --text -
"$cli" task pending
"$cli" task show job-17
# Only after confirming the original question is open and authorized
"$cli" task answer reply-17 --reply-to job-17 --text -
"$cli" task history
```

## Move between assistants

Use the matching Work preview. Keep the same account and protected local work file. Restrict access to the service account. Enable AGENTANYCAST_WORK_WRITER=coordinated only when all writers share the journal and the service checks current rights, question and expiry. Grant only the required actions through AGENTANYCAST_WORK_TOOLS. Otherwise use read-only mode.

```sh
workspace=$(mktemp -d "$HOME/.aa-work.XXXXXXXX")
export AGENTANYCAST_WORK_FILE="$workspace/diagnosis.sqlite"
printf '%s' 'Check the agreed version. Return approved diagnostic evidence only.' | "$cli" work start
"$cli" work status
```

Close the first assistant. Reauthenticate in the next one. Inspect the actual question before authorizing any answer. Do not use this example text for an unrelated task.

```sh
state=$("$cli" work status)
printf '%s\n' "$state"
revision=$(printf '%s' "$state" | "$p" -c 'import json,sys; print(json.load(sys.stdin)["revision"])')
# Run separately once the question and permission are current
printf '%s' 'Approved response' | "$cli" work answer --revision "$revision"
```

A local status summary, when enabled, is historical. Reconnect and check the live record before acting. If the target changed, return to the ticket owner.

## Bind the original service

A loopback port may be reused. Use the original trusted CA and verify the same service identity. The following mode is for a verified service principal. Never change principals as a fallback for denied access.

```sh
export AGENTANYCAST_A2A_URL=https://127.0.0.1:8443/a2a
export AGENTANYCAST_WORK_CA=/absolute/trusted/diagnostics-ca.pem
export AGENTANYCAST_WORK_IDENTITY=service
```

If history is missing, consider an owner receipt agreed before submission. A task reference alone cannot prove the exact message. For the source preview that also checks the ticket and approval, follow the operator guide in tests/roadmap/continuity-guide.md.
