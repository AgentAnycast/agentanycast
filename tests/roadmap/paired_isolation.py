"""Exercise the extracted stdio tools with credentials issued by the local Keycloak fixture."""

import json
import sys

from a2a.server.tasks import InMemoryTaskStore
from mcp import StdioServerParameters
from mcp.client import Client


class ObservedTaskStore(InMemoryTaskStore):
    """Record real authorization decisions without changing the SDK's task filter."""

    def __init__(self):
        super().__init__()
        self.reads = []

    async def get(self, task_id, context):
        task = await super().get(task_id, context)
        self.reads.append((task_id, context.user.user_name, task is not None))
        return task


async def exercise_tools(provider, verifier, home, bridge, owner, endpoint, store, tokens):
    http, document, clients, passwords, _ = provider
    alice = await tokens(http, document, clients, passwords, "caller")
    bob = await tokens(http, document, clients, passwords, "caller", user="bob")
    alice_id = (await verifier.authenticate(alice["access_token"])).identifier
    bob_id = (await verifier.authenticate(bob["access_token"])).identifier
    assert alice_id != bob_id

    def session(subject, credential, *actions, tenant="", service=owner):
        # Intentionally share a disposable journal to exercise local scope filters.
        # Production operators must protect and separate their local files.
        env = {
            "AGENTANYCAST_A2A_SERVICE": service + "/a2a",
            "AGENTANYCAST_A2A_SUBJECT": subject,
            "AGENTANYCAST_A2A_TENANT": tenant,
            "AGENTANYCAST_A2A_JOURNAL": str(home / "shared.sqlite"),
        }
        if credential:
            env.update(
                AGENTANYCAST_A2A_URL=endpoint, AGENTANYCAST_A2A_TOKEN=credential["access_token"]
            )
        args = ["-I", "-B", str(bridge)]
        for action in actions:
            args.extend(["--allow", action])
        return Client(
            StdioServerParameters(command=sys.executable, args=args, env=env),
            read_timeout_seconds=100,
            cache=None,
        )

    async def call(client, action, *, denied=False, **params):
        reply = await client.call_tool("a2a_" + action, params)
        assert reply.is_error == denied, action
        assert len(reply.content) == 1
        return json.loads(reply.content[0].text)

    async def submit(subject, credential, message):
        async with session(subject, credential, "submit") as client:
            result = await call(client, "submit", message_id=message, text="Run the diagnostic.")
            assert result["task"]["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
            return result["task"]["id"]

    a = await submit(alice_id, alice, "a")
    b = await submit(bob_id, bob, "b")
    assert a != b
    async with session(bob_id, bob) as client:
        history = await call(client, "history")
        assert [row["messageId"] for row in history["calls"]] == ["b"]
        await call(client, "history", before="a", denied=True)
        await call(client, "show", message_id="a", denied=True)
        pending = (await call(client, "pending"))["pending"]
        # The raw OAuth probe also created a pending task under Bob's identity.
        assert all(row["task"]["id"] != a for row in pending)
        assert [(row["replyTo"], row["task"]["id"]) for row in pending if row["replyTo"]] == [
            ("b", b)
        ]
    for scope in ({"tenant": "another-tenant"}, {"service": "another-service"}):
        async with session(alice_id, None, **scope) as client:
            assert (await call(client, "history"))["calls"] == []

    # Supply a known local reference with the wrong application credential.
    # The gateway peer and local subject label cannot authorize remote operations.
    async with session(alice_id, bob, "answer", "cancel") as client:
        for action, params in (
            ("show", {"message_id": "a"}),
            ("answer", {"message_id": "foreign", "reply_to": "a", "text": "isolated runner"}),
            ("cancel", {"message_id": "a"}),
        ):
            store.reads.clear()
            result = await call(client, action, denied=True, **params)
            # Recovery deliberately leaves invisible and missing tasks indistinguishable.
            # A JSON-RPC application error is still an HTTP 200 response.
            assert result.get("httpStatus") == 200 and result.get("error"), action
            assert store.reads and all(read == (a, bob_id, False) for read in store.reads)
            assert "task" not in result
    rotated = await tokens(
        http, document, clients, passwords, "caller", refresh=alice["refresh_token"]
    )
    assert (await verifier.authenticate(rotated["access_token"])).identifier == alice_id
    assert rotated["access_token"] != alice["access_token"]
    async with session(alice_id, rotated, "answer") as client:
        pending = (await call(client, "pending"))["pending"]
        assert [(row["replyTo"], row["task"]["id"]) for row in pending] == [("a", a)]
        result = await call(
            client, "answer", message_id="reply", reply_to="a", text="isolated runner"
        )
        assert result["task"]["id"] == a
        assert result["task"]["status"]["state"] == "TASK_STATE_COMPLETED"
        part = result["task"]["artifacts"][0]["parts"][0]
        assert part["url"].endswith("?task=" + a)
        revoked = await http.post(
            document["revocation_endpoint"],
            auth=("caller", clients["caller"]),
            data={"token": rotated["access_token"], "token_type_hint": "access_token"},
        )
        revoked.raise_for_status()
        for action, params in (("show", {"message_id": "a"}), ("pending", {})):
            rejected = await call(client, action, denied=True, **params)
            assert rejected["httpStatus"] == 401 and "task" not in rejected
        local = await call(client, "history")
        assert [item["messageId"] for item in local["calls"]] == ["reply", "a"]
        assert part["url"] not in json.dumps(local)
    async with session(bob_id, bob) as client:
        assert (await call(client, "show", message_id="b"))["task"]["id"] == b
    return {
        "resumed": a,
        "other": b,
        "foreignOperationsDenied": 3,
        "revokedShowAndPending": 401,
        "localReferencesAfterRevocation": 2,
    }
