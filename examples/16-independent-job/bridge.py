"""Owner-side fixed compatibility adapter for a provisioned local job."""

import json
import os
import subprocess
import sys
from pathlib import Path

if __name__ == "__main__":
    config = json.loads(Path("business.json").read_text())
    if sys.stdin.read() != config["grant"]:
        raise ValueError("Wrong job binding")
    p = subprocess.run(
        [sys.executable, "-I", Path(__file__).with_name("broker.py")],
        cwd=os.environ["FIXTURE_SERVICE_HOME"],
        text=True,
        capture_output=True,
        input=json.dumps(
            {"action": "submit", "spec": config["spec"], "key": config["key"]}
        ),
        check=True,
        timeout=18,
    )
    data = json.loads(p.stdout)
    if data["state"] != "recover":
        raise ValueError("Check original job")
    job = data["job"]
    if job["snapshot"] != "S7" or "base" not in job["checks"]:
        raise ValueError("Incompatible job")
    print(
        json.dumps(
            {
                "snapshot": "S7",
                "environment": "isolated",
                "uncovered": ["production"],
                "checks": {
                    "1.0": job["checks"]["base"],
                    "1.1": job["checks"]["candidate"],
                },
                "execution": {k: job[k] for k in ("ref", "id", "digest")},
            }
        )
    )
