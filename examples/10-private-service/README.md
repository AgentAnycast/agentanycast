# Verify a staged release through a paired MCP service

A release coordinator needs to know whether the files on a build machine match an approved release. The machine owner selects a single immutable staging directory and an independently trusted digest of its `SHA256SUMS`. A paired client can ask for a fresh verification. It receives counts and the digest. No tool accepts a command, path or file content from the caller.

For a standalone evaluation, the [field guide](field-guide.md) describes a single archive with the offline preview, this MCP tool, a local rehearsal, and a task timer. From the main repository, run the following with Python 3.11+ and a trusted preview manifest digest. Use a new output path outside the preview directory.

```sh
python3 -B tests/roadmap/build_field_kit.py "$BUNDLE" "$EXPECTED" "$ARCHIVE"
```

Verify the printed archive digest before extraction. Each archive contains a single `agentanycast-field` directory. Start with `START.md`. The archive digest and the staged release manifest digest are different values.

Use the [offline preview](../../docs/private-http-profile.md#install-the-offline-preview) for both machines. Run the steps from this example directory in the installed Python environment. Set `NODE` to the absolute path of the preview's `bin/agentanycastd` on each host. Use a clean daemon environment with no overrides. Each side sets `EXPECTED` to the approved lowercase SHA-256 of the manifest obtained through a trusted channel. A checksum alone does not establish who built a release.

This example grants access to the caller **machine's service identity**. All processes able to reach that machine's loopback listener can use the grant. Only use it with trusted local users and a dedicated service account. Keep the inventory immutable while checking it. Reserve this diagnostic for low-frequency calls because each request reads the staged files. Use application-level authorization for multi-user deployments.

## Owner

Set `STAGED` to a read-only bundle directory containing only its inventory and `SHA256SUMS`. Start the local MCP service in one terminal. Keep tool code, virtual environments and caches outside that directory.

```sh
python -B release_check.py serve "$STAGED" "$EXPECTED" --port 9001
```

In a second terminal, choose an address reachable by the caller. This example starts on one computer for rehearsal. For two machines substitute the owner's actual reachable IPv4 address for the listen IP. Keep the upstream on loopback.

```sh
python prepare.py owner "$HOME/aa-release-owner" --path /mcp \
  --upstream http://127.0.0.1:9001/mcp --listen /ip4/127.0.0.1/tcp/9100
"$NODE" -config "$HOME/aa-release-owner/node.toml"
```

Share the verified TCP `LISTEN_ADDR` including the peer ID with the caller. No callers have access yet.

## Caller

Set `OWNER_ADDRESS` to that full address and verify its final peer ID independently.

```sh
python prepare.py caller "$HOME/aa-release-caller" --path /mcp --port 8101 --owner "$OWNER_ADDRESS"
"$NODE" -config "$HOME/aa-release-caller/node.toml"
```

Give the owner your verified public `PEER_ID`. Keep both daemon processes running. Use a separate terminal for the next commands.

## Pair, check and withdraw

On the owner, set `CALLER` to the verified caller ID. Grant access only to this tool endpoint.

```sh
"$NODE" pair allow -config "$HOME/aa-release-owner/node.toml" -path /mcp -peer "$CALLER" -ttl 10m
```

On the caller, point an MCP client at `http://127.0.0.1:8101/mcp` and invoke `verify_release` without arguments, or run the following command.

```sh
python -B release_check.py check "$EXPECTED" --port 8101
```

A successful response reports `verified: true`, the approved digest and zero missing, extra or changed files. Check compares the digest with the caller's expected value and exits nonzero on disagreement, a failed inventory or a connection error. Treat any failure as a reason to withhold release approval pending investigation. A remote report relies on the honesty of its operator.

For a failed check, read the JSON `error`, `hint` and optional HTTP status. Check the local port for `connection`, pairing and application access for `access_denied`, and the relay or owner service for `upstream`. An HTTP status alone cannot identify which layer denied access. For `manifest`, compare trusted digests. For `inventory_unavailable`, the owner should inspect the manifest and permissions locally. For `inventory_mismatch`, use the missing, extra and changed counts to guide a local inspection. Keep the directory private. Treat malformed reports, timeouts and protocol errors as inconclusive.

On the owner, revoke access immediately after the review. Run `python -B release_check.py expect-denied --port 8101` on the caller to confirm an HTTP 403. A timeout cannot confirm revocation. The same command with `status` in place of `revoke` should report `absent`.

```sh
"$NODE" pair revoke -config "$HOME/aa-release-owner/node.toml" -path /mcp -peer "$CALLER"
```

For repeated sessions reuse the two generated configuration files and persistent keys. Run the daemon commands again without repeating directory creation. For a relay-only route, [use the relay options on both sides](../../docs/private-http-profile.md#configure-the-two-peers). For a known deployment, always verify the same owner ID when changing addresses. The owner should withdraw any previous grant before changing the service behind a loopback endpoint.

## Reproduce the cross-platform test

The [host driver](../../tests/roadmap/paired_inventory.py) requires Docker, a cached Linux image pinned in `build_preview.py`, a local macOS preview, and a Linux amd64 preview. Set `LOCAL` and `LINUX` to the two bundle directories. Use the Linux manifest digest for `EXPECTED`. From this example directory run the commands separately.

```sh
python -B ../../tests/roadmap/paired_inventory.py verify "$LOCAL" "$LINUX" "$EXPECTED"
python -B ../../tests/roadmap/paired_inventory.py verify "$LOCAL" "$LINUX" "$EXPECTED" --relay
python -B -m unittest test_release_check
```

The Linux container mounts the staged bundle read-only. The host publishes the test TCP port only on loopback. The test checks the actual transport, verifies access is denied before and after the grant, and uses the standard MCP client for the authorized inventory. This topology does not test independent physical networks.

## Paired A2A tools

An MCP host can resume the same A2A task as the CLI through the kit's local `paired.py` process. This is a separate use case from the release inventory tool. It requires an A2A import and application credentials. The default tools read local history, current task state and pending requests. Submission, answer and cancellation require separate explicit grants. The original A2A service remains authoritative. See the [field guide](field-guide.md) for permissions and recovery.

After installation, run `"$PY" -B paired_tools.py` from the extracted kit. The isolated test uses two nodes and a separate A2A application on loopback. It runs once directly and once through the kit relay. It submits two tasks, answers one twice with the same ID, checks the original result from the CLI and cancels the other task. Expect three executor calls, three local history entries and a rejected invalid token on each path. The deliberate invalid ID and disabled cancellation tests log tool errors to stderr.

To build the kit from source, keep the matching `agentanycast-mcp` checkout alongside the main, node, relay and Python repositories. Its standalone tool and license are copied into the archive.
