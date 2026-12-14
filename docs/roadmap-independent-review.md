# Independent review of the connection strategy

This is the public summary of the design review that informed [the roadmap](development-roadmap.md). The subsequent [local measurements](m0-collaboration-baseline.md) are project experiments. They have not been independently reproduced in the field.

## Where the original design falls short

- A reachable peer can still be the wrong party. A route says nothing about tenant, authority, scope or whether an offer meets the request.
- A remote task may still request input after its owner changes direction. A transcript cannot determine what the user wants now.
- A lost acknowledgment leaves more than one plausible state. The transport cannot prove a downstream job ran. An accepted input cannot prove a result is usable.
- An additional runtime, journal or credential can cost more than the work it saves. A team with a reliable task system should be able to adopt only a check or a small adapter.

## Design tests

| Challenge | Expected behavior |
| --- | --- |
| A service offers half the requested checks | Explain the difference and require an explicit decision |
| An assistant switches during a waiting task | Reopen the exact ticket and refresh current permission |
| A release moves to a new build | Preserve the previous request and block stale writes |
| An owner accepts before the response is lost | Consult the original record and external job ledger |
| The owner exposes only counts | Reject a request to disclose private logs |
| The client is removed | Keep the original work accessible under its own policy |

## What could change the recommendation?

If a native ticket and CI system can answer the same questions at lower cost, prefer that path. If independent teams repeatedly need evidence of exact accepted inputs, prioritize the small receipt profile. Introduce a network component only where a route is missing. Measure installation, repeat use, support burden and retirement before expanding the supported surface.
