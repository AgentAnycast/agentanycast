# Agree on a capability before sending work

The service owner offers a comparison within a limited budget. Both sides already know how to authenticate each other. Run this first check from the parent of the agentanycast and agentanycast-python repositories with Python 3.14. It uses two private files and no business service.

```sh
python3.14 -I agentanycast/examples/15-partnership/compare.py | diff -u agentanycast/tests/roadmap/evidence/partnership.jsonl -
```

## Configure the owner

Use the matching intent-client preview. Point `AGENTANYCAST_PARTNER_CONFIG` at a private JSON file (0600 in a 0700 directory). The example simulates both parties under one local account. Each real party would control its own store and require a trusted live source for `Partnership.current`. Offline copies cannot confirm an active grant.

Choose a new absolute source path per offer, a verified trust alias and a future Unix expiry. Store no keys in this offer.

```json
{
  "role": "provider",
  "identity": {"service":"partner","trust":"issuer","subject":"release","tenant":"sdk","capability":"compare"},
  "terms": {"purpose":"compat","input":"versions","output":"counts","limit":2,"unit":"checks","receipt":true,"contact":"maintainer","version":"v1"},
  "expires": 1800000000,
  "manual": true,
  "source": "/private/example/owner.db"
}
```

Run `agentanycast partner publish`. Share only the reference over the existing verified channel. For manual approval use `agentanycast partner approve --ref REF`. Use `withdraw` for revocation. Change terms and use `publish --ref OLD_REF` to replace an offer with a fresh reference.

## Configure the caller

Set `role` to `caller`. Verify `identity` and `source` independently. Choose a separate local `journal` and put the complete desired terms in `requested`. Optional `find` filters verified local directory entries by tenant, subject, capability and output. Ask an operator to resolve multiple matches.

1. Run `agentanycast partner inspect --ref REF`. Review the requested and offered values in `changes`.
2. Run `agentanycast partner accept --ref REF --review REVIEW` or substitute `decline`. If confirmation is lost, inspect the same reference. Recheck any changed request.
3. Approve the specific ticket separately. A second ticket needs a separate permit.
4. Use `pause --ref REF` to stop locally. Inspect again before resuming. Use `end --ref REF` to retire the reference. Check outstanding jobs with the other party before clearing any journal.

## Watch a handoff

From this example directory in the source checkout, use the matching installed preview interpreter. Run `python -I reopen.py`. Ticket W17 changes from build X to Y while the remote question still refers to X. Read the new recommendation before replying.

Run `python -I agreement.py` for an end-to-end local exercise. The caller wants two checks and the owner allows one. An unsuitable baseline yields a refusal. A suitable baseline without approval leaves the job waiting. With both conditions satisfied, a single job runs. The three job counts are 0, 0 and 1. The exercise closes access and never performs a release.
