"""Compare a preconfigured bilateral channel with an expiring proposal.

Run with python3.14 -I. Both adapters read the same authenticated local fixture.
"""

import json
import runpy
import tempfile
import time
from pathlib import Path

api = runpy.run_path(
    str(
        Path(__file__).resolve().parents[3]
        / "agentanycast-python/src/agentanycast/partnership.py"
    )
)
identity = {
    "service": "partner",
    "trust": "issuer",
    "subject": "release",
    "tenant": "sdk",
    "capability": "compare",
}
terms = {
    "purpose": "compat",
    "input": "versions",
    "output": "counts",
    "limit": 2,
    "unit": "checks",
    "receipt": True,
    "contact": "maintainer",
    "version": "v1",
}


def trial(base, mode, limit):
    log = []
    terms_now = dict(terms, limit=limit)
    live = api["Provider"](base / "owner")
    expires = int(time.time()) + 360
    # As in an existing service, authorization already exists in both arms.
    ref = live.publish(identity, terms_now, expires)
    log.append("owner:configure")
    if mode == "invite":
        log.append("owner:share-ref")
    caller = api["Partnership"](base / "caller", identity, live.current)

    def review():
        log.append("caller:preview")
        if mode == "invite":
            return caller.check(ref, requested=terms)
        offer = live.current()
        if (
            offer["identity"] != identity
            or offer["state"] != "active"
            or offer["expires"] <= time.time()
        ):
            return {"state": "denied"}
        return {
            "state": "negotiate" if offer["terms"] != terms else "configured",
            "terms": offer["terms"],
        }

    first = review()
    assert first["terms"] == terms_now
    if limit == 1:
        assert first["state"] == "negotiate"
        log.append("caller:decline")
        if mode == "invite":
            assert (
                caller.check(
                    ref, action="decline", expected=first["review"], requested=terms
                )["state"]
                == "ended"
            )
        outcome = "declined"
    else:
        log.append("caller:confirm")
        if mode == "invite":
            assert (
                caller.check(
                    ref, action="accept", expected=first["review"], requested=terms
                )["state"]
                == "linked"
            )
        second = review()
        assert second["state"] == ("linked" if mode == "invite" else "configured")
        if mode == "invite":
            assert second["work"] == "approval"
        outcome = "reused"
    live.decide(ref, "withdraw")
    log.append("owner:withdraw")
    assert review()["state"] == "denied"
    return {
        "mode": mode,
        "limit": limit,
        "outcome": outcome,
        "steps": log,
        "localJournal": (base / "caller").exists(),
    }


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Assertions required")
    for mode in ("existing", "invite"):
        for limit in (2, 1):
            with tempfile.TemporaryDirectory() as d:
                print(json.dumps(trial(Path(d), mode, limit), sort_keys=True))
