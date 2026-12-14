"""Establish independent A2A and MCP behavior before adding any project adapter."""

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.helpers.proto_helpers import new_task_from_user_message
from a2a.server.agent_execution import AgentExecutor
from a2a.server.request_handlers.default_request_handler_v2 import DefaultRequestHandlerV2
from a2a.server.routes.jsonrpc_routes import create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import a2a_pb2 as pb
from a2a.utils.errors import TaskNotFoundError
from mcp import StdioServerParameters
from mcp.client import Client
from mcp.server.mcpserver import MCPServer
from mcp.types import ResourceLink, TextContent
from starlette.applications import Starlette
from starlette.authentication import (
    AuthCredentials,
    AuthenticationBackend,
    AuthenticationError,
    SimpleUser,
)
from starlette.middleware import Middleware
from starlette.middleware.authentication import AuthenticationMiddleware
from starlette.responses import Response

EVIDENCE = "diagnostic evidence: one completed invocation"

QUESTION = "Which test environment should be diagnosed?"
RESOURCE = "diagnosis://run/evidence"


class FixtureAuthentication(AuthenticationBackend):
    async def authenticate(self, connection):
        # Local test credentials model authenticated service identities and
        # rotation. The reference probe is not an identity provider.
        subjects = {
            "Bearer test-client-a": "client-a",
            "Bearer test-client-a-rotated": "client-a",
            "Bearer test-client-b": "client-b",
        }
        subject = subjects.get(connection.headers.get("Authorization"))
        if subject is None:
            raise AuthenticationError("Unrecognized test credential")
        return AuthCredentials(["authenticated"]), SimpleUser(subject)


class Diagnosis(AgentExecutor):
    def __init__(self, parts=None, metadata=None):
        self.parts = parts if parts is not None else [pb.Part(text=EVIDENCE)]
        self.metadata = metadata
        self.file_result = None

    async def execute(self, context, queue):
        update = TaskUpdater(queue, context.task_id, context.context_id)
        if context.current_task is None:
            await queue.enqueue_event(new_task_from_user_message(context.message))
            await update.requires_input(pb.Message(
                role=pb.ROLE_AGENT, message_id=str(uuid4()), parts=[pb.Part(text=QUESTION)]
            ))
            return
        if context.get_user_input() != "isolated runner":
            await update.reject()
            return
        parts = await self.result()
        await update.add_artifact(parts, name="diagnosis", metadata=self.metadata)
        if self.file_result:
            url, metadata = self.file_result
            await update.add_artifact([pb.Part(url=url)], name="file", metadata=metadata)
        await update.complete()

    async def result(self):
        return self.parts

    async def cancel(self, context, queue):
        await TaskUpdater(queue, context.task_id, context.context_id).cancel()


def diagnosis_card(url, binding):
    return pb.AgentCard(
        name="diagnosis",
        description="Deterministic reference diagnosis",
        version="0.1",
        capabilities=pb.AgentCapabilities(),
        skills=[pb.AgentSkill(id="diagnose", name="Diagnosis",
                              description="Run a diagnostic.", tags=["diagnostic"])],
        default_input_modes=["text/plain"],
        default_output_modes=["text/plain"],
        supported_interfaces=[pb.AgentInterface(
            url=url, protocol_binding=binding, protocol_version="1.0"
        )],
    )


async def send(client, text, task=None):
    message = pb.Message(
        role=pb.ROLE_USER, message_id=str(uuid4()), parts=[pb.Part(text=text)]
    )
    if task is not None:
        message.task_id = task.id
        message.context_id = task.context_id
    events = [item async for item in client.send_message(pb.SendMessageRequest(
        message=message
    ))]
    assert len(events) == 1 and events[0].HasField("task"), events
    return events[0].task


async def get_waiting_task(client):
    waiting = await send(client, "Run the diagnostic.")
    assert waiting.status.state == pb.TASK_STATE_INPUT_REQUIRED, waiting
    assert waiting.status.message.parts[0].text == QUESTION
    return waiting


async def finish_diagnosis(client, waiting):
    resumed = await send(client, "isolated runner", waiting)
    assert resumed.id == waiting.id and resumed.context_id == waiting.context_id
    assert resumed.status.state == pb.TASK_STATE_COMPLETED, resumed
    result = await client.get_task(pb.GetTaskRequest(id=waiting.id))
    assert result.artifacts[0].parts[0].text == EVIDENCE
    denied = await send(client, "decline", await get_waiting_task(client))
    assert denied.status.state == pb.TASK_STATE_REJECTED, denied


def diagnosis_app(
    card, path, *, executor=None, task_store=None, plugins=None, extra_routes=(),
    auth_backend=None, on_auth_error=None,
):
    handler = DefaultRequestHandlerV2(
        executor or Diagnosis(),
        task_store if task_store is not None else InMemoryTaskStore(),
        card,
        plugins=plugins,
    )
    # Drain the SDK's per-task dispatchers before the application disposes its store.
    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            await handler.aclose()

    return Starlette(
        lifespan=lifespan,
        routes=[*create_jsonrpc_routes(handler, path), *extra_routes],
        middleware=[Middleware(
            AuthenticationMiddleware, backend=auth_backend or FixtureAuthentication(),
            on_error=on_auth_error or (lambda connection, error: Response(status_code=401)),
        )],
    )


async def check_a2a(http, card):
    assert (await http.post(card.supported_interfaces[0].url)).status_code == 401
    http.headers["Authorization"] = "Bearer test-client-a"
    factory = ClientFactory(ClientConfig(httpx_client=http, streaming=False))
    client = factory.create(card)

    waiting = await get_waiting_task(client)
    http.headers["Authorization"] = "Bearer test-client-b"
    try:
        await client.get_task(pb.GetTaskRequest(id=waiting.id))
    except TaskNotFoundError:
        pass
    else:
        raise AssertionError("other service could read the task")
    http.headers["Authorization"] = "Bearer test-client-a-rotated"
    await finish_diagnosis(client, waiting)
    return {"sdk": version("a2a-sdk"), "wire": "1.0", "continuedTask": waiting.id,
            "decline": "rejected", "otherSubject": "denied", "artifact": EVIDENCE}


async def a2a_probe():
    card = diagnosis_card("http://diagnosis.local/a2a", "JSONRPC")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=diagnosis_app(card, "/a2a"))
    ) as http:
        return await check_a2a(http, card)


def mcp_service(result_text=EVIDENCE):
    server = MCPServer("diagnosis", version="0.1")

    @server.tool()
    def diagnose() -> list[TextContent | ResourceLink]:
        return [
            TextContent(type="text", text=result_text),
            ResourceLink(type="resource_link", uri=RESOURCE, name="diagnostic evidence"),
        ]

    @server.resource(RESOURCE)
    def evidence() -> str:
        return result_text

    return server


async def check_mcp(endpoint, result_text=EVIDENCE):
    async with Client(endpoint, raise_exceptions=True, read_timeout_seconds=5) as client:
        tools = await client.list_tools()
        assert [tool.name for tool in tools.tools] == ["diagnose"], tools
        result = await client.call_tool("diagnose", {})
        assert result.content[0].text == result_text, result
        uri = str(result.content[1].uri)
        assert uri == RESOURCE, result
        resources = await client.read_resource(uri)
        assert resources.contents[0].text == result_text, resources
    return {"sdk": version("mcp"), "resource": RESOURCE}


async def mcp_probe():
    params = StdioServerParameters(command=sys.executable, args=[str(Path(__file__)), "--mcp-server"])
    return {**await check_mcp(params), "transport": "stdio"}


async def main():
    async with asyncio.timeout(15):
        print(json.dumps({"a2a": await a2a_probe(), "mcp": await mcp_probe()}))


if __name__ == "__main__":
    if sys.argv[1:] == ["--mcp-server"]:
        mcp_service().run()
    else:
        asyncio.run(main())
