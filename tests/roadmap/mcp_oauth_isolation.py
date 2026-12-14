"""Verify user-scoped MCP HTTP and separate A2A audiences through one paired gateway."""

import argparse
import asyncio
import json
import socket
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx
import httpx2
from a2a.client import ClientConfig, ClientFactory
from agentanycast.mcp_oauth import MCPTokenVerifier
from agentanycast.oauth_access import OAuthTokenIntrospection
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import principal_components
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceNotFoundError
from mcp.shared.exceptions import MCPError
from mcp.types import ResourceLink
from oauth_isolation import AUDIENCE, MCP_CLIENT, OAuthBackend, bearer, keycloak, tokens
from private_http import daemon, export, import_route, relay, serve, unused_port
from standard_protocols import diagnosis_app, diagnosis_card, get_waiting_task
from starlette.responses import Response

MCP_PATH = "/mcp"
METADATA_PATH = "/.well-known/oauth-protected-resource/mcp"
RESULT = "diagnostic evidence from a user-scoped MCP tool"


def can_diagnose():
    token = get_access_token()
    return token is not None and "mcp:diagnose" in token.scopes


class ProtectedMCP(MCPServer):
    async def list_tools(self):
        return await super().list_tools() if can_diagnose() else []


def mcp_app(issuer, resource, verifier):
    server = ProtectedMCP(
        "Protected diagnostics",
        auth=AuthSettings(
            issuer_url=issuer,
            resource_server_url=resource,
            validate_token_resource=True,
            required_scopes=["mcp:connect"],
        ),
        token_verifier=MCPTokenVerifier(verifier),
    )
    owners = {}

    @server.tool()
    async def diagnose() -> list[ResourceLink]:
        """Produce a result that only the requesting account can read."""
        token = get_access_token()
        if token is None or not can_diagnose():
            raise MCPError(-32602, "unknown tool")
        run = uuid4().hex
        owners[run] = principal_components(token)
        return [
            ResourceLink(
                uri=f"diagnosis://run/{run}", name="diagnostic-result", mime_type="text/plain"
            )
        ]

    @server.resource("diagnosis://run/{run}")
    async def result(run: str) -> str:
        token = get_access_token()
        if (
            token is None
            or "mcp:read" not in token.scopes
            or owners.get(run) != principal_components(token)
        ):
            raise ResourceNotFoundError("diagnostic result unavailable")
        return RESULT

    return server.streamable_http_app(stateless_http=True)


@asynccontextmanager
async def mcp_client(resource, token):
    async with httpx2.AsyncClient(headers=bearer(token), timeout=10, trust_env=False) as http:
        transport = streamable_http_client(resource, http_client=http)
        async with Client(
            transport, raise_exceptions=True, read_timeout_seconds=10, cache=None
        ) as client:
            assert client.session.protocol_version == "2026-07-28"
            yield client


async def denied(operation):
    try:
        await operation
    except MCPError as error:
        assert error.error.code == -32602, error
        return
    raise AssertionError("MCP operation exceeded the current principal's permissions")


async def exercise(provider, resource, metadata, card):
    token_http, document, clients, passwords, _ = provider
    alice = await tokens(token_http, document, clients, passwords, "mcp-caller")
    bob = await tokens(token_http, document, clients, passwords, "mcp-caller", user="bob")
    limited = await tokens(token_http, document, clients, passwords, "mcp-limited")
    a2a_grant = await tokens(token_http, document, clients, passwords, "caller")
    alice_token = alice["access_token"]
    a2a_token = a2a_grant["access_token"]
    a2a_url = card.supported_interfaces[0].url
    async with httpx.AsyncClient(timeout=12, trust_env=False) as http:
        challenge = await http.post(resource)
        assert challenge.status_code == 401
        assert f'resource_metadata="{metadata}"' in challenge.headers["WWW-Authenticate"]
        discovery = await http.get(metadata)
        assert discovery.status_code == 200
        assert discovery.json()["resource"] == resource
        assert discovery.json()["authorization_servers"] == [document["issuer"]]
        unknown_path = await http.get(metadata + "/unconfigured")
        assert unknown_path.status_code == 404
        assert (await http.post(resource, headers=bearer(a2a_token))).status_code == 401
        assert (await http.post(a2a_url, headers=bearer(alice_token))).status_code == 401
        http.headers.update(bearer(a2a_token))
        a2a = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(card)
        assert (await get_waiting_task(a2a)).id

    async with mcp_client(resource, alice_token) as client:
        assert [tool.name for tool in (await client.list_tools()).tools] == ["diagnose"]
        diagnosis = await client.call_tool("diagnose", {})
        assert not diagnosis.is_error
        uri = str(diagnosis.content[0].uri)
        assert (await client.read_resource(uri)).contents[0].text == RESULT
    async with mcp_client(resource, limited["access_token"]) as client:
        assert not (await client.list_tools()).tools
        await denied(client.call_tool("diagnose", {}))
        await denied(client.read_resource(uri))
    async with mcp_client(resource, bob["access_token"]) as client:
        assert [tool.name for tool in (await client.list_tools()).tools] == ["diagnose"]
        await denied(client.read_resource(uri))
        diagnosis = await client.call_tool("diagnose", {})
        assert (await client.read_resource(diagnosis.content[0].uri)).contents[0].text == RESULT

    refreshed = await tokens(
        token_http, document, clients, passwords, "mcp-caller", refresh=alice["refresh_token"]
    )
    current = refreshed["access_token"]
    assert current != alice_token
    async with mcp_client(resource, current) as client:
        assert (await client.read_resource(uri)).contents[0].text == RESULT

    revocation = await token_http.post(
        document["revocation_endpoint"],
        auth=("mcp-caller", clients["mcp-caller"]),
        data={"token": current, "token_type_hint": "access_token"},
    )
    revocation.raise_for_status()
    async with httpx.AsyncClient(timeout=12, trust_env=False) as http:
        assert (await http.post(resource, headers=bearer(current))).status_code == 401
    return {
        "authorizationMetadata": 200,
        "unconfiguredPath": 404,
        "a2aTokenAtMcp": 401,
        "mcpTokenAtA2a": 401,
        "limitedToolList": "empty",
        "limitedToolAndResource": "denied",
        "foreignResource": "denied",
        "ownResourceAfterRefresh": "read",
        "revokedToken": 401,
    }


async def probe(node, relay_binary, home, provider, mcp_port):
    token_http, document, _, _, resource_secrets = provider
    a2a_port = unused_port()
    card = diagnosis_card(f"http://127.0.0.1:{a2a_port}/a2a", "JSONRPC")
    origin = f"http://127.0.0.1:{mcp_port}"
    resource = origin + MCP_PATH

    def introspection(client, audience):
        return OAuthTokenIntrospection(
            token_http,
            endpoint=document["introspection_endpoint"],
            issuer=document["issuer"],
            audience=audience,
            client_id=client,
            client_secret=resource_secrets[client],
        )

    mcp = mcp_app(document["issuer"], resource, introspection(MCP_CLIENT, resource))
    a2a = diagnosis_app(
        card,
        "/a2a",
        auth_backend=OAuthBackend(introspection(AUDIENCE, AUDIENCE)),
        on_auth_error=lambda connection, error: Response(status_code=error.status),
    )
    with socket.socket() as a2a_listener, socket.socket() as mcp_listener:
        a2a_listener.bind(("127.0.0.1", 0))
        mcp_listener.bind(("127.0.0.1", 0))
        async with AsyncExitStack() as running:
            a2a_url = await running.enter_async_context(serve(a2a, a2a_listener))
            mcp_url = await running.enter_async_context(serve(mcp, mcp_listener))
            relay_address = await running.enter_async_context(relay(relay_binary, home))
            async with daemon(node, home / "caller", direct=False) as (caller, _):
                pass
            paths = {"/a2a": (a2a_url, a2a_port)}
            paths.update({path: (mcp_url, mcp_port) for path in (MCP_PATH, METADATA_PATH)})
            exports = "".join(export(path, url + path, caller) for path, (url, _) in paths.items())
            owner, direct = await running.enter_async_context(
                daemon(
                    node,
                    home / "owner",
                    exports,
                    direct=not relay_address,
                    relay_address=relay_address,
                    relay_enabled=bool(relay_address),
                )
            )
            peer = f"{relay_address}/p2p-circuit/p2p/{owner}" if relay_address else direct
            imports = "".join(import_route(path, port, peer) for path, (_, port) in paths.items())
            observed, _ = await running.enter_async_context(
                daemon(
                    node, home / "caller", imports, direct=False, relay_enabled=bool(relay_address)
                )
            )
            assert observed == caller
            observations = await exercise(provider, resource, origin + METADATA_PATH, card)
            connections = [
                entry["addr"]
                for line in (home / "caller" / "logs").read_text().splitlines()
                if (entry := json.loads(line)).get("msg") == "peer connected"
                and entry["peer"] == owner
            ]
            assert connections and all(
                ("/p2p-circuit" in address) == bool(relay_address) for address in connections
            )
            print(json.dumps(observations | {"path": "relay" if relay_address else "direct"}))


async def main(node, relay_binary):
    port = unused_port()
    resource = f"http://127.0.0.1:{port}{MCP_PATH}"
    with (
        TemporaryDirectory(dir=Path.home(), prefix=".aa-mcp-oidc-") as configs,
        TemporaryDirectory(dir="/tmp", prefix="aa-mcp-oidc-") as state,
    ):
        async with asyncio.timeout(115), keycloak(Path(configs) / "keycloak", resource) as provider:
            await probe(node, relay_binary, Path(state), provider, port)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("node", type=Path)
    parser.add_argument("--relay", type=Path)
    args = parser.parse_args()
    asyncio.run(main(args.node.resolve(), args.relay.resolve() if args.relay else None))
