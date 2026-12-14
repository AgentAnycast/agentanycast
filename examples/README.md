# Examples

## Follow work across agents

| Example | What to observe |
| --- | --- |
| [13 · Build investigation](13-build-investigation/) | Identify a mismatched wheel and keep the original evidence |
| [15 · Partnership](15-partnership/) | Compare an offer, require separate approval and reopen a changed ticket |
| [16 · Independent job](16-independent-job/) | Run the standard-library exercise and reconcile an uncertain job |
| [17 · Decision study](17-decision-study/) | Compare native tools, receipts and Work under the same failures |

## Start Here

| Example | Description | Difficulty |
|---------|-------------|:---:|
| [00-quick-demo](00-quick-demo/) | Terminal demos -- see AgentAnycast in action | Beginner |
| [01-hello-world](01-hello-world/) | Minimal echo agent in Python and TypeScript | Beginner |
| [10-private-service](10-private-service/) | Pair a release coordinator with a read-only MCP inventory tool, verify a staged release and revoke access | Intermediate |
| [11-release-knowledge](11-release-knowledge/) | Compare approved build snapshots over A2A with owner-controlled disclosure | Intermediate |

[12-existing-service](12-existing-service/) · Use an existing loopback A2A endpoint from a standalone CLI and MCP client preview without installing nodes.

[14-private-compatibility](14-private-compatibility/) · Compare a ticket, native A2A and Work with two independent owners that disclose no conversation history.

## Framework Adapters

Turn existing agent frameworks into P2P agents with one function call.

| Example | Description | Framework |
|---------|-------------|-----------|
| [02-crewai-p2p](02-crewai-p2p/) | Run a CrewAI crew as a P2P service | CrewAI |
| [03-langgraph-agent](03-langgraph-agent/) | LangGraph state machine over P2P | LangGraph |
| [06-google-adk](06-google-adk/) | Google ADK agent as P2P service | Google ADK |
| [07-openai-agents](07-openai-agents/) | OpenAI Agents SDK over P2P | OpenAI Agents |
| [08-claude-agent-sdk](08-claude-agent-sdk/) | Claude Agent SDK over P2P | Claude |
| [09-aws-strands](09-aws-strands/) | AWS Strands agent runtime over P2P | AWS Strands |

## Advanced

| Example | Description |
|---------|-------------|
| [04-mcp-bridge](04-mcp-bridge/) | MCP Tool <-> A2A Skill bridging |
| [05-skill-discovery](05-skill-discovery/) | Anycast routing by skill with relay |

## Quick Start

Don't want to write code? Try the CLI:

```bash
pip install agentanycast && agentanycast demo
```
