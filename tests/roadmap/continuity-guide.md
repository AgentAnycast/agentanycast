# Operator guide for the collaboration preview

Tested on macOS arm64 with CPython 3.14. The Node owner and read-only example use Node 25. Use a private, empty directory. Verify each archive against an independently trusted SHA-256 digest before extraction, then run `shasum -a 256 -c SHA256SUMS` inside it. These are locally built evaluation archives. Public registry versions alone cannot identify a matching build.

## Choose one component

- **Reports only.** In intent-check, run `python3.14 -I cooperation_check.py --external external-handoff.jsonl` and `python3.14 -I cooperation_check.py intent-handoff.jsonl`. Each report must cover 20 cases for each owner. This checks the report, not the actual service. In a source checkout the reports live in `tests/roadmap/evidence`.
- **Job owner.** In intent-jobs, run `python3.14 -I examples/16-independent-job/exercise.py`. Its 18 synthetic cases include a deliberately ambiguous pair of jobs. Recovery must not add another.
- **Host.** In intent-client, install the offline wheels in a new environment. Keep the credentials and test data separate from production.

```sh
umask 077
python3.14 -m venv ../intent-env
p="$PWD/../intent-env/bin/python"
"$p" -I -m pip --isolated install --no-index --no-cache-dir --find-links wheels --require-hashes -r requirements.txt
"$p" -I -m pip check
../intent-env/bin/agentanycast partner --help
../intent-env/bin/agentanycast work --help
```

## Exercise a handoff

Extract intent-jobs and intent-check alongside intent-client. Run from intent-client. The test uses disposable identities on loopback. C60 switches assistants, C43 changes the target and C70 and C71 withdraw permission at different points.

```sh
cd ../intent-jobs
../intent-env/bin/python -I tests/roadmap/intent_handoff.py --external > ../observed.jsonl
python3.14 -I ../intent-check/cooperation_check.py --external ../observed.jsonl
```

## Configure a trusted host

Use `tests/roadmap/intent_handoff.py` in the jobs kit as the executable example. A process that can edit host files or use the credentials directly can bypass these constraints. Never accept endpoint, CA, path or authorization choices from a prompt or remote message.

1. Supply `AGENTANYCAST_A2A_SERVICE`, `AGENTANYCAST_A2A_SUBJECT`, optional `AGENTANYCAST_A2A_TENANT`, `AGENTANYCAST_A2A_URL` and fresh `AGENTANYCAST_A2A_TOKEN` for the same principal. Use a host-controlled loopback endpoint. Pin HTTPS with `AGENTANYCAST_WORK_CA`. Set `AGENTANYCAST_WORK_IDENTITY=user` only for verified user authentication. For receipt mode configure `AGENTANYCAST_WORK_GRANT` from PROFILE.md.
2. If needed, use PARTNER.md to verify the offer through an existing trusted channel. The relationship does not approve a job.
3. Give every delegation separate absolute `AGENTANYCAST_WORK_FILE` and `AGENTANYCAST_WORK_AUTHORITY` paths. Use 0700 directories and 0600 files. Use `agentanycast.continuity.write_record` for the assignment, ticket and permit. Bind subject, scope, work and delegation IDs, original target, purpose and optional budget. A partner binding also pins identity, reference, binding, terms and trusted source and journal paths.
4. The owner maintains the current revision, decision, target, purpose, acceptance tests, approver and deadline. `issue_view` takes already verified fields and a read response. It does not fetch GitHub or decide who may approve. Keep external snapshots read-only unless the local authority actually controls the latest state.
5. The approver binds one action to assignment and ticket digests, exact outgoing text, expiry, withdrawal state, units, cost and balance. Include the current remote revision for replies and cancellations. Use `agentanycast.partnership.digest` and pass the prior revision as `previous` on update. A lost response never restores budget. Allocate any shared budget upstream.
6. Default to reads. Allow a comma-separated subset of `start,answer,cancel` via `AGENTANYCAST_WORK_TOOLS`. Set `AGENTANYCAST_WORK_WRITER=coordinated` only if all writers participate. Run `python -I -m agentanycast_mcp.paired --work` with individual `--allow submit`, `--allow answer` or `--allow cancel` grants as needed. Receipt mode in the example excludes cancellation.
7. Read `agentanycast work status`. Compare remote state with `continuation` and `next`. Supply approved text on stdin to `agentanycast work answer --revision REVISION` only for the current question. A read-only alternative is `node read-work.mts /absolute/path/to/intent-env/bin/python`. Reopening refreshes facts. There is no background notification or automatic retry.

## Restore or remove

Stop every writer and isolate credentials before restoring. Keep a separate list of operations, approvals and withdrawals. Call `freeze_restore(path)` before opening the restored copy. Only call `finish_restore(path, operations, revision=...)` with the independently verified ordered operation IDs and current ticket revision. If anything is missing, keep writes disabled and reconcile at the original system. A successful restore clears old permits. Backup rollback is not detected automatically.

Older clients cannot open protected records. Use the original service UI for fallback. Leave legacy records in their original mode and start a separate delegation for new constraints.

Revoke access at the service, end the local agreement and reconcile outstanding work. Keep required audit records. Stop the adapter, remove host grants, environment settings and the dedicated environment. Keep the original ticket and service intact. Delete temporary files only after retention permits. Uninstallation cannot recall downloaded results or completed work.
