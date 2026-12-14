# Private HTTP interoperability peer

This is a loopback test program for the [Private HTTP preview](../../../docs/private-http-profile.md#implement-a-wire-peer). It uses libp2p and Go's standard HTTP parsing directly. It does not import AgentAnycast gateway code, generated RPC bindings, application executors or project SDKs. Its module and checksum file allow the peer to be built without adjacent project repositories.

Use Go 1.25 or later. Run these commands from this directory and put the binary outside the preview bundle.

```sh
out="$(mktemp -d)"
GOWORK=off go build -mod=readonly -o "$out/profile_peer" .
GOWORK=off go mod verify
GOWORK=off go list -deps -f '{{with .Module}}{{.Path}}{{end}}' . | sort -u
```

## Test a direct implementation without the SDK or daemon

The [standalone driver](conformance/main.go) uses only Go's standard library.
It embeds [eight JSON cases](conformance/cases.json). Keep those two files
together to build the driver separately with `go build -o check main.go`.
Use the peer built above for one side and a compatible executable for the
other. With both sides set to the reference peer this is a harness self-test.

```sh
GOWORK=off go build -mod=readonly -o "$out/check" ./conformance
"$out/check" --caller "$out/profile_peer" --owner "$out/profile_peer"
```

To check a separate owner replace the last argument with its adapter path.
To check a caller replace the first executable argument. A preview daemon can
serve as owner directly with `--owner "$BUNDLE/bin/agentanycastd" --node-owner`.
Use trusted foreground executables only, in a clean environment without daemon
configuration overrides. These tests create temporary identities and a local
HTTP fixture on the test machine. The fixture handles DELETE in memory.

### Executable contract

Each adapter owns its key-file format. Use a fresh process for each command.
Write diagnostics to stderr and only the specified output to stdout.

| Arguments | Required behavior |
|---|---|
| `key FILE` | Create an identity at a fresh path and print the libp2p peer ID. The caller gets a second identity for the unpaired case. |
| `export FILE ALLOWED_ID UPSTREAM` | Owner grants only the named caller access to /handoff, maps it to the given upstream URL, and prints a newline-terminated /ip4/127.0.0.1/tcp/PORT/p2p/ID address when ready. Keep running until the driver stops the process. |
| `request FILE ADDRESS METHOD PATH TOKEN` | Caller opens the specified peer stream, passes the literal query and a Bearer credential, and sends stdin as the POST body. Print one result object, even on HTTP errors. |
| `a2a FILE ADDRESS METHOD PATH TOKEN` | Same invocation with Content-Type application/json and A2A-Version 1.0. This tests header forwarding only. |

For example, the caller reports an HTTP challenge like this.

```json
{"status":401,"body":"","challenge":"Bearer realm=\"fixture\"","allow":"","connection":"/ip4/127.0.0.1/tcp/12345"}
```

Return the actual remote transport multiaddress with or without its peer suffix.
The driver checks HTTP status, upstream call counts, credentials, path, query,
body, A2A version and applicable response fields. It expects the profile's
exact Allow value on 405. The fixture returns the text `release evidence received`
on 200 and 201. Each invocation and owner startup has a 15-second limit.

The driver prints one JSON report. Match `vectorsSha256` against the bytes of
cases.json before comparing different runs. Require exit 0, `passed: true` and
all eight case IDs. Exit 1 indicates a failed test or setup. Invalid usage exits
2. A startup error can leave the case list empty. A result covers only the pair
of executables under test. It says nothing about A2A application behavior,
relays, real networks or independent adoption.

## Test both directions and recovery with the preview

Set `BUNDLE` to the absolute path of an installed preview directory and activate the matching offline Python environment. Run both transport checks and the four recovery cases.

```sh
python -B ../profile_interop.py "$BUNDLE/bin/agentanycastd" "$out/profile_peer"
python -B ../profile_interop.py "$BUNDLE/bin/agentanycastd" "$out/profile_peer" \
  --relay "$BUNDLE/bin/agentanycast-relay"
python -B ../independent_recovery.py "$BUNDLE" --peer "$out/profile_peer"
```

The recovery probe needs one local service port and one local import port per phase. It creates its own fixture identities, rebuilds the A2A service around a persistent task store, and alternates which side runs the independent peer. Each successful JSON record contains the task ID, actual path type, peer role, two observed executions (one submission and one answer), and the digest of the local manifest. Any assertion failure exits nonzero. The service uses the standard A2A SDK. The raw JSON-RPC requester and the private wire implementation are separate from the SDK convenience clients.

The peer is deliberately limited to the test route `/handoff`, a single allowed caller per export and short requests. Its CLI handles synthetic credentials in process arguments. Do not use it with real credentials or expose it as a production gateway. The executable does not implement transport-independent business retries. On a circuit it may repeat connection establishment within a ten-second deadline, before sending a request.

The source and test scripts in this repository have the [repository license](../../../LICENSE). Runtime components have their own source repositories and licenses. See [node](https://github.com/AgentAnycast/agentanycast-node/blob/a09660a7884061c0e4fb1c531458406e80d0b3d9/LICENSE) and [relay](https://github.com/AgentAnycast/agentanycast-relay/blob/f528ce3ec06c6f4836107cf9fe2afe913f99d599/LICENSE). Third-party dependencies are listed in [go.mod](go.mod) and [go.sum](go.sum).
