# What the collaboration preview demonstrates

**Local engineering evidence · December 2026.** All services and approvals in the handoff experiments were controlled fixtures. No independent operators, production CI, separate physical devices or public network acceptance are represented here.

[Case definitions](../tests/roadmap/cooperation-cases.csv) · [Raw observations](../tests/roadmap/evidence/) · [Decision criteria](development-roadmap.md#acceptance)

## Reproduce the portable checks

From the repository root with CPython 3.14, run the following without installing an SDK.

```sh
cd tests/roadmap
python3.14 -I cooperation_check.py evidence/intent-handoff.jsonl
python3.14 -I cooperation_check.py --external evidence/external-handoff.jsonl
python3.14 -I ../../examples/16-independent-job/exercise.py
```

The first two commands validate saved reports. Each expects 40 outcomes, covering the same 20 cases against Python and Node owners. They check decisions and counts, including missing, duplicate and extra actions. The third runs an independent job exercise. None certifies an external service.

## Work record

The [existing-service exercise](../examples/12-existing-service/) uses an authorized route and a private local journal. The [compatibility comparison](../examples/14-private-compatibility/) separates finding an A2A task from proving what was accepted under limited history. The earlier client can reopen the task but cannot infer a user's current intent from the journal alone.

## S6 purpose

[Controlled observations](../tests/roadmap/evidence/purpose.jsonl) cover two service implementations, eight goals, three evidence conditions and a second set of variants. When only the waiting task was visible, all 16 original cases were ambiguous. The ticket made four actionable. With the current authorization information 14 could be resolved. These are constructed cases, not measured adoption rates.

## S7 agreement

[Partner comparison](../tests/roadmap/evidence/partnership.jsonl) and [negotiation exercise](../tests/roadmap/evidence/agreement.jsonl). A trusted introduction and owner decision remain necessary. Reuse known partners when the existing system already handles introductions. A separate invitation adds a step. Invalid baseline, missing approval and valid approval produced 0, 0 and 1 jobs respectively.

C49–58 cover wrong principal, stale offers, duplicate acceptance, disagreement on limits, reduced capability, suspension, replacement and a second task. See [the role configuration](../examples/15-partnership/).

## S8 resume

[Read W17](../tests/roadmap/evidence/intent-reopen.txt). The updated build invalidates the old answer. The service still reports its waiting question. C59–64 cover ambiguous references, same-subject handoff, a legacy record, model conflicts and current authority.

S9 adds pre-send checks. C65–72 separate read, answer and cancellation rights. Each [local](../tests/roadmap/evidence/intent-handoff.jsonl) and [external-job](../tests/roadmap/evidence/external-handoff.jsonl) group recorded 12 sends after the change, including two denied in flight. Ten completed jobs ran two checks each. Withdrawal after acceptance stops local continuation while retaining the remote fact.

The host tests also withdraw permission at three boundaries for start, answer and cancel. The receipt example does not expose cancel. A trusted host must mediate all writers. Independent service and host transactions can still race.

## S10 job

[18 job observations](../tests/roadmap/evidence/jobs.jsonl). C73–76 test loss before and after acceptance, delayed visibility, missing and ambiguous records, revoked rights and read-only recovery. C77–82 test build digest, environment, expiry, missing coverage, regression and inconsistent references. The external process has its own ledger. A matching service receipt does not establish execution. The fixture produces recommendations without deploying anything.

## Knowledge reuse

[C83–85](../tests/roadmap/evidence/knowledge-intent.jsonl) reuse the agreement for a limited comparison of approved dependency snapshots. The sample has four right-only entries and nine different digests for identical versions. The owner rejects a changed snapshot and prevents disclosure beyond permitted counts.

## S11 study

The [five-path study](../tests/roadmap/evidence/path-study.jsonl) uses two owners and five failure modes per path. The four main approaches each reach eight rollback recommendations and two unknown outcomes. Both receipt paths additionally identify exact accepted input in six cases each. Work without a receipt illustrates how short history limits recovery. The data do not establish lower labor cost or better final decisions for the full stack.

The [advisor study](../tests/roadmap/evidence/decision-study.jsonl) and [24 goal variants](../tests/roadmap/evidence/intent-variants.jsonl) use synthetic inputs. In the latter run, a local Apple Foundation Models configuration returned unknown for every variant, including six permitted continuations. The structured host matched the expected decisions in all 24 cases. This test shares assumptions with the implementation. It does not support general claims about model reliability.

## S12 preview

Follow the [operator guide](../tests/roadmap/continuity-guide.md). The locally built macOS arm64 candidate separates the client, report validator and independent job examples. The SHA-256 of the English candidate's SHA256SUMS is `3a2fdf2540965d79927fbf5501a809b76e00a62158b3e72ebd85b4902eaf6b33`. These local archives are not published registry artifacts.

- [C86 and C87](../tests/roadmap/evidence/intent-upgrade.jsonl). Freeze restored state before use. Reconcile operations against an independent source and clear old permits. Legacy clients cannot read or answer protected records. Automatic detection of every rollback is outside the tested boundary.
- [C88 and removal](../tests/roadmap/evidence/intent-removal.jsonl). End the agreement and revoke access at the source. Reinstallation cannot reuse the stale offer when the current revocation is available. The native service remained queryable by an authorized user after removal and denied access after revocation.
- The local engineering run covered 437 Python tests outside integration, 43 MCP tests, 103 TypeScript tests and 21 main repository tests. [Compatibility](../tests/roadmap/evidence/compatibility.jsonl) and [control](../tests/roadmap/evidence/controls.jsonl) observations preserve earlier comparisons. Local tests, hosted CI and field acceptance have different scopes.
