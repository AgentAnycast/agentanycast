"""Compare a published and candidate daemon in the service owner's environment."""

import argparse
import asyncio
import json
from pathlib import Path
import platform
import time

import httpx
import uvicorn
from a2a.client import ClientConfig, ClientFactory
from a2a.types import a2a_pb2 as pb

from native_result import EVIDENCE, probe
from standard_protocols import Diagnosis, diagnosis_app, diagnosis_card, get_waiting_task, send


class ReleaseDiagnosis(Diagnosis):
    def __init__(self, published, candidate):
        super().__init__()
        self.published = published
        self.candidate = candidate

    async def result(self):
        # The owner preconfigures the two executables. A caller cannot choose
        # a file, executable, argument list, or diagnostic by sending input.
        report = {
            "host": f"{platform.system()} {platform.machine()}",
            "publishedWorking": await probe(self.published, skip_working=False),
            "candidateWorking": await probe(self.candidate, skip_working=False),
            "candidateDirectCompletion": await probe(self.candidate, skip_working=True),
        }
        return [pb.Part(text=json.dumps(report), media_type="application/json")]


async def request(url):
    started = time.monotonic()
    card = diagnosis_card(url, "JSONRPC")
    async with httpx.AsyncClient(
        headers={"Authorization": "Bearer test-client-a"}, timeout=40, trust_env=False
    ) as http:
        client = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(card)
        waiting = await get_waiting_task(client)
        completed = await send(client, "isolated runner", waiting)
        assert completed.id == waiting.id and completed.context_id == waiting.context_id
        recovered = await client.get_task(pb.GetTaskRequest(id=waiting.id))
    assert recovered.status.state == pb.TASK_STATE_COMPLETED, recovered
    report = json.loads(recovered.artifacts[0].parts[0].text)
    for candidate in ("candidateWorking", "candidateDirectCompletion"):
        assert report[candidate]["status"] == "completed", report
        assert report[candidate]["artifacts"] == [EVIDENCE], report
    report["a2aTask"] = waiting.id
    report["requestElapsedSeconds"] = round(time.monotonic() - started, 3)
    print(json.dumps(report))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    owner = commands.add_parser("serve")
    owner.add_argument("published", type=Path)
    owner.add_argument("candidate", type=Path)
    owner.add_argument("--port", type=int, required=True)
    caller = commands.add_parser("request")
    caller.add_argument("url")
    args = parser.parse_args()
    if args.operation == "serve":
        card = diagnosis_card(f"http://127.0.0.1:{args.port}/a2a", "JSONRPC")
        app = diagnosis_app(
            card, "/a2a", executor=ReleaseDiagnosis(args.published.resolve(), args.candidate.resolve())
        )
        uvicorn.run(app, host="127.0.0.1", port=args.port)
    else:
        asyncio.run(request(args.url))
