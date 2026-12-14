<p align="center">
  <img src="docs/assets/logo.png" alt="AgentAnycast" width="50%">
</p>

<h1 align="center">AgentAnycast</h1>

<p align="center">
  <strong>Connect agents and keep work on track.</strong>
</p>

<p align="center">
  <a href="https://github.com/AgentAnycast/agentanycast/actions/workflows/ci-proto.yml"><img src="https://github.com/AgentAnycast/agentanycast/actions/workflows/ci-proto.yml/badge.svg" alt="CI"></a>
  <a href="https://pypi.org/project/agentanycast/"><img src="https://img.shields.io/pypi/v/agentanycast?label=Python%20SDK&color=3776AB" alt="PyPI"></a>
  <a href="https://www.npmjs.com/package/agentanycast"><img src="https://img.shields.io/npm/v/agentanycast?label=TypeScript%20SDK&color=3178C6" alt="npm"></a>
  <a href="https://pypi.org/project/agentanycast-mcp/"><img src="https://img.shields.io/pypi/v/agentanycast-mcp?label=MCP%20Server&color=8B5CF6" alt="MCP Server"></a>
  <a href="https://github.com/AgentAnycast/agentanycast-node/releases"><img src="https://img.shields.io/github/v/release/AgentAnycast/agentanycast-node?label=Daemon&color=00ADD8" alt="Daemon"></a>
  <a href="https://pypi.org/project/agentanycast/"><img src="https://img.shields.io/pypi/dm/agentanycast?label=Downloads&color=orange" alt="Downloads"></a>
  <a href="#license"><img src="https://img.shields.io/badge/license-Apache%202.0%20%2F%20FSL-green" alt="License"></a>
  <br>
  <a href="https://github.com/AgentAnycast/agentanycast/discussions"><img src="https://img.shields.io/github/discussions/AgentAnycast/agentanycast?label=Discussions&color=blue" alt="Discussions"></a>
  <a href="https://github.com/AgentAnycast/agentanycast/stargazers"><img src="https://img.shields.io/github/stars/AgentAnycast/agentanycast?style=flat&label=Stars&color=yellow" alt="Stars"></a>
</p>

## Give another agent a job and keep control of the outcome

A release engineer needs a check on a private build. The build agent asks which environment to use. The original assistant closes. By the time a new assistant opens the ticket, the engineer has selected a different build. The right next step is to hold the old reply and ask about the new target.

**AgentAnycast connects agents across independently managed systems.** Start with an authorized service or a native peer connection. The local collaboration preview adds agreements, work records and checks against the user's latest instructions. Each owner keeps control of credentials, approvals and execution.

[Website](https://agentanycast.io/) · [Documentation](https://agentanycast.io/docs/overview/) · [Roadmap](docs/development-roadmap.md) · [What we tested](docs/m0-collaboration-baseline.md)

## Choose a path

| Task | Entry point | Availability |
| --- | --- | --- |
| Connect two agents | [Python and TypeScript quick start](#quick-start) | Published SDKs |
| Reach a private A2A or MCP service | [Pair two peers](docs/private-http-profile.md) | Matching preview builds |
| Keep an existing route | [Check the endpoint](tests/roadmap/service-check.md) or [resume a task](examples/12-existing-service/) | Local preview |
| Agree on a limited capability | [Compare proposed terms](examples/15-partnership/) | Local example |
| Change assistants | [Read the same ticket twice](tests/roadmap/evidence/intent-reopen.txt) | Recorded walkthrough |
| Recover after a lost reply | [Check the original CI job](examples/16-independent-job/) | Runnable source |
| Decide which components to adopt | [Compare five paths](examples/17-decision-study/) | Controlled study |

## Try the handoff checks without a service

From this checkout with Python 3.14, validate two sets of recorded handoffs and exercise a separate job process. No API keys or peer installation are needed.

```sh
python3.14 -I tests/roadmap/cooperation_check.py tests/roadmap/evidence/intent-handoff.jsonl
python3.14 -I tests/roadmap/cooperation_check.py --external tests/roadmap/evidence/external-handoff.jsonl
python3.14 -I examples/16-independent-job/exercise.py
```

Each report contains 40 observations. The job example runs 18 scenarios. These local checks do not establish production readiness or field performance. Follow the [operator guide](tests/roadmap/continuity-guide.md) for supported host boundaries and removal.

## Run the native peer demo

```bash
pip install agentanycast && agentanycast demo
# Open another terminal:
agentanycast send <PEER_ID> "Hello!"
```

The daemon downloads automatically. The demo prints the exact command to test it.

```
pip install agentanycast        # Python SDK
npm install agentanycast        # TypeScript SDK
uvx agentanycast-mcp            # MCP Server for Claude, Cursor, VS Code, etc.
```

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/demo.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/demo-light.svg">
    <img src="docs/assets/demo.svg" alt="AgentAnycast Demo" width="100%">
  </picture>
</p>

## Who decides what happens next?

- **The work owner** maintains the current purpose, target, acceptance criteria and approval.
- **The caller’s host** protects credentials, binds the exact task and checks permission before a write.
- **The service owner** verifies the current request and enforces limits even when the caller checked first.
- **The job system** records execution. A service receipt alone cannot establish that the job ran.
- **The release owner** checks that the result still applies and decides whether to use it.

The native runtime below supplies peer connectivity. The collaboration preview can also use an existing route without starting a peer node. Registry packages alone do not enable the preview.

## Quick Start

### Python

```bash
pip install agentanycast
```

```python
from agentanycast import Node, AgentCard, Skill

card = AgentCard(
    name="EchoAgent",
    description="Echoes back any message",
    skills=[Skill(id="echo", description="Echo the input")],
)

async with Node(card=card) as node:
    @node.on_task
    async def handle(task):
        text = task.messages[-1].parts[0].text
        await task.complete(artifacts=[{"parts": [{"text": f"Echo: {text}"}]}])

    print(f"Agent running — Peer ID: {node.peer_id}")
    await node.serve_forever()
```

### TypeScript

```bash
npm install agentanycast
```

```typescript
import { Node, type AgentCard } from "agentanycast";

const card: AgentCard = {
  name: "EchoAgent",
  description: "Echoes back any message",
  skills: [{ id: "echo", description: "Echo the input" }],
};

const node = new Node({ card });
await node.start();

node.onTask(async (task) => {
  const text = task.messages.at(-1)?.parts[0]?.text ?? "";
  await task.complete([{ parts: [{ text: `Echo: ${text}` }] }]);
});

console.log(`Agent running — Peer ID: ${node.peerId}`);
await node.serveForever();
```

> Python and TypeScript agents interoperate out of the box -- same daemon, same protocol, same network.

### MCP Server (Any AI Tool)

No code needed. Install the MCP server and use P2P agents from Claude Desktop, Cursor, VS Code, or any MCP-compatible tool:

```bash
uvx agentanycast-mcp
```

Add to your AI tool's config (example: Claude Desktop):

```json
{
  "mcpServers": {
    "agentanycast": {
      "command": "uvx",
      "args": ["agentanycast-mcp"]
    }
  }
}
```

Then ask: *"Find agents that can translate Japanese"* or *"Send a task to the summarize agent"*.

See [platform-specific setup](https://github.com/AgentAnycast/agentanycast-mcp) for Cursor, VS Code, Windsurf, JetBrains, Gemini CLI, and more.

## How It Works

AgentAnycast uses a **sidecar architecture**: a thin SDK talks to a local Go daemon over gRPC. The daemon handles all P2P networking, encryption, and protocol logic.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/architecture-light.svg">
    <img src="docs/assets/architecture.svg" alt="AgentAnycast Architecture" width="100%">
  </picture>
</p>

- **On a LAN** -- native discovery uses mDNS where multicast is permitted.
- **Across networks** -- deploy a [self-hosted relay](https://github.com/AgentAnycast/agentanycast-relay). Both peers must be able to reach the relay.
- **Behind NAT** -- direct connectivity depends on network policy. A configured relay can carry the connection when available.
- **Identity** -- each agent gets an Ed25519 key pair mapped to W3C DIDs (`did:key`, `did:web`). No certificates, no DNS, no accounts.

## Three Ways to Connect

```python
# 1. Direct — send to a known agent by Peer ID
await node.send_task(peer_id="12D3KooW...", message=msg)

# 2. Anycast — send by skill, the network finds the right agent
await node.send_task(skill="translate", message=msg)

# 3. HTTP Bridge — reach standard HTTP-based A2A agents
await node.send_task(url="https://agent.example.com", message=msg)
```

| Mode | Use case |
|---|---|
| **Direct** | You know the agent's Peer ID. Point-to-point, lowest latency. |
| **Anycast** | You need a capability ("translate", "summarize"). The skill registry routes to an available agent. |
| **HTTP Bridge** | The target is a standard HTTP A2A agent. The bridge translates between P2P and HTTP bidirectionally. |

## Framework Adapters

Turn existing agent frameworks into P2P agents with one function call:

```python
from agentanycast.adapters.crewai import serve_crew
from agentanycast.adapters.langgraph import serve_graph
from agentanycast.adapters.adk import serve_adk_agent
from agentanycast.adapters.openai_agents import serve_openai_agent
from agentanycast.adapters.claude_agent import serve_claude_agent
from agentanycast.adapters.strands import serve_strands_agent

await serve_crew(my_crew, card=card, relay="...")          # CrewAI
await serve_graph(my_graph, card=card, relay="...")         # LangGraph
await serve_adk_agent(my_agent, card=card, relay="...")     # Google ADK
await serve_openai_agent(my_agent, card=card, relay="...")  # OpenAI Agents SDK
await serve_claude_agent(prompt="...", card=card)           # Claude Agent SDK
await serve_strands_agent(my_agent, card=card)              # AWS Strands Agents
```

## Key Features

| | |
|---|---|
| **Native P2P encryption** | Noise_XX protects native peer streams. Inspect each protocol bridge's plaintext and trust boundaries separately. |
| **NAT traversal** | AutoNAT detection, DCUtR hole-punching, Circuit Relay v2 fallback. |
| **Skill-based routing** | Anycast addressing by capability. Relay skill registry with optional multi-relay federation. |
| **Decentralized identity** | Ed25519 keys, W3C DID (`did:key`, `did:web`, `did:dns`), Verifiable Credentials. |
| **A2A protocol** | Native implementation of Agent Card, Task, Message, Artifact, and the full task lifecycle. |
| **HTTP Bridge** | Bidirectional translation between P2P agents and standard HTTP A2A agents. |
| **MCP interop** | MCP Tool <-> A2A Skill mapping. Daemon runs as an MCP server (stdio + HTTP). |
| **Cross-language** | Python and TypeScript SDKs sharing the same daemon, protocol, and network. |

## Interoperability

| Ecosystem | Integration |
|---|---|
| [**A2A**](https://github.com/a2aproject/A2A) | Native implementation -- Agent Card, Task, Message, Artifact |
| **HTTP A2A** | Bidirectional HTTP Bridge between P2P and HTTP agents |
| [**MCP**](https://modelcontextprotocol.io/) | Daemon as MCP server; SDK maps MCP Tools <-> A2A Skills |
| [**ANP**](https://www.w3.org/community/anp/) | Agent Network Protocol bridge |
| **W3C DID** | `did:key`, `did:web`, `did:dns` identity + Verifiable Credentials |
| [**AGNTCY**](https://github.com/agntcy) | Agent directory integration + OASF record conversion |

## Deployment and interoperability

Implementing the transport in another client? The [standalone conformance driver](tests/roadmap/profile_peer/README.md#test-a-direct-implementation-without-the-sdk-or-daemon) runs eight direct HTTP cases against local executables and emits a JSON report. You can test a caller or an owner without installing a project SDK.

The [Private HTTP preview](docs/private-http-profile.md#install-the-offline-preview) includes a source builder for a platform-specific offline bundle. It verifies the installed task CLI, A2A and MCP forwarding, independent wire peer and relay replacement. Both peers need the preview daemon. The SDK's default native daemon download remains v0.7.2.

A2A and MCP define application interactions; network reachability and access controls also depend on deployment. Private networking, protocol gateways, and AgentAnycast can be combined according to the environment.

The [standalone client preview](examples/12-existing-service/README.md) lets two local assistants resume a text task with fresh credentials, the same private work record and the original trusted loopback service. The [new local preview](tests/roadmap/continuity-guide.md) adds optional partner agreements and checks the current work and approval before acting. [Try a handoff after a change of goal](examples/15-partnership/README.md) or review the [tested combinations and limitations](docs/m0-collaboration-baseline.md#s12-preview). [Roadmap v3](docs/development-roadmap.md#execution-queue) records the evidence and support decisions.

## Self-Hosted Relay

On a LAN, native peers can use mDNS where enabled. A direct connection requires a reachable address.

For relayed communication, choose a host reachable by both peers and restrict access to its management interfaces:

```bash
git clone https://github.com/AgentAnycast/agentanycast-relay.git && cd agentanycast-relay
docker compose up -d
```

Then point agents to it:

```python
async with Node(card=card, relay="/ip4/<IP>/tcp/4001/p2p/12D3KooW...") as node:
    ...
```

The relay forwards encrypted peer traffic and observes circuit metadata. The optional skill registry processes registrations separately. See the [relay trust model](docs/security-model.md#relay-trust-model).

## Repository Ecosystem

| Repository | Language | Description |
|---|---|---|
| **[agentanycast](https://github.com/AgentAnycast/agentanycast)** | -- | Documentation, protocol definitions ([`proto/`](proto/)), examples -- **you are here** |
| **[agentanycast-mcp](https://github.com/AgentAnycast/agentanycast-mcp)** | Python | MCP server for Claude, Cursor, VS Code, and 13+ AI tools |
| **[agentanycast-python](https://github.com/AgentAnycast/agentanycast-python)** | Python | Python SDK -- `pip install agentanycast` |
| **[agentanycast-ts](https://github.com/AgentAnycast/agentanycast-ts)** | TypeScript | TypeScript SDK -- `npm install agentanycast` |
| **[agentanycast-node](https://github.com/AgentAnycast/agentanycast-node)** | Go | Core daemon -- P2P networking, encryption, A2A engine |
| **[agentanycast-relay](https://github.com/AgentAnycast/agentanycast-relay)** | Go | Relay server + skill registry + multi-relay federation |

## Examples

Start with [01-hello-world](examples/01-hello-world/) or explore [all examples](examples/) -- including CrewAI, LangGraph, Google ADK, OpenAI Agents, Claude Agent SDK, and AWS Strands integrations.

## Documentation

| Guide | Description |
|---|---|
| [Development Roadmap](docs/development-roadmap.md) | Real collaboration use cases, value experiments, architecture, staged delivery, migration, and acceptance criteria |
| [Delegation trial worksheet](docs/delegation-trial.md) | Record a two-party handoff, the downstream decision and effort on both sides |
| [Private HTTP Preview](docs/private-http-profile.md) | Use standard A2A and MCP clients with paired peers and a self-hosted relay |
| [Private release check](examples/10-private-service/) | Verify a staged package over MCP with a time-limited peer grant |
| [Independent Roadmap Review](docs/roadmap-independent-review.md) | Independent findings on positioning, architecture, release gates, and maintenance scope |
| [Getting Started](docs/getting-started.md) | Install, run your first agent, connect two agents |
| [Architecture](docs/architecture.md) | Sidecar model, security, NAT traversal, federation |
| [Python SDK Reference](docs/python-sdk.md) | Node, AgentCard, TaskHandle, DID, framework adapters |
| [TypeScript SDK Reference](docs/typescript-sdk.md) | Complete TypeScript API reference |
| [Deployment Guide](docs/deployment.md) | Production relay, HTTP bridge, MCP server, metrics |
| [Protocol Reference](docs/protocol.md) | Wire format, task lifecycle, gRPC services |
| [Examples](docs/examples.md) | Anycast, adapters, streaming, LLM-powered agents |
| [FAQ & Troubleshooting](docs/faq.md) | Common questions and solutions |

## Contributing

Contributions welcome! See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines. A CLA bot will guide you on your first PR.

## License

SDKs and protocol definitions are [Apache-2.0](https://www.apache.org/licenses/LICENSE-2.0). Daemon and relay are [FSL-1.1-Apache-2.0](https://fsl.software/) -- each release auto-converts to Apache-2.0 after two years.

## Community

- [GitHub Discussions](https://github.com/AgentAnycast/agentanycast/discussions) -- questions, ideas, show & tell
- [GitHub Issues](https://github.com/AgentAnycast/agentanycast/issues) -- bug reports, feature requests
