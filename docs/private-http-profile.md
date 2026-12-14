# Private HTTP preview profile

The preview lets a standard A2A or MCP client call an existing HTTP service through two AgentAnycast daemons. Each daemon owns a persistent libp2p identity. The service owner pairs a caller by adding its verified peer ID to an explicit route. The calling daemon binds that route to a local loopback endpoint. Both parties can use their own circuit relay when direct connectivity is unavailable.

## Install the offline preview

Use a machine matching the platform and CPython version in `preview.json`. Compare the SHA-256 of `SHA256SUMS` with the digest obtained from the builder through a trusted channel. Run these commands inside the bundle using a fresh environment outside the bundle.

```sh
shasum -a 256 SHA256SUMS
shasum -a 256 -c SHA256SUMS
python3 -m venv ../preview-env
../preview-env/bin/python -m pip --isolated install --no-index --no-cache-dir \
  --require-hashes --find-links wheels -r requirements.txt
../preview-env/bin/python -m pip check
../preview-env/bin/python -I -B check_rpc.py rpc.bin
../preview-env/bin/python -B task_cli.py bin/agentanycastd --relay bin/agentanycast-relay
```

Use the bundled `bin/agentanycastd` on both peers for Private HTTP and `bin/agentanycast-relay` for a self-hosted relay. Start the daemon with `bin/agentanycastd -config /path/to/node.toml`. The SDK's automatic download selects the legacy native daemon v0.7.2. Use the preview binaries explicitly. Keep persistent keys, configuration, journals and service data outside the installation directory.

To build and verify a new bundle from sibling source checkouts, run `python3 tests/roadmap/build_preview.py /path/to/new-directory` in the main repository with Python 3.11+, Go, Buf and npm. The build retrieves dependencies online. The installation check uses the bundled wheels with package indexes and caches disabled. The build prints the manifest digest after the checks pass.

## Configure the two peers

For a new single-route deployment, run the following commands from each party's bundle. Start with a clean environment without daemon overrides. Choose fresh private directories and replace the loopback listen IP with a reachable address on the owner for a remote deployment. The helper only writes a new configuration. It never overwrites an existing directory.

```sh
# Owner with an existing service
python3 prepare.py owner "$HOME/aa-owner" --path /a2a \
  --upstream http://127.0.0.1:9000/rpc --listen /ip4/127.0.0.1/tcp/9100
bin/agentanycastd -config "$HOME/aa-owner/node.toml"

# Caller with the verified owner address including /p2p/OWNER_ID
python3 prepare.py caller "$HOME/aa-caller" --path /a2a --port 8100 --owner "$OWNER_ADDRESS"
bin/agentanycastd -config "$HOME/aa-caller/node.toml"
```

For an existing JSON-RPC service listening at the HTTP root, specify the full upstream URL with a trailing slash, for example `--upstream http://127.0.0.1:9999/`. Keep `--path /a2a` on both sides. Only the exact named route is exported. The caller cannot fetch the upstream agent card unless its path is granted separately. Keep the caller's configured endpoint pinned to the import even if the owner's card advertises its original loopback URL.

A completed task may carry the response in a status message or in an artifact. Inspect both before interpreting an empty artifact list as a missing result. Restarting the caller can preserve access through the journal, but restarting an in-memory owner can discard the task. Keep the original message ID and investigate an unavailable task with its owner before starting any new work.

For a relay-only setup, replace the owner's listen option with `--relay "$RELAY_ADDRESS"`. On the caller, use `--relay "$RELAY_ADDRESS" --owner "$OWNER_ID"`. Supply the relay's full TCP multiaddress and the owner's bare peer ID. This helper supports IPv4 TCP, Ed25519 peer IDs and a loopback IPv4 HTTP service. For MCP, choose the existing MCP upstream and use `--path /mcp` on both sides. The generated route denies all peers until you [grant access](#grant-and-revoke-access-without-restarting). For multiple routes or static configuration, follow the manual steps below.

First-time persistent key creation uses a private temporary file and a hard link on the same filesystem. Use local storage that supports hard links. A failure to persist a configured identity stops startup.

Start each daemon once with its own persistent key, then record its startup `PEER_ID` and `LISTEN_ADDR`. Exchange peer IDs through a trusted channel. Keep the existing service bound to loopback on the owner. Add one export per exact HTTP path to the owner's TOML config.

```toml
[[private_http.exports]]
path = "/a2a"
upstream = "http://127.0.0.1:9000/rpc"
allowed_peers = ["CALLER_PEER_ID"]

[[private_http.exports]]
path = "/mcp"
upstream = "http://127.0.0.1:9001/mcp"
allowed_peers = ["CALLER_PEER_ID"]
```

In the caller's TOML config, add one import per exact path. Paths on a shared loopback listener must all pin the same remote multiaddress, including the peer ID. Use the exact address and peer ID advertised by the owner. Configure the respective standard clients with `http://127.0.0.1:8100/a2a` and `http://127.0.0.1:8101/mcp`.

```toml
[[private_http.imports]]
listen = "127.0.0.1:8100"
path = "/a2a"
peer = "/ip4/OWNER_IP/tcp/OWNER_PORT/p2p/OWNER_PEER_ID"

[[private_http.imports]]
listen = "127.0.0.1:8101"
path = "/mcp"
peer = "/ip4/OWNER_IP/tcp/OWNER_PORT/p2p/OWNER_PEER_ID"
```

For a circuit relay, set these top-level options on the owner before the TOML tables. Keep relay client support enabled on the caller. Use the relay's reported address and replace each caller's `peer` entry with `/ip4/RELAY_IP/tcp/RELAY_PORT/p2p/RELAY_PEER_ID/p2p-circuit/p2p/OWNER_PEER_ID`. The owner logs `relay reserved` when it is ready.

```toml
enable_relay_client = true
relay_reservations = ["/ip4/RELAY_IP/tcp/RELAY_PORT/p2p/RELAY_PEER_ID"]
```

The relay defaults to 131072 bytes per direction across all streams on one circuit. Repeated small requests can exhaust it and interrupt an in-flight response. On a private relay, choose a positive `-circuit-bytes` budget appropriate to your traffic and capacity. For example, `-circuit-bytes 4194304` allows 4 MiB per direction. Check the owner's `relay reserved` log for the actual `byte_limit` and duration. Larger allowances increase potential bandwidth consumption. They still expire. After a 502 or truncated reply, resolve the original task before considering further action.

For a circuit-only deployment or test, set these top-level options on both peers:

```toml
listen_addrs = []
enable_hole_punching = false
enable_webtransport = false
```

For a private deployment, use explicit addresses and disable unused discovery and project services. Preserve each daemon's key when restarting or changing network addresses. To revoke a pairing, remove the peer from the route and restart the owner daemon. Keep a route only while at least one peer is allowed. The task service stays running separately across daemon restarts.

## Grant and revoke access without restarting

For a time-limited pairing, replace the static export above with the following owner-side entry. Use an absolute directory under the service account's private storage on a local filesystem. The account and anyone who can write its configuration or grants are trusted to administer access. Keep the daemon key and grant directory out of shared writable locations. Start the owner once with this configuration. A managed route initially denies everyone.

```toml
[[private_http.exports]]
path = "/a2a"
upstream = "http://127.0.0.1:9000/rpc"
grant_dir = "/absolute/private/directory/grants"
```

1. Set an absolute `key_path` in each configuration. Start each daemon with its own `-config`, without a separate `-key` override. On the caller, run `bin/agentanycastd pair identity -config caller.toml`. The command reads the existing key and prints only the public peer ID. Compare both identities with startup output and exchange them through a trusted channel. Configure the import as above.
2. On the owner, use the same service account, environment and configuration as the daemon. Check the local identity. Set `CALLER` to the verified caller peer ID. The following commands grant an hour of access and inspect the local policy.

```sh
bin/agentanycastd pair identity -config owner.toml
bin/agentanycastd pair allow -config owner.toml -path /a2a -peer "$CALLER" -ttl 1h
bin/agentanycastd pair status -config owner.toml -path /a2a -peer "$CALLER"
```

3. Verify an authorized task query from the caller. To withdraw access run the following command and verify a new query is denied.

```sh
bin/agentanycastd pair revoke -config owner.toml -path /a2a -peer "$CALLER"
```

The owner checks the authenticated peer, route, exact upstream URL and local expiration time on each new request. Reissuing allow replaces that peer's expiration. Status reports active, expired, absent or upstream_changed. The status command reads local policy only. It cannot verify network reachability, a running daemon's configuration or application permission. A missing, corrupt or inaccessible grant denies new requests. Keep the owner's clock accurate. After restoring a backup, review grants before enabling traffic to avoid restoring revoked access.

Grant changes apply to subsequent requests. They do not cancel admitted tasks or terminate open responses. Reauthorizing the same caller can allow access to its original task if the application still authorizes it. Use separate grants for other paths. Static `allowed_peers` and `grant_dir` cannot be combined on one route. Changing the route configuration still requires a restart. Keep the same trusted service on a loopback port, and revoke its grants before repurposing that endpoint.

With the preview installed, run `python -B pairing.py bin/agentanycastd --relay bin/agentanycast-relay` inside the bundle for an isolated rehearsal. Omit the relay option for direct TCP.

## Authorization and protocol behavior

- The exported route checks the authenticated libp2p peer ID. A request header cannot change the peer ID. The route is a service-level grant. Tools, tasks and resources still use the upstream application's permissions.
- The caller's listener is local to the machine. Local processes can access it and must be within its trust boundary. It requires the configured address as the HTTP Host and rejects browser Origin requests.
- Both sides accept GET, POST and DELETE on an exact path. Each export forwards to one configured loopback HTTP URL. An imported route cannot supply a different upstream host or path. There is a 16 MiB request limit. The effective data and time budget is lower when a relay applies its own circuit limits.
- HTTP requests and responses use HTTP/1.1 streams under `/agentanycast/private-http/0.1.0`. Application credentials pass through to the configured endpoint. The upstream A2A or MCP server remains responsible for verifying their scope, including the intended audience where applicable.
- The preview has verified A2A JSON-RPC 1.0 with explicit endpoint configuration and MCP 2026-07-28 Streamable HTTP in stateless mode. It preserves service-generated task and context IDs, the upstream task authority, and MCP resource URIs at each endpoint. With two MCP services, clients must keep the service endpoint alongside each returned URI.
- Transport setup can retry for up to ten seconds before a request is sent. A failure still reports an HTTP error. After an ambiguous submission, use the original service and task ID if available. The proxy does not resend HTTP requests or fail over to other services.

The preview assumes a user-configured endpoint. Agent Card discovery, invitation management, identity-provider deployments, and client/platform combinations beyond the published probe require separate verification. Existing native A2A peers can continue using their previous transport and RPC entry points.

### Implement a wire peer

Dial the configured libp2p peer and negotiate `/agentanycast/private-http/0.1.0` on a new stream. For a relayed route, the authenticated peer is the destination after `/p2p-circuit`. Send an origin-form HTTP/1.1 request for the exact exported path. Use standard HTTP body framing and include the query and any application credentials for that request. Read the HTTP response from the same stream. Open a new stream for the next request.

The owner uses the authenticated remote peer identity for its path grant and returns 403 for a route it has not granted to that peer. An allowed request reaches the configured upstream with the route's mapped path, original query and application credentials. Forward the upstream HTTP status, body and applicable end-to-end headers, including its authentication challenge. An exact route accepts GET, POST and DELETE. An unsupported method on an authorized route receives 405 with `Allow: GET, POST, DELETE`. The owner resolves an exact path to its preconfigured upstream before forwarding.

The independent test peer implements its own stream negotiation and HTTP parsing over libp2p and the Go standard library. The conformance probe runs it as both caller and owner, through direct TCP and a circuit relay. It exercises the basic request, response, credentials and route permissions on one host. For A2A JSON-RPC 1.0, the client sends `A2A-Version: 1.0` and `Content-Type: application/json`. Preserve the caller's version header on each hop. A missing header can cause the service to select an older protocol version.

Run `python -B independent_recovery.py .` inside the installed bundle. The probe sends raw JSON-RPC requests to an A2A SDK service with a SQLite task store. Between submission, answer and final read it recreates the service and both endpoints. It checks caller credential rotation, rejection of another subject, the original task and context, and the digest of the bundle manifest. The test peer accepts fixture credentials on the command line. Use only synthetic credentials. This test does not cover streaming, service-side idempotency or recovery of an active computation.

## Preserve individual user authorization through a shared gateway

Pair the daemon as a service peer. For user-scoped A2A access, the owner application additionally verifies the access token for its resource and binds tasks to the authenticated issuer and subject. The peer grant authorizes use of the route. The owner separately checks the user's scopes and ownership for task operations and artifact reads.

Use the Python SDK's `OAuthTokenIntrospection` with a trusted HTTPS introspection endpoint and resource-owned introspection credentials:

```python
from agentanycast.oauth_access import OAuthTokenIntrospection

validator = OAuthTokenIntrospection(
    https_client,
    endpoint=trusted_introspection_endpoint,
    issuer=trusted_issuer,
    audience="diagnostic-api",
    client_id=resource_client_id,
    client_secret=resource_client_secret,
)
subject = await validator.authenticate(access_token)
# Pass subject.identifier and subject.scopes to the application's policy.
```

The profile accepts an active bearer access token with a matching issuer and resource audience, a stable subject and a valid expiration. The application enforces permissions and ownership using `subject.identifier`, derived from issuer and subject together. The same subject retains its task scope after refreshing credentials. The helper calls the authorization server for each validation, so deployment behavior when the provider is unavailable and the latency of each validation should be included in the supported configuration. [OAuth token introspection](https://www.rfc-editor.org/rfc/rfc7662.html#section-2.2)

In the Keycloak probe, the issuer uses explicit protocol mappers for the resource audience and the subject returned by introspection. The resource client authenticates to the introspection service. For standalone deployments, keep agent signing keys separately provisioned and bind the verified application subjects to permissions. Rotate any legacy AgentAnycast identities derived from OIDC claims or a SPIFFE ID and replace their old grants. [Keycloak introspection endpoints](https://www.keycloak.org/securing-apps/oidc-layers)

### Apply separate authorization to MCP tools and resources

Choose a stable, caller-visible URL for the protected MCP resource. In this preview, `http://127.0.0.1:8101/mcp` is both the caller's endpoint and the exact OAuth resource audience. Configure the issuer to include that audience for MCP tokens and assign A2A its own audience. Configure the MCP application's advertised resource URL to match the caller's import, even though its upstream port is different. An alternate import address needs its own matching issuer and resource configuration.

On the owner, add a separate export for `/.well-known/oauth-protected-resource/mcp`, pointing to the same MCP server and granting the paired peer access. On the caller, import that metadata path with the same `listen` and `peer` as the `/mcp` import. The standard HTTP challenge provides the metadata URL and the metadata identifies the configured authorization server. [MCP authorization](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization)

Install the Python SDK with `mcp-http`. Create a separate `OAuthTokenIntrospection` validator for MCP with the exact resource URL as `audience`, the issuer's trusted HTTPS introspection endpoint and the MCP resource client's credentials. The introspection response needs a verified `client_id` for the calling OAuth client, along with the subject and the other required token claims. Pass this validator to the standard HTTP server:

```python
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer

from agentanycast.mcp_oauth import MCPTokenVerifier

server = MCPServer(
    "Diagnostics",
    auth=AuthSettings(
        issuer_url=trusted_issuer,
        resource_server_url="http://127.0.0.1:8101/mcp",
        validate_token_resource=True,
        required_scopes=["mcp:connect"],
    ),
    token_verifier=MCPTokenVerifier(mcp_validator),
)
# Register application tools and resource handlers before serving this app.
app = server.streamable_http_app(stateless_http=True)
```

Filter tool visibility by the current request's permissions. Enforce the same scope when a tool is called and check both resource scope and ownership when a result is read. The reference service keys results by verified OAuth client, issuer and subject, so refreshing credentials keeps access to the same user's results. Its probe provisions synthetic users and test grants in Keycloak. It exercises authenticated SDK calls and OAuth metadata with a fixed loopback URL. Interactive OAuth onboarding and other endpoint or issuer combinations require their own verification. [MCP tools](https://modelcontextprotocol.io/specification/2026-07-28/server/tools)

## Use the task CLI across restarts

Install the candidate Python SDK with its `a2a` extra. Configure the paired local HTTP import above and supply `AGENTANYCAST_A2A_TOKEN` through your credential manager. Use the same verified owner and service label, account identifier, optional `AGENTANYCAST_A2A_TENANT` and journal across restarts. These settings partition local records. The remote application verifies the token and authorizes each operation. Check the local import's peer and route before sending credentials.

```sh
export AGENTANYCAST_A2A_URL=http://127.0.0.1:8100/a2a
export AGENTANYCAST_A2A_SERVICE=OWNER_PEER_ID/a2a
export AGENTANYCAST_A2A_SUBJECT=YOUR_STABLE_ACCOUNT_ID
export AGENTANYCAST_A2A_JOURNAL="$HOME/.agentanycast/calls.sqlite"
agentanycast task submit release-42-check --text 'Run the diagnostic.'
agentanycast task pending
agentanycast task show release-42-check
agentanycast task answer release-42-response --reply-to release-42-check --text 'isolated runner'
agentanycast task show release-42-check
```

Use a fresh message ID for each new request and each answer. Save it before invoking the CLI. Text can also come from stdin with `--text -`. The example answer applies to the diagnosis fixture. Inspect the original question and permissions before answering. A service can define its own refusal message. The fixture recognizes `decline` and returns a rejected task.

Each process emits JSON for task responses. The service's pending list includes a local `replyTo` when the journal can associate the task with an acknowledged call. A null value means the current journal lacks that reference. Use the original journal and account. Query a lost acknowledgement with `task show MESSAGE_ID`. A nonzero exit with an unknown acknowledgement calls for read-only recovery against the original service. Repeating a recorded ID with the same input reads existing state, and a changed input conflicts. Save any direct message reply when received. The journal stores identifiers and a digest. Task artifacts remain with the service and appear in the returned task when available.

### Find a lost message ID offline

With the original service label, account, tenant and journal configured as above,
run `agentanycast task history`. No endpoint, token or running daemon is needed.
The command opens the existing journal read-only. It returns up to 50 references
in reverse submission order. Pass a non-null `nextBefore` as
`agentanycast task history --before MESSAGE_ID` for older entries. Check the
journal path and account scope if no references appear. Local filtering assumes
a private OS account. Protect the database and identifiers accordingly.

A local acknowledgement of `task` records acceptance, even for tasks that later
failed, expired or were canceled. For `unknown`, even a stored task ID on an
answer does not prove that the service received the answer. Restore the original
connection and use `agentanycast task show MESSAGE_ID` before taking action.
A `message` acknowledgement cannot restore the body of a direct reply.
Never infer non-execution from a missing entry or create a replacement request
just because a query failed.

To withdraw a pending request, run `agentanycast task cancel release-42-check` with its original message ID. The SDK equivalent is `await calls.cancel(message_id)`. The client checks the original task before sending CancelTask. It skips terminal tasks and queries the same service if the cancellation response is lost or inconsistent.

Only `cancellation=confirmed` reports CANCELED. A different terminal state returns `not_canceled` and a nonzero exit. Preserve any completed artifacts in that response. If the outcome is unconfirmed or the service is unavailable, check `agentanycast task show release-42-check` before deciding whether to request cancellation again. Cancellation does not undo external effects or prove that an application worker has stopped.

## Recover a submission with a lost acknowledgement

The Python SDK's `a2a` extra provides a SQLite call journal for a configured non-streaming A2A client. Open it with the verified owner service ID and the application's stable authenticated subject. The journal writes the message ID, scope, intent digest and available context or task ID before it sends. Use a journal file in an application-controlled directory.

```python
from agentanycast.a2a_recovery import A2ACallJournal

journal = A2ACallJournal(
    "invocations.sqlite",
    a2a_client,
    service_id="verified-owner-peer-id/a2a",
    subject_id="verified-application-subject",
)
result = await journal.submit(send_request)
if result.invocation.acknowledgement == "unknown":
    result = await journal.recover(send_request.message.message_id)
```

Retain the same message ID across restarts. Calling `submit` again with the same ID and intent returns the existing local record. Use `recover` to read the task from the same service. A lost initial response is recoverable when the service preserves a known context ID and lists a unique task whose history includes the original message ID. A lost follow-up response can be checked by reading the known task's history. An absent, truncated, ambiguous or inaccessible history leaves the acknowledgement unknown. A direct message reply is returned to the caller on the first call, and the journal retains its acknowledgement and context for inspection. The application can separately retain the response content. [A2A task queries](https://a2a-protocol.org/latest/specification/#313-get-task), [A2A message idempotency](https://a2a-protocol.org/latest/specification/#331-idempotency)

The default path provides local submission protection and read-only recovery. Application-level idempotency depends on the original service.

### Enable explicit retries for a verified owner service

Use `A2ASubmissionReceipts` from `agentanycast.a2a_receipts` with the A2A SDK's `DefaultRequestHandlerV2` and `a2a.plugins.sequential(...)`. Run it at the owner, using the same task authority as the ordinary A2A operations.

```python
from a2a.plugins import sequential
from a2a.server.request_handlers.default_request_handler_v2 import DefaultRequestHandlerV2
from agentanycast.a2a_receipts import A2ASubmissionReceipts

receipts = A2ASubmissionReceipts(
    "submission-receipts.sqlite",
    service_id=verified_service_id,
    authorize=authorize_submission,
    get_task=lookup_authorized_task,
    retry_window_seconds=3600,
)
handler = DefaultRequestHandlerV2(executor, task_store, agent_card, plugins=sequential(receipts))
```

`authorize_submission(request, context)` returns `AuthorizedIntent` after checking the authenticated subject, tenant, effective capability ID, contract version and constraints. `lookup_authorized_task(query, context)` applies the owner's current task access rules and returns the native task. The receipt scope is the configured service, authorized subject, tenant and A2A message ID. A request that changes effective intent conflicts with the receipt. Response history and the polling preference can change at the protocol level. Keep authentication and replay authorization in the owner and include every submission entry point covered by this guarantee.

The owner records a pending receipt before dispatch and associates the native task ID before sending the acknowledgement. Within the configured window, a matching request reads the authoritative task. If the owner stops before recording its task mapping, the receipt stays pending and callers can use the read-only recovery path where supported. The preview replays task references from unary A2A submissions. Direct replies are delivered on the original call.

For a pinned service whose receipt policy is verified, set `allow_idempotent_retry=True` on `A2ACallJournal` and call `retry_idempotent(send_request)` explicitly on a recorded unknown attempt. Use the original request and authenticated subject. The journal checks the intent and scope again. The owner applies its window and validates current access. A2A defines Send Message idempotency as a service option. [A2A message idempotency](https://a2a-protocol.org/latest/specification/#331-idempotency)

Choose a window long enough to include the original response as well as intended retries. `receipts.expire()` clears expired task mappings and keeps compact hashed receipt keys so an old message ID remains expired. Include the receipt database in the owner service's backup and coordinate its restoration with the application task store. Application-level side effects still require the application's own transaction or idempotency guarantees.

## Read a large artifact

### Fetch a file from the task CLI

For this optional preview convention the completed task has a unique `artifactId`, one URL part, and artifact metadata containing an integer `size` in bytes and a hex `sha256`. Both metadata fields are application conventions. Other A2A artifacts can still be inspected with `task show`.

Keep the [task configuration](#use-the-task-cli-across-restarts), journal and identity. Configure a separate authorized file route. Independently verify its owner, path and local binding. Set `AGENTANYCAST_ARTIFACT_TOKEN` through the credential manager for that route. The task token is never automatically reused for file reads. The exact absolute loopback URL must match the one in the artifact. Only use this mode when the service and caller agree on that mapping. For other mappings, use the SDK with the verified origin below.

```sh
agentanycast task show release-42-check
export AGENTANYCAST_ARTIFACT_URL=http://127.0.0.1:8100/artifact
agentanycast task fetch release-42-check --artifact-id "$ARTIFACT_ID" \
  --max-bytes 52428800 --output ./verified-release.bin
```

Select ARTIFACT_ID from the prior response and set a local byte budget. A new process queries the original task, reads only the selected file in 256 KiB ranges, and reports the task ID, length, SHA-256 and destination. A rejected request, size violation or digest mismatch leaves the destination untouched. Use a new path on a filesystem supporting hard links. No file is executed. A hash supplied by the service proves consistency with its description. Check an independently approved hash before trusting downloaded software. The 256 KiB requests require a sufficient relay quota including headers. The long release example uses 4 MiB per direction.

### Fetch with the Python SDK

Configure the artifact service as its own authorized origin. It may be a separate Private HTTP import or an independently reachable endpoint. Use a reference, byte length and SHA-256 from the task owner. The service must authorize each request and support byte ranges with identity encoding. [HTTP range requests](https://www.rfc-editor.org/rfc/rfc9110.html#name-range-requests)

```python
import httpx
from agentanycast.artifacts import download_artifact

async with httpx.AsyncClient(base_url=artifact_origin, headers=artifact_headers) as client:
    await download_artifact(
        client,
        reference,
        output_path,
        size=expected_bytes,
        sha256=expected_sha256,
    )
```

The SDK checks each range and publishes the destination after validating the whole file. Retryable transport failures retry the current read only. Restarting the downloading process starts a new download. A larger result can need many circuits, so an authorized data endpoint on a separate path can be preferable.

## Restore a service behind a replacement relay

1. Stop the old service and owner daemon. Take an application-consistent backup of the upstream task store, retained files, application configuration and credentials. Save the owner daemon's key, configuration and store separately. Preserve the caller's own identity and its original service, task and context references.
2. Restore the application and daemon state at the destination. Check file permissions before starting the new owner with the restored key. Restore the existing peer grants and adapt paths and loopback upstream URLs to the destination. Keep the old owner stopped while the restored identity is active.
3. Start the replacement relay. Update the owner's `relay_reservations` and each caller import to use the replacement address and relay peer ID. The owner peer ID in the circuit address stays the same. Check for the new reservation before calling the service.
4. Verify the authorized subject can query a known old task and read its retained result. If the application has a pending task, check the original follow-up and answer it using the same task and context. Verify out-of-scope subjects and peers are still denied.

For an A2A service, the application backup determines which tasks can be restored and what their states mean. Keep the caller-facing artifact endpoint stable or let the application resolve its references to a new authorized endpoint. Relay state is replaceable. For native tasks on an old daemon, stored tasks may lack artifact data. Save those artifacts at their authoritative source before upgrading if available. Private HTTP requires a profile-capable version on both peers.

## Reproduce

Use the pinned standard-client environment and build procedure in the [M0 baseline](m0-collaboration-baseline.md). Run the probes from the main repo:

```sh
"$m0_dir/standard/bin/python" tests/roadmap/private_http.py "$m0_dir/bin/agentanycastd"
"$m0_dir/standard/bin/python" tests/roadmap/path_cost.py "$m0_dir/bin/agentanycastd" \
  "$m0_dir/bin/agentanycast-relay" --count 100 --circuit-bytes 4194304
"$m0_dir/standard/bin/python" tests/roadmap/private_http.py "$m0_dir/bin/agentanycastd" \
  --relay "$m0_dir/bin/agentanycast-relay"
"$m0_dir/standard/bin/python" tests/roadmap/mcp_resource_ownership.py "$m0_dir/bin/agentanycastd"
"$m0_dir/standard/bin/python" -m pip install -e ../agentanycast-python
"$m0_dir/standard/bin/python" tests/roadmap/relay_recovery.py "$m0_dir/bin/agentanycastd" \
  "$m0_dir/bin/agentanycast-relay" --bytes 17825792 --timeout 240
"$m0_dir/standard/bin/python" -m pip install 'a2a-sdk[http-server,sqlite]==1.4.1'
"$m0_dir/standard/bin/python" tests/roadmap/service_migration.py verify \
  "$m0_dir/bin/agentanycastd" "$m0_dir/bin/agentanycast-relay"
"$m0_dir/standard/bin/python" -m pip install -e '../agentanycast-python[a2a]'
"$m0_dir/standard/bin/python" tests/roadmap/task_cli.py "$m0_dir/bin/agentanycastd"
"$m0_dir/standard/bin/python" tests/roadmap/task_cli.py "$m0_dir/bin/agentanycastd" \
  --relay "$m0_dir/bin/agentanycast-relay"
"$m0_dir/standard/bin/python" tests/roadmap/ambiguous_submission.py "$m0_dir/bin/agentanycastd"
"$m0_dir/standard/bin/python" tests/roadmap/ambiguous_submission.py "$m0_dir/bin/agentanycastd" \
  --relay "$m0_dir/bin/agentanycast-relay"
"$m0_dir/standard/bin/python" tests/roadmap/submission_receipts.py verify \
  "$m0_dir/bin/agentanycastd" --relay "$m0_dir/bin/agentanycast-relay"
```

The probes start independent daemons and upstream services on loopback. They check the actual connection addresses, A2A follow-up on the same task, MCP tool and resource reads, an unpaired peer, and revocation. The recovery probe stops and restarts the relay while the task awaits input, resumes the original task, and verifies the authorized download. The default result is 512 KiB and the command above selects 17 MiB. The migration probe closes the old upstream process, owner daemon and relay before restoring the application database and retained results on a new upstream process and relay identity.

The acknowledgement-loss probe stops the owner daemon while the A2A response is held. It repeats this for an initial message and a follow-up, then checks that the original task is recovered and each operation ran once.

The receipt probe kills the application service before and after it commits the task reference, reopens the same receipt database, and checks retries, changed intent, current authorization and expiry.

The OAuth probe needs a local Docker engine, access to the pinned Keycloak image and a host home directory that the engine can bind-mount. It provisions a temporary realm and local TLS endpoint exclusively for the probe.

```sh
"$m0_dir/standard/bin/python" tests/roadmap/oauth_isolation.py "$m0_dir/bin/agentanycastd" \
  --relay "$m0_dir/bin/agentanycast-relay"
"$m0_dir/standard/bin/python" -m pip install -e '../agentanycast-python[a2a,mcp-http]' 'mcp==2.3.0'
"$m0_dir/standard/bin/python" tests/roadmap/mcp_oauth_isolation.py "$m0_dir/bin/agentanycastd"
"$m0_dir/standard/bin/python" tests/roadmap/mcp_oauth_isolation.py "$m0_dir/bin/agentanycastd" \
  --relay "$m0_dir/bin/agentanycast-relay"
```

The candidate build script also builds `profile_peer`. Run the independent wire test in both transport modes:

```sh
"$m0_dir/standard/bin/python" tests/roadmap/profile_interop.py \
  "$m0_dir/bin/agentanycastd" "$m0_dir/bin/profile_peer"
"$m0_dir/standard/bin/python" tests/roadmap/profile_interop.py \
  "$m0_dir/bin/agentanycastd" "$m0_dir/bin/profile_peer" --relay "$m0_dir/bin/agentanycast-relay"
```
