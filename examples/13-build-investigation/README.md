# Investigate a mismatched offline build

An assistant compares a candidate wheel against the expected release. A matching filename can conceal a different SHA-256. An artifact built for a different platform may fail tag validation. Verify the approved target wheel with the same offline check and never publish or overwrite a cache during the trial.

Use the original pinned client and work archives for macOS and the Linux wheel set in the sibling dist directory. From the main repository set PY to the matching Work interpreter. The first command exercises the rule baseline. The optional second run requires an available local Apple model and Xcode 27. Compile the supplied source yourself.

```sh
"$PY" -B tests/roadmap/build_investigation.py
D=$(mktemp -d)
DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer xcrun swiftc -parse-as-library examples/13-build-investigation/Choice.swift -o "$D/choice"
"$PY" -B tests/roadmap/build_investigation.py "$D/choice"
```

Record unknown outcomes, refusals and timeouts separately. The host simulates preapproval. A comparison on constructed failures cannot establish setup savings or real incident frequency.
