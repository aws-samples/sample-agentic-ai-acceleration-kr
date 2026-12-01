# AWSome AI Gateway

> ⚠️ **This is a sample/prototype for demonstration purposes only. Not production-ready; review and harden before any production use.**

> **Parallel development copy.** This folder starts as a copy of [`projects/awsome-ai-gateway`](../awsome-ai-gateway) at commit `7b4f8fd` and will change independently. For general use, start from `awsome-ai-gateway`.

[한국어 README](README.md)

A unified LLM Gateway for coding agents (Claude Code / Codex / Cowork). Authenticates via OIDC, auto-issues Virtual Keys, and routes each client and model to the right backend (Bedrock native / Bedrock Mantle / the OpenAI-compatible bedrock-runtime endpoint) and AWS account. Provides per-team/user/app budget management, rate limiting, model access control, usage tracking, server-side web search, and a natural-language **AI BI Assistant** for querying operational data.

---

## Architecture

![AWSome AI Gateway Architecture](docs/img/architecture-overview.png)

**▶ Architecture walkthrough (30 s)** — follows a request from SSO sign-in → Virtual Key issuance → model invocation → invocation log (CloudWatch Logs; bodies over 100 KB go to S3) → AgentCore.

https://github.com/user-attachments/assets/ed664a74-21fc-4ea0-8a58-83d06805d374

Authentication, billing, and governance happen at a single gateway. Requests are then routed to different AWS accounts/backends based on the client type. Routing is **data-driven** — determined by `routing_profiles` table rows (Redis-cached, TTL 300s), not code.

> The diagram: every gateway service runs on EKS Fargate in the Seoul region, and requests fan out to Bedrock in
> the AWS account chosen for the app (or the model): Claude Code / Cowork / Codex. Per-request usage (tokens, cost) is
> written to Aurora by the Cost Management worker. Bedrock model invocation logs (prompt and response bodies) are
> an **optional** feature: when enabled, Bedrock writes them to CloudWatch Logs, with bodies too large for CloudWatch
> going to S3, and the Admin API audit endpoints (`/admin/audit/invocation-log/*`) query and reconcile them.
> AgentCore (Runtime + WebSearch Gateway), IAM Identity Center/Cognito (SSO) and CloudWatch/CloudTrail/KMS complete
> the picture. Data-plane detail:

```
[Claude Code]  [Codex]  [Cowork]
   │  api-key-helper (OIDC token → VK auto-issue; Cowork uses app config)
   ▼
[Admin API]  ── OIDC (Cognito) verification → VK issuance (POST /v1/auth/exchange)
   │
   ▼
Client ──Bearer VK──→ [Gateway Proxy] ── Auth · Client ID · Budget · RateLimit · Downgrade
                              │            → Routing profile → backend dispatch
                              │
          ┌───────────────────┼───────────────────────────────┐
          ▼                    ▼                               ▼
   claude-code               codex                          cowork
   Bedrock NATIVE            Bedrock Mantle (default) /     Bedrock Mantle
   (boto3 invoke_model)      bedrock-runtime OpenAI-compat  (Anthropic Messages)
                             (OpenAI Responses / Chat)
   Cross-account STS         In-account IRSA                Cross-account STS
   Transparent fallback      GPT-5.6 Terra default (0028)   Opus 4.8 (cowork-opus)
                             Mantle bearer / runtime SigV4  httpx AsyncClient
          │
          ▼
   [Redis] + [Aurora PostgreSQL]   ← Budget / RateLimit / cost stream / aggregation

── Server-side Web Search (Architecture C, routing profile web_search_enabled=True) ──
Gateway injects web_search tool → intercepts model tool_use → AgentCore Gateway
managed WebSearch (MCP over httpx, SigV4/IRSA, us-east-1) → re-injects results.
Zero client-side configuration.

── Operator BI (admin-chat-agent) ──
[Admin UI /chat] ─SSE─→ [Admin API proxy] ─SigV4─→ [Bedrock AgentCore Runtime]
                                                      │ agents-as-tools (Strands)
                                                      │  Orchestrator (Opus)
                                                      │  ├ SQL Specialist → [query_db Lambda] → Aurora (read-only)
                                                      │  ├ Code Specialist → Code Interpreter
                                                      │  ├ SQL Validator
                                                      │  ├ Viz Specialist → chart spec
                                                      │  ├ Report Specialist
                                                      │  └ L3 self-consistency
                                                      ▼ Real-time streaming (SSE) + heartbeat
```

**Multi-account summary**

| Item | Account | Region | Backend | API | Cross-account |
|------|---------|--------|---------|-----|---------------|
| Main deployment (all gateway services + Aurora + AgentCore Runtime/web-search GW + ECR) | `123456789012` | ap-northeast-2 | — | — | gateway-proxy IRSA lives here |
| claude-code | `333344445555` | ap-northeast-2 | Bedrock NATIVE (invoke_model) | Anthropic Messages | STS AssumeRole (ExternalId=`claude-code-bedrock`), transparent in-account fallback on failure |
| codex | `123456789012` (in-account) | us-east-2 | Bedrock Mantle GPT-5.6 (default `codex-gpt-5.6-terra`) or bedrock-runtime (`gpt-5.6-*`, `gpt-6*`) | OpenAI Responses (`/v1/responses`), Chat (`/v1/chat/completions`, runtime) | none — pod IRSA credentials |
| cowork | `222233334444` | ap-northeast-1 | Bedrock Mantle Opus 4.8 | Anthropic Messages | STS AssumeRole (ExternalId=`cowork-bedrock`) |

- Cross-account uses `STS AssumeRole(DurationSeconds=3600)` + an optional `ExternalId`. For claude-code (native), `BedrockAccountClientProvider` vends and caches clients keyed by `(role_arn, region, external_id)`; if the app-profile assume fails, the gateway falls back transparently to its own account, so claude-code requests do not fail.
- **Per-model target account** (migrations `0043`–`0045`): register a role in the admin console's AWS account registry and pick an account per model; all three paths (native / Mantle / bedrock-runtime) then sign as that account. Precedence is alias account → app-profile account → gateway IRSA; if the alias account cannot be assumed, the request ends with HTTP 500 instead of being sent from another account. The serving account of each request is recorded in `usage.usage_logs.aws_account_id`. Setup: [`docs/guides/multi-account-bedrock-setup.md`](docs/guides/multi-account-bedrock-setup.md) (Korean).
- The provider registry has 5 adapters: `BEDROCK` (boto3), `OPENMODEL` (httpx vLLM), `BEDROCK_MANTLE` (cowork), `BEDROCK_MANTLE_OPENAI` (codex, Mantle), `BEDROCK_RUNTIME_OPENAI` (GPT-5.6/6, bedrock-runtime SigV4).

> Full component / account / data-plane details: [`ARCHITECTURE.md`](ARCHITECTURE.md).

**Supported models and how they are registered**

The model allow-list is **DB-driven**. `services/router_service.py` resolves aliases from
`model.model_aliases` (cached in Redis for 300s) and blocks only on `status='INACTIVE'`.
Enabling a new model therefore means **adding an alias row via migration** — the Helm value
`BEDROCK_ALLOWED_MODELS` is dead config with no code consumers (silently ignored, no error;
annotated as such in the chart).

| Family | Alias | Backend entrypoint | Registered by |
|--------|-------|--------------------|---------------|
| Claude Fable | `claude-fable-5`, `claude-fable-5-1` | `global.anthropic.claude-fable-5{,-1}` | migration `0042` |
| Claude 5.5 | `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5` | `global.anthropic.claude-{opus,sonnet,haiku}-5-5` | migration `0041` |
| Claude 5 | `claude-opus-5`, `claude-sonnet-5` | `global.anthropic.claude-{opus,sonnet}-5` | migration `0027` |
| Claude 4.x | `claude-opus-4-*`, `claude-sonnet-4-*`, `claude-haiku-4-5` | `global.anthropic.claude-*` | baseline–`0004` |
| GPT-6 / 6.1 | `gpt-6-{astra,sol,luna}`, `gpt-6.1-sol` | `us.openai.gpt-6*` (bedrock-runtime, us-east-2) | migration `0041` |
| GPT-5.6 | `gpt-5.6-{sol,terra,luna}` | `us.openai.gpt-5.6-*` (bedrock-runtime, us-east-2) | migration `0032` |
| GPT-5.6 (codex) | `codex-gpt-5.6-{sol,terra,luna}` | `openai.gpt-5.6-*` (Mantle, us-east-2) | migration `0025` |
| GPT-5.5 (codex) | `codex-gpt` | `openai.gpt-5.5` (Mantle, us-east-2) | migration `0017` |

- Migration `0028` switches the codex default from `codex-gpt` (5.5) to **`codex-gpt-5.6-terra`**.
  Flush the `routing_profile:codex` Redis key (or wait out the 300s TTL) for it to take effect.
- **Fable 5 / 5.1 need an account setting before they can be called.** The Bedrock data retention mode
  must be `aws_review` in the request Region of the account that executes the request
  (`PUT https://bedrock.<region>.amazonaws.com/data-retention`); otherwise every call is a 400. With it on,
  Fable traffic is retained for up to 30 days and may be reviewed by AWS (other models are unaffected).
  Cross-account clients need it in that account too — see the migration `0042` docstring.
- The OpenAI-compatible bedrock-runtime endpoint (`gpt-5.6-*`, `gpt-6*`) also needs IAM to allow the
  `project/default` resource; without it every call is a 401 even when the model ARNs are allowed
  (see the `bedrock_allowed_model_arns` comment).
- `service_tier: "ultrafast"` (6x Standard) on GPT-6 Astra / 6.1 Sol is refused by the gateway with a 400:
  only Standard rates are registered, so letting it through would bill more than the budget deducts
  (`gateway-proxy/src/app/services/service_tier_gate.py`).
- ⚠️ **A migration alone is not enough.** Invoking a `global.anthropic.*` inference profile requires
  `bedrock:InvokeModel` on **both the profile and the foundation model it points at**. The profile
  pattern matches any generation, but the foundation-model patterns pin a generation — so if you
  don't widen those too, **a new model silently returns AccessDenied**. When adding a model, also
  update `bedrock_allowed_model_arns` in
  `deployment/terraform/environments/llm-gateway-{dev,prod}/variables.tf` and apply.
  (Mantle/GPT resources are model-wildcarded, so adding a model needs no IAM change — only adding a **region** does.)

**SSE streaming timeouts**

| Setting | Default | dev | prod | Meaning |
|---------|---------|-----|------|---------|
| `STREAM_IDLE_TIMEOUT` | 240 | 240 | 540 | Max gap between chunks. On timeout the gateway emits an `event: error` (timeout_error) frame and closes cleanly — **tokens streamed so far are still recorded** as usage. |
| `STREAM_DISCONNECT_DRAIN_TIMEOUT` | 30 | 30 | 30 | How long upstream keeps being consumed after the client disconnects. At 0, billing for early-cancelled requests is lost. |

⚠️ `STREAM_IDLE_TIMEOUT` **must be strictly less than the ALB `idle_timeout`** (dev 300s / prod 600s).
If it is equal or greater, the ALB cuts the connection first and clients see a truncated stream
instead of a clean SSE error frame. The lower bound is upstream time-to-first-token — Opus extended
thinking exceeds 60s. Tune via `gatewayProxy.streaming.{idleTimeout,disconnectDrainTimeout}`.

---

## Demo

| Demo | Link |
|------|------|
| AWSome AI Gateway — Promo video (48 s) | [<img src="docs/video/awsome-ai-gateway-promo-en.jpg" width="480" alt="Promo video">](https://github.com/user-attachments/assets/30e922ad-61a1-4c36-b2ec-2129f0bca44a)<br>▶ Play |
| AWSome AI Gateway — Architecture walkthrough (30 s) | [<img src="docs/video/architecture-walkthrough-en.jpg" width="480" alt="Architecture walkthrough">](https://github.com/user-attachments/assets/ed664a74-21fc-4ea0-8a58-83d06805d374)<br>▶ Play |
| AWSome AI Gateway — Overview & Demo ① | [![Demo 1](https://img.youtube.com/vi/vp-Zsb5BocI/0.jpg)](https://youtu.be/vp-Zsb5BocI) |
| AWSome AI Gateway — Overview & Demo ② | [![Demo 2](https://img.youtube.com/vi/NDDsjHrkXMQ/0.jpg)](https://youtu.be/NDDsjHrkXMQ) |

> Promo video music: Stomp Rap \| Adrenaline — Alex-Productions / Alex Cristoforetti, from [Pixabay](https://pixabay.com/music/introoutro-stomp-rap-adrenaline-133120/) (Pixabay Content License). Edited for this video.

---

## Advantages over Other Open-Source LLM Proxies

### Security Architecture: Re-origination vs Relay

Typical open-source LLM proxies **relay** client requests to upstream. Even with header manipulation or filtering, the fundamental approach is "pass through and selectively block" — a single configuration gap can leak credentials.

AWSome AI Gateway uses **re-origination**. Inbound requests are deconstructed; only explicitly allowed fields are extracted; a new request is built from scratch with the gateway's own credentials (IRSA/SigV4/broker). Client keys (VK) never reach the upstream model. Upstream headers never reach the client. There is no configuration that weakens this boundary — security is structural.

### Token Usage Accuracy

| Aspect | Other Open-Source | AWSome AI Gateway |
|--------|------------------|-------------------|
| Primary accounting | Provider usage field (same) | Provider usage field (same) |
| When usage field is incomplete/missing | Local tiktoken approximation (significant error on Claude models) | **Bedrock invocationMetrics** as billable ground truth + **Bedrock CountTokens API** for estimation on the models Bedrock can count (Haiku 4.5, Sonnet 4.5/4.6, Opus 4.5/4.6). Opus 4.7 and later and the 5 family are not supported by Bedrock CountTokens, so they fall back to a tiktoken approximation |

### Cost Preservation on Stream Interruption

| Aspect | Other Open-Source | AWSome AI Gateway |
|--------|------------------|-------------------|
| When cost is recorded | Only on natural stream completion (all-or-nothing) | Text accumulated during stream + partial cost recorded on interruption |
| Result of mid-stream disconnect | Tokens already consumed are recorded as **$0** (cost logic is skipped entirely) | Text up to the break point is measured (CountTokens API on supported models, an approximation otherwise) → **partial cost preserved** |

→ "Inaccuracy" and "loss" are different problems. Other proxies may inaccurately record completed streams, but mid-stream interruptions record nothing at all. We record an interrupted stream as the usage up to the break, never as zero.

### Cost Recording Worker Fault Tolerance

| Aspect | Other Open-Source | AWSome AI Gateway |
|--------|------------------|-------------------|
| Architecture | Single leader flushes to DB (Redis-lock-based leader election) | **Redis Stream Consumer Group** — leaderless, multiple workers consume in parallel |
| On leader failure | Cost recording stalls for lock TTL duration (single point of failure) | Remaining pods continue consuming immediately (no single point of failure) |
| Deadlock prevention | Redis lock blocks concurrent writes | Redis distributes messages without overlap — no locks needed |

### Cascade Failure Prevention

| Aspect | Other Open-Source | AWSome AI Gateway |
|--------|------------------|-------------------|
| Process structure | Request handling, billing, logging, scheduler in one monolithic event loop | Cost recording (cost-recorder-worker), notifications (notification-worker), scheduler run as **separate processes** |
| Failure propagation | Billing flush delay directly stalls request processing | Worker failures do not affect the gateway core |

---

## Key Features

- **Gateway Core** — OIDC → Virtual Key auto-issuance, 3-client × 2 API formats (Anthropic Messages / OpenAI Responses) routing, per-client backend dispatch (Bedrock native / Mantle). Per-team/user/app budgets (HARD_BLOCK / SOFT_WARNING / THROTTLE), rate limits (USER / TEAM / GLOBAL scopes), model ACL, auto-downgrade, usage/ROI aggregation.
- **Multi-app Governance (Phase 2)** — Per-user model allow-list (overrides team policy), per-user client ACL (restrict which apps a user can access), per-app budget/rate-limit separation. Data-driven routing profiles underpin all governance.
- **Per-model AWS accounts** — Choose which AWS account calls and pays for each model (migrations `0043`–`0045`, the AWS account panel on the admin console's Models page). Quota, billing and model access follow that account, and each request's serving account is recorded with its usage.
- **Bedrock model invocation log audit (optional)** — Enabling the Terraform module `bedrock-invocation-logging` (off by default) makes Bedrock write prompt and response bodies to CloudWatch Logs, with bodies too large for CloudWatch going to S3 (full delivery to S3 is deliberately off). admin-api `GET /admin/audit/invocation-log/{config,reconcile,{bedrock_request_id}}` reconciles them with the gateway's usage records through Logs Insights.
- **Service Tokens** — Long-lived bearer tokens for external (non-OIDC) systems. Issue / rotate / revoke via admin-api. Only the prefix is stored; full token returned once at issuance.
- **Resilience** — Readiness gate (`/health/ready`, 503 on degradation), invalid-VK fast rejection (no DB session opened), DB pool tuning (10s `pool_timeout` fast-fail), Redis circuit breaker with in-memory rate-limit fallback, response header leak prevention, security event detector with LRU OOM defense, cost stream spooling on Redis blip.
- **Server-side Web Search (Architecture C)** — Gateway injects `web_search` tool, intercepts model `tool_use`, calls AgentCore managed WebSearch (MCP/SigV4). Zero client configuration — just ask and get searched answers. Supports both Anthropic/Responses formats.
- **Claude Code Auto mode verdicts on Bedrock** — Forwards only the `anthropic-beta` values Bedrock accepts (`dangerous-tool-use` + `safeguards`, etc.) into the body's `anthropic_beta`, so Bedrock makes the Auto mode safety calls (no local classifier requests or billing notice). Verdicts survive web-search responses; the Anthropic-only advisor tool is stripped. List: `BEDROCK_FORWARD_BETAS` (blank = off) · test records and update checks: [`docs/beta-headers/`](docs/beta-headers/README.md) (Korean) · verify: `deployment/scripts/check-safeguards-passthrough.py`
- **Admin UI (Next.js 14)** — Dashboard (KPI, cost trends, model/client share donuts, team/user ranking), user/team/model/budget/rate-limit management, real-time monitoring, `/chat` BI assistant. Light/dark glass design.
- **AI BI Assistant (`/chat`)** — Natural language → validated SQL (text2SQL) → Aurora query → markdown table + recharts chart. Agents-as-tools orchestrator on AWS Strands + Bedrock AgentCore Runtime. Real-time token streaming + heartbeat.

---

## Security Design

Security is solved structurally, not by configuration:

| Layer | Mechanism | Why it's safe |
|-------|-----------|---------------|
| Request body | Whitelist reconstruction (13 allowed fields only) | Arbitrary client fields never reach upstream |
| Upstream auth | Gateway mints its own credentials (SigV4 / Mantle bearer) | Client key (VK) is never forwarded — auth boundary fully separated |
| Response headers | Gateway-only injection (budget/rate-limit/request-id) | Upstream headers are not relayed to client |
| Model/client ACL | Per-user allow-list enforced at middleware layer | Unauthorized model or app access returns 403 |
| Invalid key flood | Redis-first validation; DB session not opened for invalid keys | Connection pool exhaustion attack neutralized |

This is **re-origination**, not relay. There is no path for headers to leak.

---

## Guides

| Audience | Document | Description |
|----------|----------|-------------|
| Deployer (Infra Engineer) | [`guides/deployer-guide.md`](guides/deployer-guide.md) | EKS Fargate deployment, Terraform, Helm, secrets, monitoring |
| Admin (Operator) | [`guides/admin-guide.md`](guides/admin-guide.md) | Admin console sign-in (dev and prod), user/team management, budgets, rate limits, models, incident response |
| End User (Developer) | [`guides/user-guide.md`](guides/user-guide.md) | CLI install, login, Claude Code integration, troubleshooting |
| 3-client Onboarding (all OS) | [`guides/QUICKSTART.md`](guides/QUICKSTART.md) | Claude Code / Codex / Cowork × macOS · Linux · Windows |
| Deployer / Admin | [`docs/guides/multi-account-bedrock-setup.md`](docs/guides/multi-account-bedrock-setup.md) | Per-model target AWS account: roles, IAM, migrations, console, rollback (Korean) |

Step-by-step deployment: [`deployment/docs/eks-fargate/`](deployment/docs/eks-fargate/). Secrets contract: [`deployment/docs/secrets-contract.md`](deployment/docs/secrets-contract.md).

> ⚠️ **Upgrading an existing install:** environments installed with older versions (EKS 1.31, LBC chart 1.8.2, ESO chart 0.10.4, etc.) must pin `eks_cluster_version`, `eks_addon_versions`, `alb_controller_chart_version`, and `external_secrets_chart_version` (and `external_secrets_serve_v1beta1`) to their live values in `terraform.tfvars` before applying a newer `main`, then follow [`09-upgrade-131-to-136.md`](deployment/docs/eks-fargate/09-upgrade-131-to-136.md) (Korean). EKS 1.31 extended support ends on 2026-11-26.

---

## Services

Helm deploys 6 Deployments + 1 Job. The admin-chat-agent is hosted separately on Bedrock AgentCore Runtime.

| Service | Role |
|---------|------|
| **gateway-proxy** | User API entry point. VK auth, client identification, backend routing, rate limiting, Bedrock/Mantle invocation |
| **admin-api** | Management REST API. OIDC→VK issuance, budget/rate-limit/model CRUD, `/chat` AgentCore proxy |
| **admin-ui** | Next.js 14 management dashboard |
| **scheduler** | ROI aggregation + VK expiration cleanup (singleton, reuses admin-api image) |
| **notification-worker** | Budget threshold alerts (default: mock provider) |
| **cost-recorder-worker** | Redis Stream → Aurora cost recording + daily aggregation |
| **migration** | Alembic DB migration (helm pre-install/pre-upgrade Job, head=`0045`) |
| **admin-chat-agent** | BI assistant on Bedrock AgentCore Runtime (not in EKS). Connected via `AGENTCORE_RUNTIME_ARN` env |

---

## Quick Start (User)

```bash
# 1. Set environment (provided by your admin)
export OIDC_ISSUER_URL="..."
export OIDC_CLIENT_ID="..."
export ADMIN_API_URL="..."
export ANTHROPIC_BASE_URL="..."

# 2. Onboard (macOS / Linux)
bash scripts/onboard-macos-linux.sh
# With Claude Code auto-setup:
bash scripts/onboard-macos-linux.sh --setup-claude-code

# 3. Start using
claude
```

- **Claude Code**: `gateway-cli setup` creates managed settings (`50-gateway.json`)
- **Codex**: `~/.codex/config.toml` → `model_provider=gateway`, `wire_api=responses`, `base_url=<BASE>/v1`
- **Cowork**: App config JSON with 5 keys (`inferenceProvider` / `inferenceGatewayBaseUrl` / `inferenceGatewayApiKey` / `inferenceGatewayAuthScheme` / `inferenceCredentialKind:"static"`)

> Detailed guide: [`guides/QUICKSTART.md`](guides/QUICKSTART.md). Container-isolated execution: [`gateway-clients/README.md`](gateway-clients/README.md).

---

## Quick Start (Operator — BI Assistant)

After logging into Admin UI, use the **Chat** menu (or bottom-right BI Chat button) to query operational data in natural language. Requires ADMIN or TEAM_LEADER role.

```
Examples:
  "Show total cost per user this month as a table and chart"
  "Model call volume trend for the last 30 days"
  "Teams that reached 80% of budget"
  "Top user getting 429s in the last 24h"
```

---

## Project Structure

| Path | Description |
|------|-------------|
| `gateway-proxy/` | Data plane (FastAPI, VK auth + client identification + Bedrock/Mantle proxy) |
| `admin-api/` | Control plane (model/team/budget/VK REST API + scheduler entrypoint) |
| `admin-ui/` | Next.js 14 management UI (dashboard/monitoring + `/chat` BI) |
| `admin-chat-agent/` | BI assistant — Strands agents-as-tools + AgentCore Runtime |
| `cost-recorder-worker/` | Redis Stream → Aurora cost recorder |
| `notification-worker/` | Budget threshold alert worker |
| `db/` | Alembic migration source (head=`0045`) |
| `gateway-cli/` | User CLI (`gateway-cli`, `api-key-helper`, `statusline`) |
| `gateway-clients/` | Claude-code/Codex container isolation utilities (`claude-box`/`codex-box` + `gw.sh`) |
| `scripts/` | Onboarding scripts (macOS/Linux/Windows) + IAM scripts |
| `deployment/charts/` | Helm chart + values: `values.yaml` (base) + EKS Fargate `{dev,prod,prod-loadtest}` (4 total). EKS only |
| `deployment/terraform/` | Terraform modules (VPC, EKS, Aurora, ElastiCache, Cognito, IRSA, ALB, ESO, Bedrock invocation logging) |
| `guides/` | Final guides (deployer/admin/user/quickstart) |

---

## Original Builders

| Name | Role | Contact |
|------|------|---------|
| **Kyutae Park, Ph.D.** | AWS AI Specialist Solutions Architect | [Email](mailto:kyutae@amazon.com) |
| **Minjae An** | AWS Forward Deployed DL Architect | [Email](mailto:aminjae@amazon.com) |

## Contributors

| Name | Role | Contact |
|------|------|---------|
| **Charlie Chang** | AWS Sr. Generative AI Strategist | [Email](mailto:subchang@amazon.com) |
| **Debasish Mishra** | AWS Sr. Data Scientist | [Email](mailto:misdebas@amazon.com) |
| **Gonsoo Moon** | AWS Sr. AI Specialist Solutions Architect | [Email](mailto:moongons@amazon.com) |
| **Sue Cha** | AWS Deep Learning Architect | [Email](mailto:suecha@amazon.com) |
| **Yash Shah** | AWS Data Science Manager | [Email](mailto:syash@amazon.com) |
| **Youngjoon Choi** | AWS Sr. AI Specialist Solutions Architect Manager | [Email](mailto:choijoon@amazon.com) |

---

**Built with ❤️ by AWS Specialist SA Team and GenAIIC**

---

## License

This sample code is made available under a modified MIT license (MIT-0). See the [LICENSE](LICENSE) file.
