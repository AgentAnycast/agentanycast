# AgentAnycast roadmap

**December 2026 · Engineering preview.** Connect independently operated agents so that a user can delegate useful work, leave, change direction and return through a different assistant. Each team keeps its own identity, access controls and business records.

[Choose an entry point](https://agentanycast.io/docs/overview) · [Review the evidence](m0-collaboration-baseline.md) · [Run the examples](../examples/) · [Trial worksheet](delegation-trial.md)

## Decisions

1. **Connect existing systems first.** Use an authorized endpoint and an existing work tracker when available. Keep the Go peer runtime and self-hosted relay available for missing network paths.
2. **Separate relationships from authority.** Reuse verified partner settings. Require a current decision for every new delegation. A connection, a conversation and a receipt confer no permission.
3. **Keep intent with the work owner.** Carry the purpose, target, acceptance conditions, deadline and decision maker through a stable reference. Refresh on open. Expose only permitted facts to an assistant.
4. **Verify before repeating.** Retain operation identifiers through transport failures. Look up a remote job independently. Acknowledge an unknown outcome when the evidence is incomplete.
5. **Make adoption reversible.** Each layer should work without an AgentAnycast operator. Preserve a read-only path back to the original task.

## Execution queue

Each stage below has a local implementation or controlled study. [C41–C88](../tests/roadmap/cooperation-cases.csv) define the expected outcomes. These gates describe engineering behavior. Separate operational gates follow.

| Stage | Question and implementation | Evidence |
| --- | --- | --- |
| S0–S5 | Can two assistants resume a known service task with short history? Compare native tickets, A2A, optional receipts and a private journal. Test independent owners and revoke access. | [Compatibility exercise](../examples/14-private-compatibility/) |
| S6 · C41–48 | What does an assistant lose when a chat closes? Hold remote state constant and vary the goal, ticket and approval. | [Purpose experiment](m0-collaboration-baseline.md#s6-purpose) |
| S7 · C49–58 | How can two parties agree? Verify subject and offer, compare terms, accept or decline, revoke and re-invite. Test a second assignment without approval. | [Partner walkthrough](../examples/15-partnership/) |
| S8 · C59–64 | How does a new assistant find the exact work? Bind assignment, principal and current ticket. Test missing references and conflicting snapshots. | [Handoff](m0-collaboration-baseline.md#s8-resume) |
| S9 · C65–72 | When may it act? Recheck the question, permission, outgoing content and budget. Reserve once and test withdrawal before and after acceptance. | [Host boundary](../tests/roadmap/continuity-guide.md) |
| S10 · C73–82 | Did a separate job run and can the result be used? Reconcile the original ID, target, snapshot, evidence lifetime and decision. | [Job exercise](../examples/16-independent-job/) |
| S11 · C83–85 | What does each extra layer add? Compare five paths, test disclosure limits in a second use case and separate model advice from authorization. | [Decision study](../examples/17-decision-study/) |
| S12 · C86–88 | Can a team install and leave safely? Separate the report checker, job samples and client. Freeze restored state and verify before enabling writes. | [Upgrade and removal](m0-collaboration-baseline.md#s12-preview) |

## Acceptance

The next gates remain open. Collect evidence separately for each gate before expanding the public support claim.

1. **Independent setup.** Give an operator only the guide and the selected component. Record install time, first successful outcome, every intervention and cleanup. If setup requires maintainer credentials or undocumented steps, revise the guide and repeat.
2. **A second team and real work.** Choose a bounded task the caller cannot complete alone. Write the acceptance decision beforehand. Compare the original workflow on the same inputs. Track both parties’ effort across first use and repeat use. Keep failed and uncertain outcomes in the denominator.
3. **A real handoff.** Replace the assistant without its chat. Change the target once, withdraw an approval once and leave the request unchanged once. Verify the current ticket, independent job count and owner decision in every case.
4. **Independent networks.** With authorization from both owners, compare an existing route, direct peers and a self-hosted relay. Record route, interruption, recovery and teardown. Stop on an unexpected disclosure, duplicate job or stale write.
5. **Support decision.** Publish the exact component versions, operator costs, upgrade and rollback evidence, known gaps and reproducible observations. Retain only layers that improve a real decision or reduce effort without weakening controls.

## Maintenance

Keep SDK and daemon versions explicit. A source checkout may contain capabilities absent from registry packages. Test old clients against protected records, preserve an independent operation log for recovery and keep new write paths opt-in. Keep unavailable optional integrations read-only. Resolve outstanding CI, dependency and operational issues before treating a combination as production-ready.

## Older review

The [independent review](roadmap-independent-review.md) explains why the project prioritizes user intent, bilateral cooperation and evidence over adding more transports. The [private HTTP profile](private-http-profile.md) specifies the optional network path.
