# Compare five ways to continue the same job

Use the [operator guide](../../tests/roadmap/continuity-guide.md) and set PY to the isolated preview interpreter. Run here with the original platform lockfiles from the sibling workspace. The knowledge exercise needs those exact inputs.

```sh
"$PY" -I paths.py
"$PY" -I knowledge.py
```

The [50 observations](../../tests/roadmap/evidence/path-study.jsonl) compare a ticket and CI, plain A2A, a receipt, Work with a receipt and Work without a receipt. Each path faces the same five failures with two owners. The four primary paths yield the same final recommendations. Receipts add evidence of accepted input. The fifth path illustrates what short task history leaves unknown.

The knowledge exercise limits disclosure to approved dependency differences. Changing the snapshot invalidates old evidence. It does not grant access to private logs.

## Optional local model study

Use a supported macOS host, Xcode 27 and an available Foundation Models model. Compile only the supplied advisors. They receive synthetic observations and never authorize writes.

```sh
dir=$(mktemp -d)
xcrun swiftc -parse-as-library Choice.swift -o "$dir/choice"
xcrun swiftc -parse-as-library Goal.swift -o "$dir/goal"
python3.14 -I study.py "$dir/choice"
python3.14 -I goal_variants.py "$dir/goal"
```

Treat the [advisory results](../../tests/roadmap/evidence/decision-study.jsonl) and [goal variants](../../tests/roadmap/evidence/intent-variants.jsonl) as observations on one configuration. Independent evaluation is still needed.
