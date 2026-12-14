# Verify a staged release with a second agent

This guide assumes a trusted field archive. Compare the archive SHA-256 with the owner's independently supplied digest before extracting into an empty directory. Work from agentanycast-field. Use only authorized hosts and relays. Reports stay local.

## Install and rehearse

Read preview/preview.json. Use CPython 3.14 on macOS arm64 or 3.12 on Linux amd64 with venv, pip and local hard-link support. Set KIT and PY in every new terminal. Create the environment once.

```sh
export KIT="$PWD"
export PY="$KIT/../field-env/bin/python"
python3 -m venv ../field-env
"$PY" -m pip --isolated install --no-index --no-cache-dir --require-hashes --find-links preview/wheels -r preview/requirements.txt
"$PY" -m pip check
"$PY" -I -B preview/check_rpc.py preview/rpc.bin
"$PY" -B rehearse.py
"$PY" -B rehearse.py --relay
```

## Optional relay

Use this route only when direct access is unavailable. Start the relay separately. Keep management listeners local. The example address is loopback.

```sh
umask 077
RELAY_IP=127.0.0.1
mkdir -p "$HOME/aa-relay"
preview/bin/agentanycast-relay -listen "/ip4/$RELAY_IP/tcp/4001" \
  -key "$HOME/aa-relay/identity.key" -registry-listen 127.0.0.1:0 \
  -api-listen= -mcp-listen= -metrics-listen 127.0.0.1:9090 \
  -circuit-bytes 4194304
```

Verify health in another terminal.

```sh
python3 -I -B -c 'import urllib.request as u; print(u.build_opener(u.ProxyHandler({})).open("http://127.0.0.1:9090/health", timeout=5).read().decode())'
```

Exchange the verified relay multiaddress as RELAY_ADDRESS. Start the owner with the local MCP service below and obtain its peer ID.

```sh
"$PY" -B preview/prepare.py owner "$HOME/aa-owner" --path /mcp --upstream http://127.0.0.1:9001/mcp --relay "$RELAY_ADDRESS"
preview/bin/agentanycastd -config "$HOME/aa-owner/node.toml"
```

Set OWNER_ID from that authenticated exchange on the caller.

```sh
"$PY" -B preview/prepare.py caller "$HOME/aa-caller" --path /mcp --port 8101 --relay "$RELAY_ADDRESS" --owner "$OWNER_ID"
preview/bin/agentanycastd -config "$HOME/aa-caller/node.toml"
```

## Verify a directory

Set STAGED to a dedicated staging directory and EXPECTED to the approved lowercase SHA-256 digest of the manifest. Confirm that the allowed files and hashes match the intended release. Start the service on the owner.

```sh
"$PY" -B release_check.py serve "$STAGED" "$EXPECTED" --port 9001
```

For a direct route only, set OWNER_IP to the permitted interface and run the owner separately.

```sh
"$PY" -B preview/prepare.py owner "$HOME/aa-owner" --path /mcp --upstream http://127.0.0.1:9001/mcp --listen "/ip4/$OWNER_IP/tcp/9100"
preview/bin/agentanycastd -config "$HOME/aa-owner/node.toml"
```

Set OWNER_ADDRESS to the verified owner multiaddress including its peer ID. Use a new directory for a new identity.

```sh
"$PY" -B preview/prepare.py caller "$HOME/aa-caller" --path /mcp --port 8101 --owner "$OWNER_ADDRESS"
preview/bin/agentanycastd -config "$HOME/aa-caller/node.toml"
```

On the caller verify initial denial.

```sh
"$PY" -B release_check.py expect-denied --port 8101
```

On the owner verify the caller peer ID through an independent channel and set CALLER. Grant a short window.

```sh
preview/bin/agentanycastd pair allow -config "$HOME/aa-owner/node.toml" -path /mcp -peer "$CALLER" -ttl 10m
```

From the caller require exit zero and verified=true. If it fails, record error, hint and HTTP status without credentials. Verify route, grant, upstream availability and file digests separately.

```sh
"$PY" -B release_check.py check "$EXPECTED" --port 8101
```

Revoke on the owner and repeat the denial check from the caller. Only a 403 confirms the expected denial. Check pair status as well. Stopping a process does not revoke access.

```sh
preview/bin/agentanycastd pair revoke -config "$HOME/aa-owner/node.toml" -path /mcp -peer "$CALLER"
```

## Recover an A2A operation

A successful MCP inventory check does not create an A2A task. Use a separate disposable task demo, then use the original service, subject and operation journal for any authorized lookup. Do not submit a replacement to resolve uncertainty.

```sh
"$PY" -B preview/task_cli.py preview/bin/agentanycastd
```

Test the MCP adapter with local fixtures.

```sh
"$PY" -B paired_tools.py
```

Configure a trusted host with the absolute interpreter path and these arguments. Inject service identity and credentials through protected host configuration. Review allowed tools before enabling writes.

```json
["-I", "-B", "/absolute/path/agentanycast-field/paired.py"]
```

## Measure the trial

Keep a private database for each participant. Use opaque trial IDs and measure setup, handoff, waiting and recovery separately. Replace the sample outcome and evidence reference with the actual decision. Only mark comparable trials when the baseline used the same target and acceptance criteria.

```sh
db="$HOME/agentanycast-trial.sqlite"
"$PY" -B value_trial.py "$db" start TASK_ID agentanycast setup
"$PY" -B value_trial.py "$db" phase handoff
"$PY" -B value_trial.py "$db" phase wait
"$PY" -B value_trial.py "$db" phase recovery
"$PY" -B value_trial.py "$db" finish adopted EVIDENCE_ID --comparable
"$PY" -B value_trial.py "$db" report
```

Export the approved owner summary. Inspect it before transfer.

```sh
(umask 077; set -C; "$PY" -B value_trial.py "$db" export-owner T01 T02 T03 > owner-costs.json)
```

Join the corresponding caller records. Count both parties' active time separately from elapsed time. Record unsuccessful attempts and revoke access before cleanup.

```sh
"$PY" -B value_trial.py "$db" joint owner-costs.json T01 T02 T03
```
