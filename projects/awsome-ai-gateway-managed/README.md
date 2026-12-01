# AWSome AI Gateway

> ⚠️ **This is a sample/prototype for demonstration purposes only. Not production-ready; review and harden before any production use.**

> **평행 개발용 사본입니다.** 이 폴더는 [`projects/awsome-ai-gateway`](../awsome-ai-gateway)의 `7b4f8fd` 시점 사본에서 출발해 따로 바뀌어 갑니다. 일반적인 사용에는 `awsome-ai-gateway`를 쓰세요.

[English README](README.en.md)

> 사내 코딩 에이전트를 위한 통합 LLM 게이트웨이 (관리 콘솔 브랜드: **AWSome AI Gateway**)

사내 코딩 에이전트(Claude Code / Codex / Cowork) 사용자를 위한 통합 LLM 게이트웨이. OIDC 인증 기반으로 Virtual Key를 자동 발급하고, 클라이언트·모델별로 알맞은 백엔드(Bedrock native / Bedrock Mantle / bedrock-runtime OpenAI 호환)와 AWS 계정으로 요청을 프록시합니다. 팀/사용자/앱(client)별 예산 관리, Rate Limit, 모델 접근 제어, 사용량 추적, 서버사이드 웹서치, 그리고 자연어로 운영 데이터를 질의하는 **AI BI 어시스턴트(admin-chat-agent)**를 제공합니다.

---

## 아키텍처

![AWSome AI Gateway 아키텍처](docs/img/architecture-overview.png)

**▶ 아키텍처 워크스루 (30초)** — SSO 로그인 → Virtual Key 발급 → 모델 호출 → Invocation log(CloudWatch Logs, 100 KB 넘는 본문은 S3) → AgentCore 순서로 요청이 지나는 길을 따라갑니다.

https://github.com/user-attachments/assets/fc237aac-adc9-4ca2-b1b1-302d82904f1e

인증·과금·거버넌스는 단일 게이트웨이에서 처리하되, 요청은 클라이언트(client) 종류에 따라 서로 다른 계정·백엔드로 분기합니다. 게이트웨이의 백엔드 라우팅은 코드가 아니라 `model.routing_profiles` 테이블 row로 데이터 드리븐하게 결정되며(`RoutingProfileLoader`가 Redis TTL 300s 캐시), 미등록/disabled인 client는 기본 Bedrock 경로로 폴백합니다.

> 위 다이어그램: Seoul 리전 EKS Fargate에서 게이트웨이 전 서비스가 돌고, 요청은 앱(또는 모델)별 AWS 계정의
> Bedrock으로 분기됩니다(Claude Code / Cowork / Codex). 요청별 사용량(토큰·비용)은 Cost Management 워커가
> Aurora에 기록하고, Bedrock 모델 호출 로그(프롬프트·응답 본문)는 **선택 기능**으로 켜면 CloudWatch Logs에,
> 큰 본문은 S3에 저장되며 Admin API 감사 API(`/admin/audit/invocation-log/*`)로 대조·조회합니다. AgentCore(Runtime + WebSearch Gateway),
> IAM Identity Center/Cognito(SSO), CloudWatch/CloudTrail/KMS가 함께 구성됩니다. 아래는 데이터플레인 상세:

```
[Claude Code]  [Codex]  [Cowork]
   │  api-key-helper (OIDC 토큰 → VK 자동 발급; Cowork은 앱 config)
   ▼
[Admin API]  ── OIDC(Cognito) 검증 → VK 발급 (POST /v1/auth/exchange, id_token 사용)
   │
   ▼
클라이언트 ──Bearer VK──→ [Gateway Proxy] ── 인증·client 식별·예산·RateLimit·다운그레이드
                              │            → 라우팅 프로파일(routing_profiles)로 백엔드 분기
                              │
          ┌───────────────────┼───────────────────────────────┐
          ▼                    ▼                               ▼
   claude-code               codex                          cowork
   Bedrock NATIVE            Bedrock Mantle (기본) /         Bedrock Mantle
   (boto3 invoke_model)      bedrock-runtime OpenAI 호환     (Anthropic Messages)
                             (OpenAI Responses / Chat)
   계정 333344445555          게이트웨이 계정(in-account)      계정 222233334444
   (ap-northeast-2)          (us-east-2, 오하이오)           (ap-northeast-1, 도쿄)
   STS AssumeRole            assume 없음 — pod IRSA 직접      STS AssumeRole
   ExternalId=claude-code-…  GPT-5.6 Terra 기본(0028)        ExternalId=cowork-…
   실패 시 게이트웨이 계정    Mantle bearer /                 Opus 4.8 (cowork-opus)
   투명 폴백                  bedrock-runtime SigV4           httpx AsyncClient
          │
          ▼
   [Redis] + [Aurora PostgreSQL]   ← 예산/RateLimit/비용 스트림/집계

── 서버사이드 웹서치 (아키텍처 C, routing profile web_search_enabled=True 일 때) ──
게이트웨이가 web_search 툴 주입 → 모델 tool_use 인터셉트 → AgentCore Gateway 관리형
WebSearch(MCP over httpx, SigV4/IRSA, us-east-1 전용) 호출 → 결과 재투입 → 최종 답변 스티칭.
클라이언트 무설정. (글로벌 kill-switch 기본 off)

── 운영자 BI (admin-chat-agent) ──
[Admin UI /chat] ─SSE─→ [Admin API proxy] ─SigV4─→ [Bedrock AgentCore Runtime]
                                                      │ agents-as-tools (Strands)
                                                      │  Orchestrator(Opus)
                                                      │  ├ SQL Specialist ─→ [query_db Lambda] ─→ Aurora(read-only)
                                                      │  ├ Code Specialist ─→ Code Interpreter
                                                      │  ├ SQL Validator
                                                      │  ├ Viz Specialist ─→ chart spec
                                                      │  ├ Report Specialist
                                                      │  └ L3 self-consistency(ask_sql_verified)
                                                      ▼ 실시간 스트리밍(SSE) + heartbeat
```

**멀티계정 정리**

| 항목 | 계정 | region | 백엔드 | API 규격 | cross-account |
|------|------|--------|--------|------|---------------|
| 메인 배포 (게이트웨이 전 서비스 + Aurora + AgentCore Runtime/웹서치 GW + ECR) | `123456789012` | ap-northeast-2 | — | — | gateway-proxy IRSA 가 이 계정 |
| claude-code | `333344445555` | ap-northeast-2 | Bedrock NATIVE (invoke_model) | Anthropic Messages | STS AssumeRole(ExternalId=`claude-code-bedrock`), 실패 시 게이트웨이 계정 in-account 투명 폴백 |
| codex | `123456789012` (in-account) | us-east-2 | Bedrock Mantle GPT-5.6(기본 `codex-gpt-5.6-terra`) 또는 bedrock-runtime(`gpt-5.6-*`, `gpt-6*`) | OpenAI Responses (`/v1/responses`), Chat (`/v1/chat/completions`, runtime) | 없음 — pod IRSA creds 직접 사용 |
| cowork | `222233334444` | ap-northeast-1 | Bedrock Mantle Opus 4.8 | Anthropic Messages | STS AssumeRole(ExternalId=`cowork-bedrock`) |

- cross-account는 `STS AssumeRole(DurationSeconds=3600)` + 선택적 `ExternalId`. claude-code(native)의 클라이언트는 `BedrockAccountClientProvider`가 `(role_arn, region, external_id)` 키로 vend/캐시합니다. 앱 프로필 경로에서 assume 이 실패하면 게이트웨이 계정(in-account) 클라이언트로 투명 폴백하므로 claude-code 요청은 죽지 않습니다.
- **모델(alias)별 대상 계정**(migration `0043`~`0045`): 관리 콘솔의 AWS 계정 레지스트리에 역할을 등록하고 모델마다 계정을 고르면, 세 경로(native / Mantle / bedrock-runtime) 모두 그 계정으로 서명해 호출합니다. 우선순위는 alias 계정 → 앱 프로필 계정 → 게이트웨이 IRSA 이고, alias 계정으로 전환하지 못하면 다른 계정으로 대신 호출하지 않고 HTTP 500 으로 끝납니다. 요청별 서빙 계정은 `usage.usage_logs.aws_account_id` 에 남습니다. 설정 절차: [`docs/guides/multi-account-bedrock-setup.md`](docs/guides/multi-account-bedrock-setup.md).
- codex/cowork Mantle bearer는 `MantleCredentialBroker`가 assumed creds에서 `BedrockTokenGenerator`로 발급해 `(role, region)`으로 캐시합니다.
- provider registry는 5개 어댑터: `BEDROCK`(boto3), `OPENMODEL`(httpx vLLM), `BEDROCK_MANTLE`(cowork), `BEDROCK_MANTLE_OPENAI`(codex, Mantle), `BEDROCK_RUNTIME_OPENAI`(GPT-5.6/6, bedrock-runtime SigV4).

> 컴포넌트·계정·데이터플레인 전체 상세는 레포 루트 [`ARCHITECTURE.md`](ARCHITECTURE.md) 참조.

**지원 모델과 등록 방식**

모델 허용 목록은 **DB 주도**입니다. `services/router_service.py` 가 `model.model_aliases` 에서
alias 를 해석하고(Redis 300s 캐시) `status='INACTIVE'` 로만 차단합니다. 따라서 신모델 개방은
**마이그레이션으로 alias 행을 추가**하는 일이며, Helm 의 `BEDROCK_ALLOWED_MODELS` 값은
읽는 코드가 없는 dead config 입니다(에러도 없이 무시됩니다 — chart 주석에 명시).

| 계열 | alias | 백엔드 엔트리포인트 | 등록 |
|------|-------|--------------------|------|
| Claude Fable | `claude-fable-5`, `claude-fable-5-1` | `global.anthropic.claude-fable-5{,-1}` | migration `0042` |
| Claude 5.5 | `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5` | `global.anthropic.claude-{opus,sonnet,haiku}-5-5` | migration `0041` |
| Claude 5 | `claude-opus-5`, `claude-sonnet-5` | `global.anthropic.claude-{opus,sonnet}-5` | migration `0027` |
| Claude 4.x | `claude-opus-4-*`, `claude-sonnet-4-*`, `claude-haiku-4-5` | `global.anthropic.claude-*` | baseline~`0004` |
| GPT-6 / 6.1 | `gpt-6-{astra,sol,luna}`, `gpt-6.1-sol` | `us.openai.gpt-6*` (bedrock-runtime, us-east-2) | migration `0041` |
| GPT-5.6 | `gpt-5.6-{sol,terra,luna}` | `us.openai.gpt-5.6-*` (bedrock-runtime, us-east-2) | migration `0032` |
| GPT-5.6 (codex) | `codex-gpt-5.6-{sol,terra,luna}` | `openai.gpt-5.6-*` (Mantle, us-east-2) | migration `0025` |
| GPT-5.5 (codex) | `codex-gpt` | `openai.gpt-5.5` (Mantle, us-east-2) | migration `0017` |

- codex 의 기본 모델은 `0028` 에서 `codex-gpt`(5.5) → **`codex-gpt-5.6-terra`** 로 전환됩니다.
  적용 후 `routing_profile:codex` Redis 캐시를 지우거나 TTL(300s) 을 기다려야 반영됩니다.
- **Fable 5 / 5.1 은 계정 설정이 있어야 호출됩니다.** 요청을 실행하는 계정의 요청 리전에서 Bedrock
  데이터 보존 모드를 `aws_review` 로 켜야 합니다(`PUT https://bedrock.<region>.amazonaws.com/data-retention`).
  켜지 않으면 400 입니다. 켜면 Fable 트래픽은 최대 30일 보존되고 AWS 가 검토할 수 있습니다(다른 모델은 그대로).
  cross-account 클라이언트는 그 계정도 켜야 합니다 — 자세한 내용은 migration `0042` docstring.
- bedrock-runtime 의 OpenAI 호환 엔드포인트(`gpt-5.6-*`, `gpt-6*`)는 IAM 이 `project/default` 리소스도
  허용해야 합니다. 없으면 모델 ARN 이 다 허용돼 있어도 401 입니다(`bedrock_allowed_model_arns` 주석 참고).
- GPT-6 Astra · 6.1 Sol 의 `service_tier: "ultrafast"`(Standard 의 6배)는 게이트웨이가 400 으로 거절합니다.
  단가가 Standard 만 등록돼 있어 통과시키면 청구와 예산 차감이 어긋나기 때문입니다
  (`gateway-proxy/src/app/services/service_tier_gate.py`).
- ⚠️ **마이그레이션만으로는 부족합니다.** `global.anthropic.*` inference profile 을 호출하려면 IAM 이
  **프로파일과 그 프로파일이 가리키는 foundation-model 양쪽**에 `bedrock:InvokeModel` 을 허용해야
  합니다. 프로파일 패턴은 세대에 무관하게 매칭되지만 foundation-model 패턴은 세대가 박혀 있어,
  이쪽을 같이 늘리지 않으면 **신모델이 조용히 AccessDenied** 가 됩니다. 신모델 추가 시
  `deployment/terraform/environments/llm-gateway-{dev,prod}/variables.tf` 의
  `bedrock_allowed_model_arns` 를 함께 수정하고 apply 하세요.
  (Mantle/GPT 계열은 리소스가 모델 와일드카드라 모델 추가엔 IAM 변경이 불필요하고 **리전** 추가에만 필요합니다.)

**SSE 스트리밍 타임아웃**

| 값 | 기본 | dev | prod | 의미 |
|----|------|-----|------|------|
| `STREAM_IDLE_TIMEOUT` | 240 | 240 | 540 | 청크 간 무응답 상한. 초과 시 `event: error`(timeout_error) 프레임을 보내고 정상 종료하며 **그때까지의 토큰은 usage 로 기록**됩니다. |
| `STREAM_DISCONNECT_DRAIN_TIMEOUT` | 30 | 30 | 30 | 클라이언트가 끊은 뒤에도 upstream 을 계속 소비하는 상한. 0 이면 조기 취소된 요청의 과금이 유실됩니다. |

⚠️ `STREAM_IDLE_TIMEOUT` 은 **반드시 ALB `idle_timeout` 보다 작아야** 합니다(dev 300s / prod 600s).
같거나 크면 ALB 가 먼저 끊어 클라이언트가 깔끔한 SSE 에러 프레임 대신 truncated stream 을 봅니다.
반대쪽 하한은 upstream 첫 토큰 지연입니다 — Opus extended thinking 은 60s 를 넘깁니다.
값은 `gatewayProxy.streaming.{idleTimeout,disconnectDrainTimeout}` 로 조정합니다.

---

## Demo

| 데모 | 링크 |
|------|------|
| AWSome AI Gateway — 홍보 영상 (48초) | [<img src="docs/video/awsome-ai-gateway-promo-kr.jpg" width="480" alt="홍보 영상">](https://github.com/user-attachments/assets/fe84cd38-c7bb-4987-8f79-ea6b80d4a279)<br>▶ 재생 |
| AWSome AI Gateway — 아키텍처 워크스루 (30초) | [<img src="docs/video/architecture-walkthrough-kr.jpg" width="480" alt="아키텍처 워크스루">](https://github.com/user-attachments/assets/fc237aac-adc9-4ca2-b1b1-302d82904f1e)<br>▶ 재생 |
| AWSome AI Gateway — 개요 및 데모 ① | [![Demo 1](https://img.youtube.com/vi/vp-Zsb5BocI/0.jpg)](https://youtu.be/vp-Zsb5BocI) |
| AWSome AI Gateway — 개요 및 데모 ② | [![Demo 2](https://img.youtube.com/vi/NDDsjHrkXMQ/0.jpg)](https://youtu.be/NDDsjHrkXMQ) |

- 홍보 영상: https://github.com/user-attachments/assets/fe84cd38-c7bb-4987-8f79-ea6b80d4a279
- 아키텍처 워크스루: https://github.com/user-attachments/assets/fc237aac-adc9-4ca2-b1b1-302d82904f1e
- 데모 ①: https://youtu.be/vp-Zsb5BocI
- 데모 ②: https://youtu.be/NDDsjHrkXMQ

> 홍보 영상 음악: Stomp Rap \| Adrenaline — Alex-Productions / Alex Cristoforetti, from [Pixabay](https://pixabay.com/music/introoutro-stomp-rap-adrenaline-133120/) (Pixabay Content License). 이 영상에 맞게 편집했습니다.

---

## 타 오픈소스 LLM 프록시 대비 차별점

### 보안 아키텍처: Re-origination vs Relay

일반적인 오픈소스 LLM 프록시는 클라이언트 요청을 받아 업스트림에 **그대로 전달(relay)**합니다. 헤더 조작이나 필터링을 추가하더라도 본질적으로 "통과시키고 일부를 막는" 방식이라, 설정 누락 하나로 자격증명이 새어나가는 구조적 위험이 있습니다.

AWSome AI Gateway는 **re-origination(요청 재구성 발신)** 방식입니다. 수신된 요청을 해체하고, 허용된 필드만 추출한 뒤, 게이트웨이 자체 자격증명(IRSA/SigV4/broker)으로 새 요청을 처음부터 만들어 보냅니다. 클라이언트 키(VK)는 업스트림에 절대 닿지 않고, 업스트림 헤더는 클라이언트에 절대 내려가지 않습니다. 이 경계를 약화시키는 설정 자체가 존재하지 않습니다 — 보안이 구조입니다.

### 토큰 사용량 정확도

| 관점 | 타 오픈소스 | AWSome AI Gateway |
|------|------------|-------------------|
| 기본 집계 | provider usage 필드 사용 (동일) | provider usage 필드 사용 (동일) |
| usage 필드 불완전/부재 시 | 로컬 tiktoken 근사 (Claude 모델에서 오차 발생) | **Bedrock invocationMetrics** 를 billable 기준으로 채택 + 추정 필요 시 **Bedrock CountTokens API** 사용(Bedrock 이 카운트를 지원하는 모델: Haiku 4.5, Sonnet 4.5/4.6, Opus 4.5/4.6). Opus 4.7 이후와 5 계열은 Bedrock 이 CountTokens 를 지원하지 않아 tiktoken 근사로 대신합니다 |

### 스트리밍 중단 시 비용 보존

| 관점 | 타 오픈소스 | AWSome AI Gateway |
|------|------------|-------------------|
| 비용 기록 시점 | 스트림 자연 종료 시에만 실행 (all-or-nothing) | 스트리밍 중 텍스트 누적 + 중단 감지 시 부분 비용 기록 |
| 중간 끊김 시 결과 | 이미 소비한 토큰 비용이 **0으로 기록** (계산 로직 자체를 건너뜀) | 끊긴 시점까지의 텍스트를 역산하여 **부분 비용 보존**(지원 모델은 CountTokens API, 그 외는 근사) |

→ "근사(inaccuracy)"와 "누락(loss)"은 다른 문제입니다. 타 오픈소스는 완료된 스트림은 부정확하게라도 기록하지만, 중간 끊김은 아무것도 기록하지 않습니다. 우리는 중단된 스트림도 0이 아니라 끊긴 시점까지의 사용량으로 기록합니다.

### 비용 기록 워커 장애 대응

| 관점 | 타 오픈소스 | AWSome AI Gateway |
|------|------------|-------------------|
| 아키텍처 | 리더 1명이 대표로 DB에 flush (Redis lock 기반 단일 리더) | **Redis Stream Consumer Group** — 리더 없이 여러 워커가 나눠 소비 |
| 리더 장애 시 | 락 TTL만큼 비용 기록 정체 (단일 장애점) | 한 pod가 죽어도 나머지 pod가 즉시 소비 계속 (단일 장애점 없음) |
| 데드락 방지 | Redis lock으로 동시 쓰기 차단 | Redis가 메시지를 겹치지 않게 자동 분배 — 락 불필요 |

### Cascade 다운 방지

| 관점 | 타 오픈소스 | AWSome AI Gateway |
|------|------------|-------------------|
| 프로세스 구조 | 요청 처리·비용·로깅·스케줄러가 monolithic event loop | 비용 기록(cost-recorder-worker), 알림(notification-worker), 스케줄러를 **별도 프로세스로 분리** |
| 장애 전파 | 비용 flush 지연이 요청 처리 지연으로 직결 | 워커 장애가 gateway 본체에 영향 없음 |

---

## 주요 기능

- **게이트웨이 코어** — OIDC→Virtual Key 자동 발급, 3-client(claude-code/codex/cowork) × 2-API 규격(Anthropic Messages / OpenAI Responses) 라우팅, 클라이언트별 백엔드 분기(Bedrock native / Mantle). 팀/사용자/앱(client)별 예산(HARD_BLOCK/SOFT_WARNING/THROTTLE), Rate Limit(USER/TEAM/GLOBAL 3-scope), 팀별 모델 접근 제어(allowed_models), 자동 다운그레이드(TEAM scope), 사용량/ROI 집계(`reasoning_tokens`·`web_search_count` 서브메트릭 포함).
- **멀티앱 거버넌스 (Phase 2)** — 사용자별 모델 allow-list(팀 정책 override, migration 0014, admin-api `GET/PUT/DELETE /admin/users/{id}/allowed-models`), 사용자별 클라이언트 ACL(allowed-clients — 특정 사용자에게 claude-code/codex/cowork 중 일부만 허용), 앱(client)별 예산·Rate Limit 분리. 3-client가 각기 다른 계정·백엔드로 라우팅되는 데이터드리븐 프로파일(`routing_profiles`)이 이 거버넌스의 기반입니다.
- **모델별 AWS 계정** — 모델(alias)마다 호출·청구할 AWS 계정을 고릅니다(migration `0043`~`0045`, 관리 콘솔 모델 화면의 AWS 계정 패널). 쿼터·과금·모델 액세스가 그 계정 기준이 되고, 요청별 서빙 계정이 사용량 기록에 남습니다. 상세 [`docs/guides/multi-account-bedrock-setup.md`](docs/guides/multi-account-bedrock-setup.md).
- **Bedrock 모델 호출 로그 감사(선택)** — Terraform 모듈 `bedrock-invocation-logging`(기본 off)을 켜면 Bedrock 이 프롬프트·응답 본문을 CloudWatch Logs 에, CloudWatch 에 담기 너무 큰 본문은 S3 에 씁니다(S3 전량 배달은 의도적으로 끔). admin-api `GET /admin/audit/invocation-log/{config,reconcile,{bedrock_request_id}}` 가 Logs Insights 로 게이트웨이 사용량 기록과 대조합니다.
- **service-token** — 외부 시스템(비 OIDC)용 장수명 bearer 토큰 발급/회전. admin-api `POST/GET/DELETE /admin/service-tokens` + `/rotate`. 목록은 prefix만 노출하고 원문 토큰은 발급/회전 시 1회만 반환(migration 0015).
- **Resilience** — readiness 게이트 `/health/ready`(열화/DB 풀 고갈 시 503, `/health`는 관대), 무효 VK 즉시 차단(무효키 폭주가 DB 커넥션 풀을 고갈시키지 못하도록 DB 세션을 안 엶), DB 풀 튜닝(`pool_timeout` 기본 10s fast-fail·`pool_recycle` 3600s·`pre_ping`), Redis 소켓 타임아웃/재시도 + rate-limit 회로 차단기, Redis 다운 시 in-memory rate-limit 근사 폴백, 응답 헤더 유출 방어(state에 값이 있을 때만 `X-*` 헤더 주입), 보안 이벤트 detector의 OrderedDict LRU(스푸핑된 IP churn OOM 방어), 비용 스트림 스풀링(Redis blip 시 XADD 실패 재발행).
- **서버사이드 웹서치 (아키텍처 C)** — 게이트웨이가 `web_search` 툴을 주입하고 모델의 tool_use를 가로채 AgentCore Gateway 관리형 WebSearch(MCP over httpx, SigV4/IRSA)로 검색·재투입하는 서버사이드 방식. **클라이언트(Claude Code/Codex/Cowork) 무설정** — 그냥 질문하면 검색된 답이 옵니다. anthropic/responses 두 API 규격 지원, AgentCore 관리형 커넥터는 us-east-1 전용, 글로벌 kill-switch(`web_search_enabled`) 기본 off. 검색 횟수·토큰·비용을 per-client 추적. 검색 횟수는 admin-ui 대시보드의 client 점유율 도넛(툴팁), 토큰·비용은 `usage.usage_logs`(BI 어시스턴트 `/chat`)에서 per-client 로 확인한다.
- **Claude Code Auto mode 서버 판정** — Claude Code 의 `anthropic-beta` 중 Bedrock 이 받는 것(`dangerous-tool-use`+`safeguards` 등)만 본문 `anthropic_beta` 로 넘겨 Auto mode 안전 판정을 Bedrock 이 하게 함(PC 쪽 분류기 요청·과금 안내 제거). 웹서치 응답에도 판정 유지, Anthropic 전용 도구(advisor) 제거. 목록 `BEDROCK_FORWARD_BETAS`(빈 값 = 끔) · 시험 기록과 점검 [`docs/beta-headers/`](docs/beta-headers/README.md) · 확인 `deployment/scripts/check-safeguards-passthrough.py`
- **Admin UI (Next.js 14)** — 대시보드(KPI·비용 추이·모델 점유율 도넛·client 점유율 도넛·client 필터·팀/사용자 랭킹), 사용자/팀, 모델, 예산, Rate Limit, API Key, 실시간 모니터링, `/chat` BI 어시스턴트. 라이트/다크 Glass 디자인 + 기간 선택기. 대시보드 차트는 Chart.js, BI 차트는 recharts.
- **AI BI 어시스턴트 (`/chat`)** — 자연어 질문 → 검증된 SQL 자동 생성(text2SQL) → Aurora 조회 → 마크다운 표 + recharts 차트로 답변. agents-as-tools 오케스트레이터(Orchestrator + SQL/Code/Validator/Viz/Report Specialist + L3 self-consistency)를 AWS Strands + Bedrock AgentCore Runtime으로 호스팅. deep 모드 및 L4 cross-family critic(옵션)도 존재. 실시간 토큰 스트리밍 + heartbeat.

---

## 부하 / 스케일링

고동시성 SSE 스트리밍에서의 병목과 완화책을 근거와 함께 정리합니다. 과장 없이, 미검증 항목은 미검증으로 표기합니다.

- **병목(claude-code, Bedrock native 한정)** — claude-code 경로는 boto3 동기 스트림을 async 이벤트루프에서 소비하려고 매 청크마다 `run_in_executor`로 스레드풀에 offload합니다. 청크 수신이 blocking이라 활성 SSE 하나가 스트림 수명 내내 스레드 슬롯 하나를 점유합니다. 대략적 동시성 산수(HPA 최대 30 pod × uvicorn `--workers 4` = 120 프로세스, 프로세스당 기본 스레드풀 ~6 → ~720 slot)로는 수천 동시 SSE에서 슬롯이 부족해질 수 있습니다. 스레드가 네트워크 대기 중이라 CPU가 한가해 CPU 기준 HPA(targetCPU 65%)가 스케일아웃하지 않는 사각지대가 있습니다.
- **codex/cowork(Mantle)은 이 병목에서 자유** — Mantle 경로는 `httpx.AsyncClient` + `aiter_lines()`로 이미 완전 async라 스레드풀을 쓰지 않고 이벤트루프만으로 다수 스트림을 처리합니다.
- **완화책(효과 큰 순)** — (1) 스트리밍 전용 ThreadPoolExecutor: `BEDROCK_STREAM_EXECUTOR_WORKERS` env가 `>0`이면 전용 executor, `0`/미설정이면 기본 공유 executor(무회귀·안전 롤백). **PoC로 코드에는 shipped됐으나 현재 어떤 chart values에도 배선돼 있지 않아 배포상 기본 비활성입니다.** (2) async httpx + 자체 SigV4로의 전환(정석) — 로컬 실측은 있으나 루프백·파싱0·소켓무제한 환경이라 실환경 미검증이며 착수 전 승인 게이트(골든 바이트캡처 테스트 + 실 Bedrock A/B 카나리) 통과가 조건. (3) uvicorn `--limit-concurrency` 백프레셔. (4) 커스텀 메트릭(활성 SSE/동시성 기준) HPA.
- **관련 튜닝** — boto3 Bedrock 클라이언트 소켓 풀 하드캡 `max_pool_connections=50`(in-account/cross-account 동일, 대규모에는 상향 검토 대상), `bedrock_max_attempts=1`을 BotoConfig `retries`에 실제 배선(fallback 루프와의 재시도 폭풍 억제), uvicorn `--workers ${WORKERS:-4}`는 shell-form CMD로 env override 가능(미설정 시 기본 4). Fargate 0.5 vCPU 환경에선 `WORKERS=2` 권장.

> EKS Fargate에서 CPU 기반 HPA가 동작하려면 prometheus-adapter가 `metrics.k8s.io`를 서빙해야 합니다(표준 metrics-server는 kubelet authz 제약으로 미동작). prometheus-adapter 설치는 [`guides/deployer-guide.md`](guides/deployer-guide.md) 의 모니터링 절을 따른다.

---

## 가이드

| 대상 | 문서 | 설명 |
|------|------|------|
| 배포자 (인프라 엔지니어) | [`guides/deployer-guide.md`](guides/deployer-guide.md) | EKS Fargate 배포, Terraform, Helm, 시크릿, 모니터링 |
| 어드민 (운영자) | [`guides/admin-guide.md`](guides/admin-guide.md) | 관리 콘솔 로그인(dev·prod), 사용자/팀 관리, 예산, Rate Limit, 모델, 모니터링, 사고 대응 |
| 실사용자 (개발자) | [`guides/user-guide.md`](guides/user-guide.md) | CLI 설치·로그인·Claude Code 연동·트러블슈팅 (Claude Code 중심) |
| 3-client 온보딩 (전 OS) | [`guides/QUICKSTART.md`](guides/QUICKSTART.md) | Claude Code / Codex / Cowork × macOS·Linux·Windows 붙이기 (단일 소스) |
| 배포자 / 어드민 | [`docs/guides/multi-account-bedrock-setup.md`](docs/guides/multi-account-bedrock-setup.md) | 모델별 대상 AWS 계정 설정(역할·IAM·마이그레이션·콘솔·롤백) |

배포 단계별 상세 절차: [`deployment/docs/eks-fargate/`](deployment/docs/eks-fargate/) — 01 사전조건 ~ 07 Cognito 온보딩 + `troubleshooting.md`. 시크릿 계약: [`deployment/docs/secrets-contract.md`](deployment/docs/secrets-contract.md).

> ⚠️ **기존 설치 업그레이드**: 이전 버전(EKS 1.31 · LBC chart 1.8.2 · ESO chart 0.10.4 등)으로 설치한 환경은 새 main 을 apply 하기 전에 `terraform.tfvars` 에 `eks_cluster_version` · `eks_addon_versions` · `alb_controller_chart_version` · `external_secrets_chart_version`(· `external_secrets_serve_v1beta1`)을 **라이브 값으로 고정**한 뒤 [`09-upgrade-131-to-136.md`](deployment/docs/eks-fargate/09-upgrade-131-to-136.md) 를 따르세요. EKS 1.31 extended support 는 2026-11-26 에 끝납니다.

> **다른 계정에 적용 시**: `terraform.tfvars` (gitignored), `backend.tf` 의
> `-backend-config`, `values-eks-fargate-{dev,prod}.yaml` 안의 `# CHANGE_ME`
> 마커 값(dev 8개 / prod 10개)을 본인 계정 값으로 교체. 자세한 절차는
> deployer-guide §E.4 + §F (자사 계정 부트스트랩 체크리스트) 참조.

---

## 서비스 구성

Helm이 배포하는 워크로드는 6 Deployment + 1 Job이고, admin-chat-agent는 별도 AgentCore Runtime으로 호스팅됩니다.

| 서비스 | 역할 |
|--------|------|
| **gateway-proxy** | 사용자 API 진입점. VK 인증, client 식별, 백엔드 라우팅, Rate Limit, Bedrock/Mantle 호출 (Deployment) |
| **admin-api** | 관리 REST API. OIDC→VK 발급, 예산/Rate Limit/모델 CRUD, `/chat` AgentCore 프록시 (Deployment) |
| **admin-ui** | Next.js 14 관리 대시보드 (Deployment) |
| **scheduler** | ROI 집계(aggregate_usage) + VK 만료 정리(expire_virtual_keys). **admin-api 이미지 재사용**(command=`python -m app.scheduler.main`), `replicaCount:1` 고정 singleton (Deployment) |
| **notification-worker** | 예산 임계값 알림 발송 (기본 배포는 provider=mock, 미발송) (Deployment) |
| **cost-recorder-worker** | Redis Stream → Aurora 비용 기록 + 일일 집계 (Deployment) |
| **migration** | Alembic DB 마이그레이션. helm pre-install/pre-upgrade **Job**(head=`0045`) |
| **admin-chat-agent** | BI 어시스턴트. **EKS 미배포** — Bedrock AgentCore Runtime(arm64 microVM)에 호스팅되고, admin-api가 SigV4로 InvokeAgentRuntime 호출. 차트에는 `AGENTCORE_RUNTIME_ARN` env로만 연결 |

---

## 프로젝트 구조

| 경로 | 설명 |
|------|------|
| `gateway-proxy/` | 데이터 플레인 (FastAPI, VK 인증 + client 식별 + Bedrock/Mantle 프록시) |
| `admin-api/` | 컨트롤 플레인 (모델/팀/예산/VK 발급 REST API + scheduler entrypoint) |
| `admin-ui/` | Next.js 14 관리 UI (대시보드/모니터링 + `/chat` BI 어시스턴트 + client 도넛/필터) |
| `admin-chat-agent/` | BI 어시스턴트 — Strands agents-as-tools + AgentCore Runtime, `lambdas/`(query_db/get_schema), `config/`(schema_whitelist, golden_examples), `tests/`(골든 테스트) |
| `cost-recorder-worker/` | Redis Stream → Aurora 비용 기록 워커 |
| `notification-worker/` | 예산 임계값 알림 워커 |
| `db/` | Alembic 마이그레이션 소스 (`alembic.ini`·`env.py`·`versions/`·`init/`; head=`0045`) |
| `gateway-cli/` | 사용자 CLI (`gateway-cli`, `api-key-helper`, `statusline` 콘솔 스크립트) |
| `gateway-clients/` | claude-code/codex 격리 컨테이너 유틸(`claude-box`/`codex-box` + `gw.sh`). Cowork(GUI)은 제외 |
| `scripts/` | 온보딩 스크립트(`onboard-macos-linux.sh`, `onboard-windows.ps1`) + IAM 스크립트 |
| `deployment/charts/llm-gateway/` | Helm chart (active). values: `values.yaml`(base) + eks-fargate `{dev,prod,prod-loadtest}` (총 4개). EKS 전용 |
| `deployment/terraform/environments/llm-gateway-{dev,prod}/` | Terraform workspace (active) |
| `deployment/terraform/modules/` | VPC, EKS Fargate, Aurora, ElastiCache, Cognito, IRSA, ALB, ESO, Bedrock 호출 로그(`bedrock-invocation-logging`) 모듈 |
| `deployment/docs/` | 단계별 배포 절차(`eks-fargate/`) + 시크릿 계약(`secrets-contract.md`) |
| `docs/` | 스펙(`admin-chat-agent-spec.md`)·아키텍처 drawio·클라이언트 연동 가이드(`guides/connect.md`, `guides/COWORK-GATEWAY-SETUP.md`) |
| `guides/` | 최종 가이드 (배포자/어드민/사용자/QUICKSTART) — 부록에 현재 운영 환경 값 |

---

## 빠른 시작 (사용자)

세 클라이언트 공통 1단계(OIDC 로그인)를 온보딩 스크립트로 자동화합니다.

```bash
# 0. 환경변수 (운영자 안내값) — 온보딩 스크립트가 요구하는 4개
export OIDC_ISSUER_URL="..."
export OIDC_CLIENT_ID="..."
export ADMIN_API_URL="..."
export ANTHROPIC_BASE_URL="..."

# 1. macOS / Linux — OIDC 로그인 (uv + ./gateway-cli 있으면 CLI 자동 설치 시도)
bash scripts/onboard-macos-linux.sh
#    Claude Code managed-settings 까지 자동 구성하려면:
bash scripts/onboard-macos-linux.sh --setup-claude-code

# 1'. Windows (PowerShell) — CLI 사전 설치 가정
./scripts/onboard-windows.ps1
./scripts/onboard-windows.ps1 -SetupClaudeCode
```

수동/직접 CLI 사용:

```bash
gateway-cli login                                                    # 브라우저 PKCE(S256) OIDC 로그인
gateway-cli setup --gateway-url $ANTHROPIC_BASE_URL --admin-api-url $ADMIN_API_URL
claude                                                               # 사용 시작
```

- `gateway-cli` 서브커맨드: `version`, `setup`, `disable`, `status`, `login`, `logout`. 전역 플래그는 `--verbose/-v`, `--lang(en|ko)`.
- 클라이언트별 붙임 방식은 서로 다릅니다: **Claude Code**=`gateway-cli setup`(managed settings 파일 `50-gateway.json`), **Codex**=`~/.codex/config.toml`(`model_provider=gateway`, `wire_api=responses`, `base_url=<BASE>/v1`), **Cowork**=앱 config JSON 5키(`inferenceProvider`/`inferenceGatewayBaseUrl`/`inferenceGatewayApiKey`/`inferenceGatewayAuthScheme`/`inferenceCredentialKind:"static"`). Cowork은 `inferenceCredentialKind`가 빠지면 "provider setup needs a fix"로 degraded되고 HTTP origin을 거부(`originPinned`)하므로 HTTPS BASE URL이 필요합니다 — 상세 [`docs/guides/connect.md`](docs/guides/connect.md).
- OIDC 로그인은 `~/.gateway-cli/oidc-tokens.json`(mode 0600)에 토큰을 저장하고, `api-key-helper`가 `id_token`으로 admin-api `POST /v1/auth/exchange`를 호출해 VK를 발급·캐시합니다.

> 상세: Claude Code 중심은 [`guides/user-guide.md`](guides/user-guide.md), **3-client(Claude Code/Codex/Cowork) × OS별 온보딩의 단일 소스**는 [`guides/QUICKSTART.md`](guides/QUICKSTART.md). 컨테이너 격리 실행은 [`gateway-clients/README.md`](gateway-clients/README.md).

---

## 빠른 시작 (운영자 — BI 어시스턴트)

Admin UI 로그인 후 좌측 메뉴 **Chat** (또는 우하단 BI Chat 버튼)에서 자연어로 운영 데이터를 질의합니다. (ADMIN / TEAM_LEADER 권한)

```
예) "이번 달 사용자별 총 비용을 표와 차트로 보여줘"
    "최근 30일 모델별 호출량 추세"
    "예산 80% 도달한 팀"
    "지난 24h 429 가장 많이 받은 사용자"
```

동작: 자연어 → SQL Specialist 가 **검증된 SQL 자동 작성**(sqlglot AST + read-only role + LIMIT/timeout) → Aurora 조회 → 마크다운 표 + 막대/도넛 차트로 답변. 응답은 **실시간 스트리밍**되며, 긴 분석 중에도 heartbeat 로 연결이 유지됩니다.

> 배포/운영 (AgentCore Runtime, Lambda BI 도구, `gateway_chat_reader` 역할) 절차는 [`admin-chat-agent/README.md`](admin-chat-agent/README.md) 와 [`docs/admin-chat-agent-spec.md`](docs/admin-chat-agent-spec.md) 참조.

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
