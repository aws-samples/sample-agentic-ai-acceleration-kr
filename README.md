# Sample Agentic AI Acceleration KR

A curated archive of agentic AI code assets, sample implementations, and artifacts developed through the **Agentic AI Acceleration** program in Korea.

This repository serves as a reference collection for builders looking to explore agentic AI patterns and accelerate their own development — covering everything from production-grade agent architectures to reusable Claude Code tooling.

## Repository Structure

```
.
├── projects/    # Self-contained sample projects
├── plugin/      # 3a-plugin — Claude Code plugin reusable across projects
└── ...
```

## Projects

Each project lives in its own folder under `projects/` with a dedicated README and setup guide.

| Project | Description |
| --- | --- |
| [agentops-kit](./projects/agentops-kit) | An e-commerce data-analytics agent that demonstrates a full AgentOps pipeline: Gateway → Observability → Evaluation → Improvement. AWS Seoul Summit 2026 demo. |
| [claude-code-to-agentcore](./projects/claude-code-to-agentcore) | A step-by-step guide to promoting a Claude Code data-analytics agent (Skill, MCP, web search) to production on Amazon Bedrock AgentCore Runtime, Gateway, and Web Search with minimal code changes. |
| [agentic-text-to-sql-on-aws](./projects/agentic-text-to-sql-on-aws) | A production-oriented agentic text-to-SQL solution on Amazon Bedrock AgentCore, where a Strands Graph orchestrator turns natural language into safe, validated SQL using Runtime-hosted MCP tools and streams results to a CopilotKit UI over the AG-UI protocol. |
| [agent-platform-on-agentcore](./projects/agent-platform-on-agentcore) | A reference organizational agent platform on Amazon Bedrock AgentCore: code-deployed Runtime agents and no-code Harness agents share one chat UI, agents/MCP servers/skills are discovered and approved through AgentCore Registry, tools are consolidated behind AgentCore Gateway, and safety, quality, and cost are tracked with Bedrock Guardrails, AgentCore Evaluations, CloudWatch, and Cost Explorer. Deployed with Terraform via an installer TUI. |
| [knowledge-graph-agent-on-aws](./projects/knowledge-graph-agent-on-aws) | A Strands agent that answers natural-language questions over your own knowledge graph: describe the data in one `graph.yaml` (or introspect an existing graph), load CSVs into Neo4j or Amazon Neptune, and query it through generic, scope-aware graph tools plus a read-only Cypher fallback. Runs on Amazon Bedrock, deploys to AgentCore Runtime in a private VPC, and ships with a fictional sample dataset and a Strands Evals harness. |
| [code-emulator](./projects/code-emulator) | Runs a hardware-accelerated Android emulator inside an agent session on Amazon Bedrock AgentCore Runtime Instances with nested virtualization: a co-located builder runtime builds the sample app on the shared session volume, and the emulator runtime installs it and runs Espresso tests, with screenshots returned through `InvokeAgentRuntime`. |
| [agentic-rl-sandboxes-on-hyperpod](./projects/agentic-rl-sandboxes-on-hyperpod) | Connects rollout sandboxes to Harbor-based TRL GRPO training on Amazon SageMaker HyperPod (EKS) and compares two methods by measurement: self-hosted E2B on AWS over VPC peering and Amazon Bedrock AgentCore Runtime through a custom Harbor environment. Includes 56 data-analysis tasks, deployment scripts, step-time and cost breakdowns, and the raw results. |
| [backend-compose](./projects/backend-compose) | Runs end-to-end integration tests for a backend service inside an agent session on Amazon Bedrock AgentCore Runtime Instances: a `PRIVILEGED` agent starts its own Docker engine, brings up the service's open-source projects (Kafka and Redis in the example) and AWS Emulator in place of AWS managed services with `docker compose`, and runs the JUnit tests, with credential and network isolation for the code under test. |

> This table is updated whenever a new project is added.

## Tooling

| Tool | Description |
| --- | --- |
| [3a-plugin](./plugin) | A Claude Code plugin that helps you plan, track, and verify AWS-based AI agent projects. Use it as a reference companion while building. |

## Contributing

To add a new sample, see [CONTRIBUTING.md](CONTRIBUTING.md). Each project should be a self-contained folder with its own README and run instructions.

## Security

See [CONTRIBUTING](CONTRIBUTING.md#security-issue-notifications) for more information.

## License

This library is licensed under the MIT-0 License. See the [LICENSE](LICENSE) file.
