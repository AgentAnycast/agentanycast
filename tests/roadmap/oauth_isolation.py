"""Exercise two user accounts over one paired route with real Keycloak tokens."""

import argparse
import asyncio
import hashlib
import ipaddress
import json
import secrets
import socket
import ssl
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.server.context import ServerCallContext
from a2a.server.routes.common import StarletteUser
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import a2a_pb2 as pb
from a2a.utils.errors import TaskNotFoundError
from agentanycast.artifacts import download_artifact
from agentanycast.oauth_access import (
    InvalidAccessTokenError,
    OAuthTokenIntrospection,
    TokenIntrospectionUnavailableError,
)
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from private_http import daemon, export, import_route, relay, serve, unused_port
from standard_protocols import (
    Diagnosis,
    diagnosis_app,
    diagnosis_card,
    get_waiting_task,
    send,
)
from starlette.authentication import (
    AuthCredentials,
    AuthenticationBackend,
    AuthenticationError,
    SimpleUser,
)
from starlette.responses import FileResponse, Response
from starlette.routing import Route

KEYCLOAK_IMAGE = "quay.io/keycloak/keycloak:26.8.2"
REALM = "agentanycast-verification"
AUDIENCE = "diagnostic-api"
MCP_CLIENT = "mcp-api"
PAYLOAD = b"owner-scoped diagnostic result"


async def docker(*args, check=True):
    process = await asyncio.create_subprocess_exec(
        "docker", *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    stdout, stderr = await process.communicate()
    if process.returncode and check:
        raise RuntimeError(f"Docker {args[0]} failed: {stderr.decode(errors='replace')}")
    return stdout.decode(errors="replace")


def make_certificate(home):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "AgentAnycast local fixture")])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(key, hashes.SHA256())
    )
    (home / "tls.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (home / "tls.key").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )


def create_realm(home, mcp_resource=None):
    grants = {
        "caller": ([AUDIENCE], ["diagnose", "artifact"]),
        "other-audience": (["other-api"], ["diagnose", "artifact"]),
        "limited": ([AUDIENCE], []),
        "short": ([AUDIENCE], ["diagnose", "artifact"]),
    }
    resource_clients = [AUDIENCE]
    if mcp_resource is not None:
        resource_clients.append(MCP_CLIENT)
        grants.update(
            {
                "mcp-caller": (
                    [MCP_CLIENT, mcp_resource],
                    ["mcp:connect", "mcp:diagnose", "mcp:read"],
                ),
                "mcp-limited": ([MCP_CLIENT, mcp_resource], ["mcp:connect"]),
            }
        )
    secrets_by_client = {name: secrets.token_urlsafe(24) for name in grants}
    resource_secrets = {name: secrets.token_urlsafe(24) for name in resource_clients}
    passwords = {user: secrets.token_urlsafe(24) for user in ("alice", "bob")}
    clients = []
    for name, secret in secrets_by_client.items():
        audiences, scopes = grants[name]
        clients.append(
            {
                "clientId": name,
                "secret": secret,
                "enabled": True,
                "publicClient": False,
                "directAccessGrantsEnabled": True,
                "standardFlowEnabled": False,
                "fullScopeAllowed": False,
                "defaultClientScopes": scopes,
                "attributes": {"access.token.lifespan": "2"} if name == "short" else {},
                "protocolMappers": [
                    {
                        "name": "verified-subject",
                        "protocol": "openid-connect",
                        "protocolMapper": "oidc-sub-mapper",
                        "config": {
                            "access.token.claim": "true",
                            "introspection.token.claim": "true",
                        },
                    }
                ]
                + [
                    {
                        "name": f"resource-audience-{index}",
                        "protocol": "openid-connect",
                        "protocolMapper": "oidc-audience-mapper",
                        "config": {
                            "included.custom.audience": audience,
                            "access.token.claim": "true",
                            "introspection.token.claim": "true",
                        },
                    }
                    for index, audience in enumerate(audiences)
                ],
            }
        )
    clients.extend(
        {
            "clientId": name,
            "enabled": True,
            "publicClient": False,
            "secret": secret,
            "standardFlowEnabled": False,
        }
        for name, secret in resource_secrets.items()
    )
    template = {
        "realm": REALM,
        "enabled": True,
        "sslRequired": "all",
        "accessTokenLifespan": 120,
        "clientScopes": [
            {
                "name": name,
                "protocol": "openid-connect",
                "attributes": {
                    "include.in.token.scope": "true",
                },
            }
            for name in sorted({scope for _, scopes in grants.values() for scope in scopes})
        ],
        "clients": clients,
        "users": [
            {
                "username": name,
                "enabled": True,
                "firstName": name,
                "lastName": "Fixture",
                "email": f"{name}@example.invalid",
                "emailVerified": True,
                "credentials": [{"type": "password", "value": password, "temporary": False}],
            }
            for name, password in passwords.items()
        ],
    }
    (home / "realm.json").write_text(json.dumps(template))
    return secrets_by_client, passwords, resource_secrets


@asynccontextmanager
async def keycloak(home, mcp_resource=None):
    home.mkdir()
    # The container reads these synthetic credentials through a mount. The
    # containing TemporaryDirectory restricts access on the host.
    make_certificate(home)
    clients, passwords, resource_secrets = create_realm(home, mcp_resource)
    port = unused_port()
    server = f"https://127.0.0.1:{port}"
    issuer = f"{server}/realms/{REALM}"
    name = "agentanycast-oidc-" + uuid4().hex[:10]
    await docker(
        "run",
        "-d",
        "--rm",
        "--name",
        name,
        "-p",
        f"127.0.0.1:{port}:8443",
        "-v",
        f"{home}:/fixture:ro",
        "-v",
        f"{home / 'realm.json'}:/opt/keycloak/data/import/realm.json:ro",
        KEYCLOAK_IMAGE,
        "start-dev",
        "--import-realm",
        f"--hostname={server}",
        "--http-enabled=false",
        "--https-certificate-file=/fixture/tls.crt",
        "--https-certificate-key-file=/fixture/tls.key",
    )
    try:
        trust = ssl.create_default_context(cafile=str(home / "tls.crt"))
        async with httpx.AsyncClient(verify=trust, trust_env=False, timeout=4) as http:
            async with asyncio.timeout(55):
                while True:
                    try:
                        discovery = await http.get(issuer + "/.well-known/openid-configuration")
                        if discovery.status_code == 200:
                            document = discovery.json()
                            assert document["issuer"] == issuer
                            break
                    except httpx.RequestError:
                        pass
                    await asyncio.sleep(0.15)
            yield http, document, clients, passwords, resource_secrets
    except BaseException:
        print(await docker("logs", name, check=False))
        raise
    finally:
        await docker("stop", name, check=False)


class AccessError(AuthenticationError):
    def __init__(self, status):
        super().__init__("access denied")
        self.status = status


class OAuthBackend(AuthenticationBackend):
    def __init__(self, verifier):
        self.verifier = verifier

    async def authenticate(self, connection):
        scheme, _, token = connection.headers.get("Authorization", "").partition(" ")
        if scheme.lower() != "bearer":
            raise AccessError(401)
        try:
            subject = await self.verifier.authenticate(token)
        except InvalidAccessTokenError as error:
            raise AccessError(401) from error
        except TokenIntrospectionUnavailableError as error:
            raise AccessError(503) from error
        scope = "artifact" if connection.url.path == "/artifact" else "diagnose"
        if scope not in subject.scopes:
            raise AccessError(403)
        return AuthCredentials(["authenticated", *subject.scopes]), SimpleUser(subject.identifier)


class ScopedDiagnosis(Diagnosis):
    def __init__(self, artifact_origin):
        super().__init__()
        self.artifact_origin = artifact_origin

    async def execute(self, context, queue):
        if context.current_task is None or context.get_user_input() != "isolated runner":
            await super().execute(context, queue)
            return
        url = self.artifact_origin + f"/artifact?task={context.task_id}"
        updater = TaskUpdater(queue, context.task_id, context.context_id)
        await updater.add_artifact([pb.Part(url=url)], name="diagnosis")
        await updater.complete()


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


async def tokens(http, document, clients, passwords, name, user="alice", refresh=None):
    grant = (
        {"grant_type": "password", "username": user, "password": passwords[user]}
        if refresh is None
        else {"grant_type": "refresh_token", "refresh_token": refresh}
    )
    response = await http.post(document["token_endpoint"], auth=(name, clients[name]), data=grant)
    response.raise_for_status()
    return response.json()


async def denied_task_operation(operation):
    try:
        await operation
    except TaskNotFoundError:
        return
    raise AssertionError("another user could access the task")


async def exercise(provider, verifier, card, artifact_origin, home):
    oidc_http, document, clients, passwords, resource_secrets = provider
    alice = await tokens(oidc_http, document, clients, passwords, "caller")
    bob = await tokens(oidc_http, document, clients, passwords, "caller", user="bob")
    wrong = await tokens(oidc_http, document, clients, passwords, "other-audience")
    limited = await tokens(oidc_http, document, clients, passwords, "limited")
    expired = await tokens(oidc_http, document, clients, passwords, "short")
    assert 0 < expired["expires_in"] <= 10
    await asyncio.sleep(expired["expires_in"] + 0.25)
    endpoint = card.supported_interfaces[0].url
    async with httpx.AsyncClient(timeout=12, trust_env=False) as http:
        for scenario, token, status in (
            ("wrong audience", wrong["access_token"], 401),
            ("limited scope", limited["access_token"], 403),
            ("expired token", expired["access_token"], 401),
            ("refresh token", alice["refresh_token"], 401),
        ):
            denied = await http.post(endpoint, headers=bearer(token))
            if denied.status_code != status:
                info = await oidc_http.post(
                    document["introspection_endpoint"],
                    auth=(AUDIENCE, resource_secrets[AUDIENCE]),
                    data={"token": token, "token_type_hint": "access_token"},
                )
                claims = info.json() if info.status_code == 200 else {}
                fields = (
                    {
                        key: claims.get(key)
                        for key in ("active", "aud", "token_type", "typ", "scope")
                    }
                    if info.status_code == 200
                    else {}
                )
                fields.update(
                    issuer_matches=claims.get("iss") == document["issuer"],
                    has_subject=bool(claims.get("sub")),
                    has_cnf="cnf" in claims,
                    exp_type=type(claims.get("exp")).__name__,
                    nbf_type=type(claims.get("nbf")).__name__,
                    has_scope="scope" in claims,
                )
                raise AssertionError(
                    f"{scenario}: expected HTTP {status}, got {denied.status_code} ({fields})"
                )

        a2a = ClientFactory(ClientConfig(httpx_client=http, streaming=False)).create(card)
        http.headers.update(bearer(alice["access_token"]))
        waiting = await get_waiting_task(a2a)
        query = pb.GetTaskRequest(id=waiting.id)
        http.headers.update(bearer(bob["access_token"]))
        await denied_task_operation(a2a.get_task(query))
        await denied_task_operation(a2a.cancel_task(pb.CancelTaskRequest(id=waiting.id)))
        await denied_task_operation(send(a2a, "isolated runner", waiting))
        bob_task = await get_waiting_task(a2a)

        rotated = await tokens(
            oidc_http,
            document,
            clients,
            passwords,
            "caller",
            refresh=alice["refresh_token"],
        )
        assert rotated["access_token"] != alice["access_token"]
        previous = await verifier.authenticate(alice["access_token"])
        current = await verifier.authenticate(rotated["access_token"])
        assert current.identifier == previous.identifier
        auth = bearer(rotated["access_token"])
        http.headers.update(auth)
        waiting_after_refresh = await a2a.get_task(query)
        assert waiting_after_refresh.id == waiting.id
        completed = await send(a2a, "isolated runner", waiting_after_refresh)
        assert completed.id == waiting.id and completed.status.state == pb.TASK_STATE_COMPLETED
        part = completed.artifacts[0].parts[0]
        assert (await http.get(part.url, headers=bearer(bob["access_token"]))).status_code == 404
        async with httpx.AsyncClient(
            base_url=artifact_origin, headers=auth, timeout=12, trust_env=False
        ) as data:
            artifact = await download_artifact(
                data,
                part.url,
                home / "download",
                size=len(PAYLOAD),
                sha256=hashlib.sha256(PAYLOAD).hexdigest(),
            )
            assert artifact.read_bytes() == PAYLOAD

        revoked = await oidc_http.post(
            document["revocation_endpoint"],
            auth=("caller", clients["caller"]),
            data={"token": rotated["access_token"], "token_type_hint": "access_token"},
        )
        revoked.raise_for_status()
        assert (await http.post(endpoint)).status_code == 401
        assert (await http.get(part.url)).status_code == 401
        http.headers.update(bearer(bob["access_token"]))
        assert (await a2a.get_task(pb.GetTaskRequest(id=bob_task.id))).id == bob_task.id
    return {
        "ownTaskResumed": waiting.id,
        "otherSubjectTask": bob_task.id,
        "foreignQueryAnswerAndCancel": "denied",
        "foreignArtifact": 404,
        "wrongAudience": 401,
        "missingScope": 403,
        "expired": 401,
        "revoked": 401,
    }


async def probe(node, relay_binary, home, provider, bridge=None):
    token_http, document, _, _, resource_secrets = provider
    verifier = OAuthTokenIntrospection(
        token_http,
        endpoint=document["introspection_endpoint"],
        issuer=document["issuer"],
        audience=AUDIENCE,
        client_id=AUDIENCE,
        client_secret=resource_secrets[AUDIENCE],
    )
    if bridge:
        from paired_isolation import ObservedTaskStore, exercise_tools

        store = ObservedTaskStore()
    else:
        store = InMemoryTaskStore()
    (home / "file").write_bytes(PAYLOAD)

    async def result(request):
        context = ServerCallContext(user=StarletteUser(request.user))
        task = await store.get(request.query_params.get("task", ""), context)
        if task is None or task.status.state != pb.TASK_STATE_COMPLETED:
            return Response(status_code=404)
        return FileResponse(home / "file")

    caller_port, artifact_port = unused_port(), unused_port()
    artifact_origin = f"http://127.0.0.1:{artifact_port}"
    card = diagnosis_card(f"http://127.0.0.1:{caller_port}/a2a", "JSONRPC")
    app = diagnosis_app(
        card,
        "/a2a",
        executor=ScopedDiagnosis(artifact_origin),
        task_store=store,
        extra_routes=[Route("/artifact", result)],
        auth_backend=OAuthBackend(verifier),
        on_auth_error=lambda connection, error: Response(status_code=error.status),
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        async with AsyncExitStack() as running:
            upstream = await running.enter_async_context(serve(app, listener))
            relay_address = await running.enter_async_context(relay(relay_binary, home))
            async with daemon(node, home / "caller", direct=False) as (caller, _):
                pass
            routes = export("/a2a", upstream + "/a2a", caller) + export(
                "/artifact", upstream + "/artifact", caller
            )
            owner, direct = await running.enter_async_context(
                daemon(
                    node,
                    home / "owner",
                    routes,
                    direct=not relay_address,
                    relay_address=relay_address,
                    relay_enabled=bool(relay_address),
                )
            )
            target = f"{relay_address}/p2p-circuit/p2p/{owner}" if relay_address else direct
            imports = import_route("/a2a", caller_port, target) + import_route(
                "/artifact", artifact_port, target
            )
            observed, _ = await running.enter_async_context(
                daemon(
                    node,
                    home / "caller",
                    imports,
                    direct=False,
                    relay_enabled=bool(relay_address),
                )
            )
            assert observed == caller
            outcome = await exercise(provider, verifier, card, artifact_origin, home)
            if bridge:
                outcome["pairedTools"] = await exercise_tools(
                    provider,
                    verifier,
                    home,
                    bridge,
                    owner,
                    card.supported_interfaces[0].url,
                    store,
                    tokens,
                )
            print(json.dumps(outcome | {"path": "relay" if relay_address else "direct"}))


async def main(node, relay_binary, bridge=None):
    with (
        TemporaryDirectory(dir=Path.home(), prefix=".aa-oidc-") as configs,
        TemporaryDirectory(dir="/tmp", prefix="aa-oidc-") as state,
    ):
        async with (
            asyncio.timeout(115),
            keycloak(Path(configs) / "keycloak") as provider,
        ):
            await probe(node, relay_binary, Path(state), provider, bridge)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("node", type=Path)
    parser.add_argument("--relay", type=Path)
    parser.add_argument("--paired-tools", type=Path, help="Also exercise the field kit paired.py")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Enable assertions")
    asyncio.run(
        main(args.node.resolve(), args.relay.resolve() if args.relay else None, args.paired_tools)
    )
