# Follow a job beyond the agent service

Run `python3.14 -I exercise.py` here with the standard library. Compare the 18 lines with [the recorded observations](../../tests/roadmap/evidence/jobs.jsonl). The test uses local subprocesses, synthetic identifiers and temporary stores.

- `ci.py` owns the durable job ledger. `broker.py` supplies the restricted process interface. `bridge.py` connects this independent store to the service examples.
- `exercise.py` injects late visibility, a lost response, a missing job, ambiguous matches and withdrawn access. A pair of matching jobs is deliberately seeded in one case. Reconciliation must never create a third.
- `assessment.py` checks the returned reference, target digest, snapshot, coverage and age. A verified regression can support a rollback recommendation. Only an authorized release owner can adopt it.

Preserve the original operation number when consulting CI. A receipt alone cannot prove the job ran. When an approved baseline already covers one comparison, one additional check can suffice. No real CI, deployment or rollback is performed.

[Review the external handoff observations](../../tests/roadmap/evidence/external-handoff.jsonl).
