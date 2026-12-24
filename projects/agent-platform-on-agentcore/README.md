# Agentic AI Platform on Amazon Bedrock AgentCore

**Amazon Bedrock AgentCore** 위에 조직용 에이전트 플랫폼을 올리는 레퍼런스 구현입니다.
에이전트를 코드로 배포하는 경로(**AgentCore Runtime**)와 코드 없이 조합하는 경로
(**AgentCore Harness**)를 한 채팅 화면에서 함께 쓰고, 에이전트·MCP 서버·스킬은
**AgentCore Registry**를 카탈로그로 삼아 찾고 승인합니다. 툴은 **AgentCore Gateway**
한 곳으로 모으고 팀별 사용 권한은 **AgentCore Policy**(Cedar)로 강제하며, 안전성은
**Amazon Bedrock Guardrails**, 품질은 **AgentCore Evaluations**, 사용량과 비용은
**Amazon CloudWatch**와 **AWS Cost Explorer**로 팀 단위까지 측정합니다. 전체 인프라는
Terraform으로 코드화되어 있고 인스톨러 TUI로 한 번에 배포합니다.

<p align="center">
  <a href="https://youtu.be/yte8TJr7obo">
    <img src="docs/images/demo-video-thumbnail.png" alt="전체 데모 영상 보기 (YouTube) — Harness 에이전트가 AgentCore Code Interpreter 로 만든 PPTX 를 채팅 옆 artifact 패널에 띄운 화면" width="900">
  </a><br>
  <sub>▶ <a href="https://youtu.be/yte8TJr7obo">전체 데모 영상 보기 (YouTube)</a> · Harness 에이전트가 AgentCore Code Interpreter 로 만든 PPTX 를 채팅 옆 artifact 패널에 띄운 화면</sub>
</p>

## 목차

- [이 샘플이 다루는 것](#이-샘플이-다루는-것)
- [아키텍처](#아키텍처)
- [사용한 AWS 서비스](#사용한-aws-서비스)
- [기능](#기능)
- [채팅 한 턴의 흐름](#채팅-한-턴의-흐름)
- [보안 설계](#보안-설계)
- [저장소 구조](#저장소-구조)
- [배포](#배포)
- [로컬 개발](#로컬-개발)
- [정리](#정리)
- [문서](#문서)

## 이 샘플이 다루는 것

에이전트를 한두 개 만드는 것과 조직 안에서 여러 팀이 에이전트를 만들고 나눠 쓰는 것은
다른 문제입니다. 이 샘플은 후자에서 반복되는 질문에 AgentCore 서비스로 답합니다.

| 질문 | 이 샘플의 답 |
| --- | --- |
| 에이전트를 어디서 실행하나 | 코드형은 AgentCore Runtime, 구성형은 AgentCore Harness. 서버가 두 경로를 하나의 스트림으로 정규화 |
| 어떤 에이전트·툴·스킬이 있는지 어떻게 아나 | AgentCore Registry 를 카탈로그로 쓰고 하이브리드 검색과 승인 상태로 관리 |
| 툴을 에이전트마다 붙여야 하나 | AgentCore Gateway 하나에 Lambda 툴·내장 툴·Knowledge Base 를 MCP 로 노출하고 IAM(SigV4)으로 호출 |
| 사내 문서는 어떻게 붙이나 | 사용자가 만든 Amazon Bedrock Knowledge Base 를 게이트웨이 툴로 감싸 Harness 에 부착 |
| 개발자가 아닌 구성원은 업무용 앱을 어떻게 만드나 | 앱 빌더(AgentCore Harness)에게 말로 설명하면 만들고, 채팅 옆에서 미리 보고 고쳐 호스팅에 게시 (선택 기능, [docs/app-builder.md](docs/app-builder.md)) |
| 밖에서 만든 웹 앱은 어디에 올리나 | 정적 번들을 올리면 앱별 주소(CloudFront + S3)로 띄우고, 플랫폼 로그인과 공개 범위(본인·팀·전사 승인)로 여는 사람을 통제 (선택 기능, [docs/app-hosting.md](docs/app-hosting.md)) |
| 안전한가, 잘 동작하나, 얼마 드나 | Guardrails 개입 집계, AgentCore Evaluations 점수·실패 분석, 턴 단위 사용량 원장과 AgentCore 기능별 청구 비용 |
| 누가 무엇을 할 수 있나 | Amazon Cognito 또는 Microsoft Entra ID 로 로그인, 서버에서 역할(admin/user)과 리소스 소유권 강제 |
| 팀 단위로 어떻게 통제하나 | 조직 관리 화면에서 팀을 만들면 Cognito 그룹·팀 실행 역할·AgentCore Policy(Cedar)가 함께 생기고, 팀별 허용 모델·툴·일일 비용 경고를 에이전트 현황에서 보고, 사용자·팀 일일 비용 한도를 넘으면 그날 새 턴을 막는다 |

## 아키텍처

<p align="center">
  <img src="docs/images/architecture.png" alt="전체 구성 — ALB 뒤의 web·server(ECS Fargate)가 AgentCore Runtime·Harness 를 호출하고, 둘 다 같은 Gateway 로 툴을 씁니다" width="900"><br>
  <sub>전체 구성 — ALB 뒤의 web·server(ECS Fargate)가 AgentCore Runtime·Harness 를 호출하고, 둘 다 같은 Gateway 로 툴을 씁니다</sub>
</p>

플랫폼은 여섯 개 계층으로 나뉩니다.

- **엣지** — Application Load Balancer 가 `web` 하나만 외부에 노출합니다. 두 번째
  리스너는 MCP Apps 의 HTML 을 다른 출처(origin)의 iframe 에 띄우기 위한 샌드박스
  출처입니다. ACM 인증서를 주면 HTTPS 리스너가 생기고 HTTP 는 301 로 리다이렉트됩니다.
- **애플리케이션** — Next.js(`web`)와 FastAPI(`server`)가 프라이빗 서브넷의 Fargate
  태스크로 돕니다. `web` 은 `/api/*`·`/threads/*` 를 내부 DNS 로 `server` 에 프록시하고,
  `server` 가 인증·권한·스트리밍 정규화·저장을 맡습니다. 브라우저는 AWS 자격 증명을
  갖지 않습니다.
- **에이전트 실행** — 모든 추론은 AgentCore 에서 일어납니다. `server` 는 스레드에 고정된
  Registry 레코드를 보고 Runtime 또는 Harness 를 호출하고, 결과 이벤트를 하나의 SSE
  형식으로 바꿔 내보냅니다.
- **툴** — Runtime 과 Harness 는 같은 AgentCore Gateway 를 각자의 실행 역할로 SigV4
  서명해 호출합니다. 툴 구현(Lambda, 내장 툴, Knowledge Base)은 게이트웨이 뒤에 숨고,
  어느 실행 역할이 어느 툴을 부를 수 있는지는 게이트웨이에 붙인 AgentCore Policy 가
  호출마다 판정합니다.
- **모델** — Amazon Bedrock 의 Anthropic Claude 모델을 global 교차 리전 추론
  프로파일로 호출하고, 런타임의 모든 모델 호출에 Bedrock Guardrail 을 붙입니다.
- **데이터·운영** — 대화·artifact 메타데이터·사용량 원장은 DynamoDB, 파일 바이트는
  S3 에 둡니다. 사용량·비용·품질 지표는 CloudWatch, Cost Explorer, AgentCore Evaluations
  에서 읽어 에이전트 현황 화면에 모읍니다.

백엔드 내부 구조(routes → services → repositories + agents)는
[`server/ARCHITECTURE.md`](server/ARCHITECTURE.md)에 있습니다.

## 사용한 AWS 서비스

| 영역 | 서비스 | 이 샘플에서의 역할 |
| --- | --- | --- |
| 에이전트 | **Amazon Bedrock AgentCore Runtime** | Strands Agents SDK 로 만든 에이전트(`bap_default`)를 컨테이너로 호스팅. 세션 단위 격리 |
| | **Amazon Bedrock AgentCore Harness** | 시스템 프롬프트·모델·툴·스킬만으로 에이전트를 생성·수정(`CreateHarness`/`UpdateHarness`) |
| | **Amazon Bedrock AgentCore Registry** | A2A 에이전트·MCP 서버·Agent Skills 레코드의 카탈로그, 하이브리드 검색, 승인 워크플로 |
| | **Amazon Bedrock AgentCore Gateway** | Lambda·내장 툴·Knowledge Base 를 MCP 엔드포인트로 노출, `AWS_IAM` 인증, REQUEST 인터셉터 |
| | **Amazon Bedrock AgentCore Policy** | 게이트웨이 툴 호출을 호출자 IAM 역할 기준 Cedar 정책으로 허용·거부(LOG_ONLY / ENFORCE). 팀마다 정책을 서버가 생성 |
| | **Amazon Bedrock AgentCore Memory** | Runtime 에이전트의 단기 대화 이벤트와 세션 요약(SUMMARIZATION 전략) |
| | **Amazon Bedrock AgentCore Code Interpreter / Browser** | 대화별 샌드박스에서 코드 실행·파일 생성, 헤드리스 브라우징과 스크린샷 |
| | **Amazon Bedrock AgentCore Evaluations** | 레코드 단위 Batch Evaluation(내장 평가자)과 실패 원인 분석(Insights, preview) |
| | **Amazon Bedrock AgentCore Identity** | harness 가 쓰는 LLM 엔드포인트(LiteLLM·OpenAI 호환)의 API 키를 API key credential provider 로 보관 |
| | **Amazon Bedrock AgentCore Observability** | 런타임 span·vended `USAGE_LOGS` 를 CloudWatch Logs 로 전달 |
| 모델 | **Amazon Bedrock** | Anthropic Claude Sonnet 5.5 / Opus 5.5(global 추론 프로파일), 프롬프트 캐싱, 리즈닝 |
| | **Amazon Bedrock Guardrails** | 콘텐츠 필터(HATE·INSULTS·SEXUAL·VIOLENCE·MISCONDUCT)와 프롬프트 공격 차단. 민감 정보 차단·마스킹과 금지 주제는 변수로 켬 |
| | **Amazon Bedrock Knowledge Bases** | 사용자별 관리형(MANAGED) 지식 베이스, S3 데이터 소스 인덱싱 |
| 컴퓨팅·네트워크 | **Amazon ECS on AWS Fargate**, **Amazon ECR** | `web`·`server` 컨테이너 실행과 이미지 저장 |
| | **Elastic Load Balancing (ALB)**, **Amazon VPC** | 공개 진입점, 프라이빗 서브넷 + NAT 게이트웨이 |
| | **Amazon CloudFront** (선택) | 앱 호스팅: 앱별 주소, 서명 쿠키, KeyValueStore 로 버전 전환 |
| | **AWS Lambda** | 게이트웨이 툴, 내장 툴 브리지, 호출자 식별 인터셉터, 사용자 확인(검문) 인터셉터, harness 툴 실행 전 확인 훅 |
| 인증 | **Amazon Cognito** | User Pool 로그인, `admin` 그룹 기반 역할, `team:<이름>` 그룹이 팀 소속. 조직 관리 화면이 사용자·그룹을 직접 씀 |
| 데이터 | **Amazon DynamoDB** | 스레드·메시지, artifact 메타데이터, Knowledge Base 상태, 사용량 원장, 팀·감사 로그, 사용자 설정 (PITR·삭제 보호), 툴 실행 전 확인의 질문·답 (TTL) |
| | **Amazon S3** | artifact·첨부 파일·지식 문서·스킬 번들 원본, 호스팅하는 앱의 버전별 파일과 썸네일 |
| 운영·비용 | **Amazon CloudWatch** | 지표·Logs Insights 드릴다운, ALB 5xx·헬스·DynamoDB 스로틀 알람 |
| | **Amazon SNS** | 알람 알림 |
| | **AWS Cost Explorer**, **AWS Price List API** | AgentCore 기능별 실제 청구 비용과 모델 토큰 가격 학습, `Platform` 비용 할당 태그로 스택 단위 스코핑 |
| | **AWS IAM** | 런타임·Harness·게이트웨이·Knowledge Base·ECS 태스크별 최소 권한 역할. 팀 실행 역할은 서버가 permissions boundary 아래에서만 생성 |

외부 서비스로는 Microsoft Entra ID(OIDC 로그인, 선택)를 쓸 수 있습니다. 웹 검색은 외부 API
키 없이 AgentCore Web Search 로 합니다.

## 기능

### 1. 두 가지 실행 경로 — AgentCore Runtime 과 Harness

<p align="center">
  <img src="docs/images/execution-paths.png" alt="두 실행 경로 — Runtime(코드 배포)과 Harness(코드 없는 조합)의 이벤트를 server가 하나의 SSE 스트림으로 정규화합니다" width="900"><br>
  <sub>두 실행 경로 — Runtime(코드 배포)과 Harness(코드 없는 조합)의 이벤트를 server가 하나의 SSE 스트림으로 정규화합니다</sub>
</p>

- **AgentCore Runtime** — `agent-runtime/` 의 Strands 에이전트를 컨테이너로 배포합니다.
  `scripts/deploy.sh` 한 번이 configure → launch → READY 대기 → Registry 등록까지 합니다.

  기본 에이전트 `bap_default` 는 Gateway 툴(AgentCore Web Search, `fetch_url` 등)과 artifact
  툴을 쓰는 단일 Strands 에이전트입니다. `agents/` 에 모듈을 추가하면 같은 스크립트로
  별도 Runtime 에 배포됩니다.

  런타임은 AgentCore Memory 에서 최근 대화와 세션 요약을 복원하고, 사용자(`actor_id`)마다
  메모리를 분리합니다. 호출 페이로드로 턴 단위 모델·시스템 프롬프트를 받으므로, 채팅의
  **스레드 오버라이드**로 런타임 에이전트도 harness 처럼 이 대화만 다른 모델로 돌릴 수
  있습니다(운영자 허용 목록 `allowed_models` 안에서). 기본 런타임을 가리키는 레코드가
  **기본 에이전트**로 선택기 맨 위에 고정되고, 아무것도 고르지 않은 새 채팅은 그
  에이전트로 시작합니다.
- **AgentCore Harness** — 코드 없이 시스템 프롬프트·모델·툴·스킬·반복 횟수로 정의하는
  관리형 에이전트입니다. 메모리와 실행 루프를 AgentCore 가 소유합니다. `InvokeHarness`
  의 요청별 `model`/`systemPrompt` 오버라이드를 써서, harness 정의는 그대로 둔 채 한
  스레드에서만 모델이나 지시를 바꿔 볼 수 있습니다. 오버라이드 팝오버는 배포된 정의에서
  읽은 에이전트의 기본 모델과 시스템 프롬프트를 보여 주고, 기본값과 같은 값은 저장하지
  않습니다. 모델 선택은 운영자 전역 허용 목록과 사용자 팀의 허용 모델 안에서만 됩니다.
- 두 경로의 이벤트(텍스트, 리즈닝, 툴 호출·결과, 가드레일 개입, 파일)는 서버가 Strands
  이벤트 형식으로 정규화해 `POST /threads/{id}/runs/stream` 하나로 내보냅니다. 프론트는
  새 채팅의 첫 첨부 또는 첫 턴 전에 `POST /threads`를 호출하고, 응답의 `thread_id`를 사용합니다.
- 런은 응답 연결이 아니라 서버의 백그라운드 태스크가 끝까지 소비합니다(`RunBroker`).
  탭을 닫거나 다른 스레드로 가도 에이전트는 계속 돌고 턴은 DynamoDB 에 저장됩니다.
  `busy` 인 스레드를 다시 열면 `GET /threads/{id}/runs/stream` 이 지금까지의 이벤트를
  재생한 뒤 라이브로 이어 주고, Stop 은 `POST /threads/{id}/runs/cancel` 로 런을 실제로
  중단합니다(`interrupted`). 실행 중인 턴은 15초마다 저장하므로 서버 태스크가 강제로
  종료돼도 그때까지의 답변이 남습니다.
- 응답 중에도 다음 요청을 5개까지 예약할 수 있습니다(`POST /threads/{id}/queued-turns`).
  서버가 순서대로 실행하므로 창을 닫아도 됩니다. 앞선 턴이 중지되거나 실패하면 실행하지
  않고 보류합니다.

<table>
  <tr>
    <td width="50%"><img src="docs/images/chat-runtime-tools.png" alt="Runtime 에이전트의 툴 호출 박스(웹 검색·create_artifact)와 artifact 카드"></td>
    <td width="50%"><img src="docs/images/chat-guardrail-blocked.png" alt="Bedrock Guardrail이 프롬프트 공격을 차단한 턴"></td>
  </tr>
  <tr>
    <td align="center"><sub>Runtime 에이전트의 툴 호출 박스(웹 검색·create_artifact)와 artifact 카드</sub></td>
    <td align="center"><sub>Bedrock Guardrail 이 프롬프트 공격을 차단한 턴</sub></td>
  </tr>
</table>

<p align="center">
  <img src="docs/images/chat-thread-overrides.png" alt="이 대화만 덮어쓰기 — harness 의 기본 모델(Claude Haiku 5.5)과 시스템 프롬프트를 보여 주고 이 스레드에서만 바꿉니다" width="900"><br>
  <sub>이 대화만 덮어쓰기 — harness 의 기본 모델과 시스템 프롬프트를 보여 주고 이 스레드에서만 바꿉니다</sub>
</p>

### 2. 에이전트 카탈로그 — AgentCore Registry

- A2A 에이전트, MCP 서버, Agent Skills 세 가지 레코드를 하이브리드 검색(semantic +
  keyword)으로 찾습니다. 레코드 설명이 검색 관련도를 결정합니다.
- 레코드는 DRAFT → 제출 → 승인/반려 → 폐기의 상태를 가지며, 상태 변경은 admin 만
  합니다. 채팅에서 고를 수 있는 에이전트는 Registry 레코드입니다.
- 승인은 등록하거나 수정한 사람이 아닌 다른 admin 이 하고, 승인할 때 **출처·권한 범위·
  네트워크 접근** 세 항목을 확인해야 합니다. 빠진 승인은 서버가 거절하고, 확인한 항목은
  감사 원장에 남습니다. 플랫폼이 대신 검사하는 것이 아니라 승인자가 확인했다는 기록입니다.
- Registry 에는 배포 이벤트 훅이 없으므로 등록 경로를 플랫폼이 붙입니다: Harness 생성 시
  자동 등록, Runtime 배포 스크립트의 sync, 화면의 **Sync deployed**.
- Agent Skills 는 마크다운 또는 zip 번들로 올리고 AgentSkills 규격으로 검증합니다. 번들
  원본은 S3 스킬 버킷에 두고 레코드는 그 위치만 가리킵니다.
- 레코드 상세의 Usage 탭은 레코드 종류에 맞게 읽습니다. 에이전트는 턴·사용자·토큰·툴 호출과
  AgentCore Evaluations 점수, 스킬·MCP 서버는 그것을 첨부하거나 호출한 **도달 에이전트**
  기준의 턴·툴 호출(사용량 원장은 에이전트 키로만 쓰이므로 하네스 구성과 게이트웨이 타깃에서
  역귀속)을 보여 줍니다. MCP 레코드의 툴은 스키마대로 인자를 채워 시험 호출합니다.
- 레코드에는 팀이 붙습니다(커스텀 메타데이터 `team`, harness 는 `Team` 태그). admin 은 전부,
  그 외는 공유 레코드와 자기 팀 레코드만 목록·검색·상세·실행에서 보고, 팀을 알 수 없는
  레코드는 숨깁니다. 팀 기능을 켜지 않은 배포는 기존처럼 전부 보입니다.
- 레지스트리의 커스텀 메타데이터 스키마(owner·team·tier 등)를 폼으로 받아 레코드에 붙이고
  검색 필터로 씁니다. MCP·A2A 레코드는 엔드포인트에서 정의를 동기화할 수 있고, 승인된
  레코드를 편집해도 승인본이 계속 제공되는 동안 채팅이 끊기지 않습니다.
- 레지스트리 자체가 MCP 서버입니다. 플랫폼 게이트웨이에 `registry` 타깃으로 붙어 에이전트가
  대화 중에 카탈로그를 검색하고, 화면의 **IDE 연결**로 Kiro·Claude Code 에서도 같은 엔드포인트에
  붙습니다.

<table>
  <tr>
    <td width="50%"><img src="docs/images/registry-search.png" alt="자연어 하이브리드 검색 — 관련도순으로 나온 에이전트·스킬 레코드와 팀·소유자 메타데이터"></td>
    <td width="50%"><img src="docs/images/registry-detail-usage.png" alt="MCP 레코드 상세 — 이 서버를 호출한 에이전트 기준의 턴·툴 호출과 연결된 에이전트"></td>
  </tr>
  <tr>
    <td align="center"><sub>자연어 하이브리드 검색 — 관련도순으로 나온 에이전트·스킬 레코드와 팀·소유자 메타데이터</sub></td>
    <td align="center"><sub>MCP 레코드 상세 — 도달 에이전트 기준 사용량과 연결된 에이전트</sub></td>
  </tr>
</table>

### 3. 코드 없는 에이전트 조합 — AgentCore Harness + Registry

<p align="center">
  <img src="docs/images/harness-compose-flow.png" alt="Harness 조합 — Registry의 재료로 CreateHarness를 호출하고, 결과를 A2A 레코드로 다시 등록합니다" width="900"><br>
  <sub>Harness 조합 — Registry 의 재료로 CreateHarness 를 호출하고, 결과를 A2A 레코드로 다시 등록합니다</sub>
</p>

- `/harness` 화면은 네 단계(기본 정보 → 도구·스킬 → 고급 설정 → 검토)로 나뉩니다. Registry 의
  MCP 서버·Agent Skills, AWS Agent Toolkit 스킬 카탈로그, 내장 툴(Code Interpreter·Browser),
  사용자의 Knowledge Base 게이트웨이를 고르고, 출력 토큰·반복 횟수·제한 시간·팀·허용 툴·메모리
  보존 기간을 정한 뒤 `CreateHarness` 를 호출합니다. 만들어진 harness 는 A2A 레코드로
  Registry 에 다시 등록되어 곧바로 채팅에서 선택됩니다.
- **모델 백엔드** — 모델은 Amazon Bedrock 또는 **LLM 엔드포인트**(LiteLLM 프록시, OpenAI 호환
  게이트웨이)에서 가져옵니다. 엔드포인트는 admin 이 같은 단계의 **엔드포인트 관리**에서 URL·API
  키·모델 목록으로 등록하고, 키는 AgentCore Identity 의 API key credential provider 에
  둡니다. 조합 요청은 엔드포인트 이름만 싣고 URL 은 받지 않습니다. 일반 사용자는 엔드포인트가
  나열한 모델만(목록이 없는 엔드포인트는 admin 만) 쓰고, 팀에 허용 모델이 있으면 거기에도
  있어야 합니다. Bedrock Guardrail 은 엔드포인트 모델에 적용되지 않습니다. 엔드포인트
  harness 는 프로세스 안에 API 키를 갖게 되므로 셸과 파일 쓰기 툴을 뺀 안전 목록
  (`read`·`todo_write`·`retrieve_context`·`subagent`·`web_fetch` 와 붙인 툴)으로만 돕니다.
- admin 은 `UpdateHarness` 로 기존 harness 를 제자리에서 수정합니다. AgentCore 가 새
  버전을 만들고 READY 가 되면 DEFAULT 엔드포인트를 옮기므로 ARN 과 Registry 레코드는
  그대로입니다.
- 팀에 속한 사용자가 만든 harness 는 그 팀의 실행 역할로 돌고 `allowedTools` 는 팀 허용
  목록으로 제한됩니다. 게이트웨이 쪽에서는 같은 역할을 AgentCore Policy 가 다시 판정하므로,
  harness 정의를 우회해도 팀 밖의 툴은 호출되지 않습니다.
- **실행 전 확인** — 만든 사람이 "실행 전 확인 툴"에 지정한 툴(`allowedTools` 와 같은
  패턴, 예: `@builtin`, `*___send_mail`)은 실행 직전에 멈추고, 대화 중인 본인이 채팅의 확인
  카드에서 툴 이름과 입력을 보고 **이번만 허용 / 이 대화에서 계속 허용 / 거부** 를 고릅니다.
  harness 의 `before_tool_call` 훅(Lambda)이 답을 기다리므로 카드에서 본 그 호출이 그대로
  실행됩니다. 거부하면 그 툴만 건너뛰고 에이전트는 이어서 답합니다. 최대 15분(턴 제한 시간이
  더 이르면 그때)까지 기다리고, 답이 없거나 훅·저장소에 오류가 나면 실행하지 않습니다. 대화의
  주인만 답할 수 있고(관리자도 남의 대화에는 답할 수 없음), 허용·거부는 감사 로그에 남습니다.
  채팅에서 시작하지 않은 호출(평가 등)에서는 지정한 툴이 바로 거부됩니다. Runtime 에이전트는
  대상이 아닙니다.

<table>
  <tr>
    <td width="50%"><img src="docs/images/harness-wizard-tools.png" alt="/harness 2단계 도구·스킬 — Registry 의 MCP 서버·스킬과 지식 베이스를 고릅니다"></td>
    <td width="50%"><img src="docs/images/harness-llm-endpoint.png" alt="/harness 1단계 기본 정보 — 모델 백엔드로 LLM 엔드포인트를 고르고 모델 ID 를 적습니다"></td>
  </tr>
  <tr>
    <td align="center"><sub>2단계 도구·스킬 — Registry 의 MCP 서버·스킬과 지식 베이스를 고릅니다</sub></td>
    <td align="center"><sub>1단계 기본 정보 — 모델 백엔드로 LLM 엔드포인트를 고른 화면</sub></td>
  </tr>
</table>

### 4. 툴 — AgentCore Gateway

툴은 모두 AgentCore Gateway 의 MCP 엔드포인트로 제공되고, authorizer 는 `AWS_IAM` 입니다.
Runtime 과 Harness 는 각자의 실행 역할로 SigV4 서명해 호출합니다. 사용자 토큰은 툴
계층으로 흐르지 않고, 서버가 턴마다 쓴 **통행증**으로 게이트웨이가 "지금 누구의 대화인지"를
확인합니다(아래 "사용자 확인").

| 게이트웨이 | 타깃 | 툴 |
| --- | --- | --- |
| Lambda 툴 게이트웨이 (Terraform) | AWS Lambda + Web Search 커넥터 | 웹 검색(**AgentCore Web Search**), `fetch_url`, `current_time`, `calculate`, artifact 툴 |
| 내장 툴 게이트웨이 (boto3 스크립트) | Web Search 커넥터 + Lambda 브리지 | 웹 검색, **AgentCore Code Interpreter**, **AgentCore Browser** |
| Knowledge Base 게이트웨이 (KB 마다 하나) | Bedrock Knowledge Bases 커넥터 | 해당 KB 검색 |

- Code Interpreter 와 Browser 는 게이트웨이 타깃 타입이 없는 데이터 플레인 API 라서
  Lambda 가 MCP 툴로 감쌉니다. 리소스는 하나를 공유하고 **세션**이 격리 단위이며,
  게이트웨이의 REQUEST 인터셉터가 호출자 식별자를 실어 대화마다 별도 세션에 붙게 합니다.
- Code Interpreter 가 만든 파일(pptx·docx·pdf·이미지)은 artifact 로 채팅에 뜹니다.
  게이트웨이의 `browser_screenshot` 이 찍은 화면은 툴 결과 박스 안의 이미지로 뜹니다.
  Harness 의 내장 브라우저는 스크린샷을 샌드박스 파일로 저장하므로, 턴이 끝난 뒤
  수거된 artifact 카드에 그림이 함께 보입니다.
- 실행 역할의 툴 권한은 **AgentCore Policy** 로 강제합니다. 게이트웨이에 정책
  엔진을 붙이고 호출자(`principal is AgentCore::IamEntity`, 실행 역할 ARN)별로 허용 액션을
  Cedar 로 적습니다. 플랫폼 역할(런타임·기본 harness·서버)은 전체 허용, 팀 역할은 팀이
  고른 툴만 허용, 공유 툴(web search)은 모두에게 열립니다. `LOG_ONLY` 로 먼저 관찰하고
  `ENFORCE` 로 바꾸면 거부된 툴은 `tools/list` 에서도 사라집니다.
- **사용자 확인** — 실행 역할만으로는 같은 에이전트를 쓰는 사람들을 구분할 수 없습니다.
  서버는 턴을 시작할 때 DynamoDB 에 통행증(사용자, 팀, 쓸 수 있는 게이트웨이, 막힌 툴,
  60초 수명)을 쓰고 턴이 끝나면 지웁니다. 위 세 종류 게이트웨이의 REQUEST 인터셉터(검문 Lambda)가
  `tools/call` 마다 통행증을 읽어 호출자 역할·게이트웨이·툴을 대조하고, 누가 어떤 툴을
  불렀는지 CloudWatch Logs 에 남깁니다. `identity_gate_mode` 가 `log_only` 면 기록만 하고
  `enforce` 면 맞지 않는 호출을 거부합니다. 거부는 에이전트 현황의 정책 거부 목록에 사유와 함께
  보입니다. 플랫폼 Lambda 툴 Gateway에서 일반 사용자는 소속 팀에 배정된 도구와 명시적으로
  공유한 도구만 쓸 수 있고, 조건부 도구는 지정 팀과 Cedar 조건을 함께 확인합니다. MCP Apps 버튼처럼 서버가 대신 부르는 호출도 누른 사람의 통행증으로 지나갑니다.
- **쓰기 툴과 개인 권한** — admin 이 `/org` 에서 툴마다 **쓰기**(상태를 바꾸는 툴)와 **팀 전용**
  (플랫폼 역할이 못 부르는 툴)을 표시합니다. 쓰기 툴은 팀 설정에 사유가 있거나 사람에게
  승인된 개인 권한이 있어야 통행증에 실립니다. 사용자는 채팅의 "도구" 칩에서 권한을 요청하고,
  admin 이 기간을 정해 승인·반려·회수합니다. 표시가 없는 툴은 읽기로 취급되어 지금과 같은
  규칙(팀 목록·공유)으로 열립니다. 모의 쓰기 툴 `create_ticket`(`demo_tools`)으로 흐름을 볼 수 있습니다.

<p align="center">
  <img src="docs/images/chat-browser-screenshot.png" alt="Browser 툴이 찍은 스크린샷이 툴 결과 박스 안에 이미지로 표시된 턴" width="900"><br>
  <sub>Browser 툴이 찍은 스크린샷이 툴 결과 박스 안에 이미지로 표시된 턴</sub>
</p>

### 5. 사내 문서 연결 — Amazon Bedrock Knowledge Bases

- `/knowledge` 에서 사용자가 지식 베이스를 만들고 문서를 올리거나 지정한 S3 버킷을
  동기화합니다. 서버가 백그라운드에서 **관리형(MANAGED) Knowledge Base → S3 데이터
  소스 → 전용 AgentCore Gateway → Knowledge Base 커넥터 타깃**을 멱등하게 프로비저닝합니다.
- 게이트웨이 타깃은 해당 Knowledge Base ID 로 고정되므로, 한 사용자의 게이트웨이로는
  다른 사용자의 지식 베이스를 조회할 수 없습니다. 완성된 게이트웨이는 Harness 에 툴로
  부착됩니다.
- 지식 베이스는 소유자만 읽고 쓰며, `shared` 로 표시하면 모두 읽을 수 있습니다.

<p align="center">
  <img src="docs/images/knowledge-detail.png" alt="Knowledge Base 상세 — 올린 문서와 색인 상태" width="900"><br>
  <sub>Knowledge Base 상세 — 올린 문서와 색인 상태</sub>
</p>

### 6. 산출물 — Artifacts (Amazon S3)

- 에이전트가 만든 문서(markdown·code·html·svg·mermaid·csv·json)와 샌드박스 파일은 채팅
  본문이 아니라 우측 패널에 렌더링되고, **서버가** S3 에 저장해 presigned URL 로
  공유합니다. 저장을 서버가 하므로 런타임에 S3 권한을 줄 필요가 없습니다.
- 첨부한 이미지·문서는 S3 에 저장하고 메시지에는 참조만 남긴 채 모델 입력으로 전달합니다.

<table>
  <tr>
    <td width="50%"><img src="docs/images/chat-artifact-markdown.png" alt="markdown artifact — 채팅 옆 패널의 미리보기·소스와 버전"></td>
    <td width="50%"><img src="docs/images/chat-sandbox-files.png" alt="에이전트가 샌드박스에서 만든 파일(png·docx·xlsx·md) 카드와 패널의 이미지 미리보기"></td>
  </tr>
  <tr>
    <td align="center"><sub>markdown artifact — 채팅 옆 패널의 미리보기·소스와 버전</sub></td>
    <td align="center"><sub>에이전트가 샌드박스에서 만든 파일(png·docx·xlsx·md) 카드와 패널의 이미지 미리보기</sub></td>
  </tr>
</table>

### 7. 대화형 툴 UI — MCP Apps

- MCP Apps(SEP-1865)는 MCP 서버가 제공하는 HTML UI 를 호스트가 렌더링하는 MCP 공식
  확장입니다. 앱은 `_meta.ui.resourceUri` 를 선언한 툴의 호출에 붙고, 규격대로 ALB 의
  별도 리스너(다른 출처)의 샌드박스 iframe 에서 앱마다 계산한 CSP 로 렌더링됩니다.
- 규격을 따르는 MCP 서버면 무엇이든 붙습니다. 공개 서버인 Excalidraw
  (`https://mcp.excalidraw.com/mcp`)와 draw.io(`https://mcp.draw.io/mcp`)로 확인했습니다.
  Registry 에 MCP 레코드로 등록하고 에이전트에 붙이면 됩니다([`DEPLOYMENT.md`](DEPLOYMENT.md)).

<table>
  <tr>
    <td width="50%"><img src="docs/images/mcp-apps-sequence.png" alt="툴 호출에서 iframe 마운트까지의 메시지 흐름"></td>
    <td width="50%"><img src="docs/images/chat-mcp-app.png" alt="채팅 안에 렌더링된 Excalidraw 앱"></td>
  </tr>
  <tr>
    <td align="center"><sub>툴 호출에서 iframe 마운트까지의 메시지 흐름</sub></td>
    <td align="center"><sub>채팅 안에 렌더링된 Excalidraw 앱</sub></td>
  </tr>
</table>

### 8. 운영 · 에이전트 현황

관리자는 사이드바에서 **운영**을 엽니다. **에이전트 현황**(`/insights`)에서는 사용량과 비용을 확인하고, **조직 관리**(`/org`)에서는 팀·사용자·비용 한도를 관리합니다.
에이전트 현황의 첫 화면은 조직 전체의 핵심 지표와 일별 추이입니다.
비용·모델, 팀·사용자, 구성 요소, 정책·가드레일은 조직 전체 메뉴에서 확인합니다.
에이전트 분석에서는 사용량, 대화 추적, 품질 평가, 실패 분석 메뉴가 항상 보이며 선택한 에이전트가 메뉴 간에 유지됩니다.
위젯 설정에서 표시 항목과 너비를 바꾸고, 위젯을 끌어 같은 메뉴 안에서 순서를 조정할 수 있습니다.
운영 화면 캡처의 수치는 예시 데이터입니다.

<p align="center">
  <img src="docs/images/insights-overview.png" alt="에이전트 현황 개요 — 조직 전체·에이전트 분석 메뉴, 핵심 지표와 일별 추이" width="900"><br>
  <sub>에이전트 현황 개요 — 조직 전체·에이전트 분석 메뉴, 핵심 지표와 일별 추이</sub>
</p>

- **사용량과 모델 비용** — 턴마다 토큰 사용량을 DynamoDB 원장에 멱등하게 기록하고,
  쓰기 시점의 토큰 가격으로 비용을 매깁니다. 가격표는 **AWS Cost Explorer** 의 실제 청구액과
  주기적으로 대조해 자동으로 보정되며(청구서로 보정된 가격), 비어 있는 가격은 관리자가
  청구서·**AWS Price List API**·직접 입력으로 채웁니다. 청구 합계는 `Platform` 비용
  할당 태그로 이 스택만 읽습니다.
- **AgentCore 기능별 비용** — 모델 토큰과 Runtime CPU·메모리, Gateway, Memory, Data
  Transfer 가 각각 얼마인지 구성별로, 그리고 에이전트별 합계를 트리맵으로 봅니다.
  AgentCore Runtime 의 vCPU·메모리 사용량은 CloudWatch 지표에서 일 단위로 수집하고,
  vended `USAGE_LOGS` 로 세션(스레드) 단위까지 나눕니다. CloudWatch 지표가 없는 항목은
  청구서 금액을 날짜 단위로 적어 7일·30일 기간에 맞게 보여 줍니다.
- **안전** — 스트림의 **Bedrock Guardrails** 트레이스에서 개입률, 필터별·에이전트별·
  사용자별 개입, 가드레일이 적용되지 않은 에이전트를 집계합니다. 매치된 텍스트는
  저장하지 않습니다.
- **품질** — **AgentCore Evaluations** 의 Batch Evaluation 으로 에이전트별 내장 평가자
  점수를 받고, 같은 API 의 Insights(preview)로 실패 원인·사용자 의도·실행 패턴
  클러스터를 받습니다. 스레드 단위 span 은 **CloudWatch Logs Insights** 로 드릴다운합니다.
- **사람·팀 단위 거버넌스** — 사용자별 사용량, 팀별 비용·턴·1인당 턴·일일 경고 대비,
  게이트웨이 정책이 무엇을 막았는지, 어떤 MCP·스킬·툴이 어느 에이전트에 재사용되는지,
  하루 비용이 평소 중앙값에서 크게 벗어난 날의 이상치 알림.

<p align="center">
  <img src="docs/images/insights-cost.png" alt="비용·모델 메뉴의 구성별 비용과 에이전트별 비용 분포" width="900"><br>
  <sub>비용·모델 메뉴에서 본 구성별 비용과 에이전트별 비용</sub>
</p>

`/settings`(admin)에서는 일반 사용자에게 보일 메뉴와 모델 토큰 가격을 관리합니다. 가격표는
이 스택이 쓰는 모델의 1M 토큰당 입력·출력·캐시 읽기·캐시 쓰기 가격을 보여 주고, 값을 바꾸면
적용 시작일 이후 대화의 비용이 다시 계산됩니다. 등록된 MCP 서버의 툴은 레지스트리
패널에서 시험 호출합니다.

<p align="center">
  <img src="docs/images/settings-model-prices.png" alt="/settings 모델 토큰 가격 — 모델별 1M 토큰당 입력·출력·캐시 가격, 모델 추가와 AWS 공시 가격 확인" width="900"><br>
  <sub>/settings 모델 토큰 가격 — 모델별 1M 토큰당 가격, 모델 추가와 AWS 공시 가격 확인</sub>
</p>

<p align="center">
  <img src="docs/images/registry-mcp-tool-tryout.png" alt="MCP 툴 시험 호출 — 스키마대로 인자를 채워 실행하고 원본 결과를 봅니다" width="900"><br>
  <sub>MCP 툴 시험 호출 — 스키마대로 인자를 채워 실행하고 원본 결과를 봅니다</sub>
</p>

### 9. 운영 · 조직 관리

팀은 플랫폼의 1급 개념입니다. 사용자는 Cognito 그룹 `team:<이름>` 으로 팀에 속하고, 팀마다
허용 모델·허용 툴·일일 비용 경고·일일 비용 한도가 있습니다. 레코드 가시성, harness 실행 역할, 턴별 모델
오버라이드, 게이트웨이 툴 호출이 모두 이 팀 설정을 따릅니다.

- **운영 → 조직 관리**(`/org`)에서 팀을 만들면 서버가 **Cognito 그룹 → 팀 실행 역할(IAM, 경로
  `/<project>/teams/`, harness boundary 부착) → 게이트웨이 Cedar 정책**을 멱등하게
  순서대로 만들고, 실패한 단계를 행에 남겨 그 단계부터 다시 시도합니다. 서버에 주는 IAM
  권한은 이 경로와 permissions boundary 조건으로 묶여 있어 서버가 자기보다 넓은 역할을
  만들 수 없습니다.
- 사용자 초대·역할·팀 배정·비활성화는 Cognito 풀에 직접 쓰고, 구성원은 복제하지 않고 풀을
  라이브로 읽습니다(콘솔에서 바꾼 것이 그대로 보임). Entra ID 사용자는 마지막 로그인
  스냅샷과 그룹 ID 매핑으로 읽기만 합니다.
- 왼쪽 목록 하나에 모든 팀·모든 사용자·팀별 항목과 기본 비용 한도·감사 로그가 놓입니다. 이
  페이지에서 한 행위는 감사 로그에, 콘솔에서 바꿔 어긋난 것은 접히는 드리프트 띠로 봅니다.
- **일일 비용 한도**는 경고와 달리 실제로 막습니다. 채팅 턴을 시작할 때 서버가 그 사람의
  한도(전사 기본값, 또는 사용자 시트에서 준 개인 한도·한도 없음)와 턴이 귀속되는 팀의 한도를
  오늘 사용량과 비교해, 하나라도 넘었으면 스트림을 열지 않고 429 로 거절합니다. 업무일
  자정에 풀리고, 그 전에는 관리자가 한도를 올립니다. 한도를 설정하기 전에는 아무도 막히지
  않습니다. 알려진 한계: 비용은 턴이 끝날 때 기록되므로 진행 중인 턴은 끝까지 가고, 가격이
  등록되지 않은 모델의 턴은 0원으로 집계되며, 여러 팀에 속한 사람은 귀속 팀 하나만
  검사하고, 원장을 읽지 못하면 경고 로그를 남기고 통과시킵니다.
- **툴 속성·권한 요청.** 툴 목록에서 툴마다 쓰기·팀 전용을 켜고 끕니다. 팀 전용을 바꾸면
  서버가 플랫폼 역할에 대한 forbid 정책을 다시 쓰고, 어긋나면 드리프트 띠에서 다시 적용합니다.
  팀 설정에서 쓰기 툴을 허용 툴에 넣으려면 10자 이상의 사유가 필요합니다. 권한 요청 항목은
  대기 요청을 사람·툴·사유·요청이 나온 대화와 함께 보여 주고, 사용자 시트에서는 그 사람의
  개인 권한을 회수하거나 직접 부여합니다. 개인 권한은 통행증만 넓힙니다: 실행 역할이 Cedar 로
  못 쓰는 툴(팀 전용 툴, 팀 역할 harness 의 팀 목록 밖 툴)은 권한이 있어도 열리지 않습니다.
- 팀의 오늘 비용은 사용량 원장에서 읽어 일일 경고와 비교해 표시하고, 에이전트 현황의 팀
  위젯이 팀별 일별 비용·점유·1인당 턴·턴당 비용·경고 대비를, 정책 위젯이 ENFORCE 차단과
  LOG_ONLY 판정을 나눠서 그립니다.

<table>
  <tr>
    <td width="50%"><img src="docs/images/org-teams.png" alt="조직 관리의 모든 팀 — 팀별 구성원·허용 모델·정책 연결·30일 비용·오늘 비용과 일일 경고"></td>
    <td width="50%"><img src="docs/images/org-team-detail.png" alt="팀 설정 — 일일 비용 경고와 한도, 허용 모델, 허용 툴"></td>
  </tr>
  <tr>
    <td align="center"><sub>조직 관리의 모든 팀 — 구성원·허용 모델·정책 연결·30일 비용·오늘 비용과 일일 경고</sub></td>
    <td align="center"><sub>팀 설정 — 일일 비용 경고와 한도, 허용 모델, 허용 툴(공유 표시)</sub></td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%"><img src="docs/images/org-users.png" alt="조직 관리의 모든 사용자 — 역할·팀·상태와 30일 턴·비용, 초대"></td>
    <td width="50%"><img src="docs/images/org-audit.png" alt="조직 관리의 감사 로그 — 운영 작업의 행위자·대상·변경 내용·결과"></td>
  </tr>
  <tr>
    <td align="center"><sub>모든 사용자 — Cognito 풀을 라이브로 읽은 역할·팀·상태와 30일 턴·비용</sub></td>
    <td align="center"><sub>감사 로그 — 앱 생성·열기·공개 범위 변경·중지의 행위자·대상·변경 내용</sub></td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%"><img src="docs/images/insights-teams.png" alt="팀·사용자 메뉴의 일별 팀 모델 비용, 팀별 비용 점유, 1인당 턴, 턴당 모델 비용"></td>
    <td width="50%"><img src="docs/images/insights-policy.png" alt="정책·가드레일 메뉴의 ENFORCE 차단, LOG_ONLY 거부 판정, 허용 수와 팀·툴별 거부"></td>
  </tr>
  <tr>
    <td align="center"><sub>팀·사용자 메뉴에서 본 팀별 비용과 사용량</sub></td>
    <td align="center"><sub>정책·가드레일 메뉴에서 본 일별 정책 거부와 팀·툴별 차단</sub></td>
  </tr>
</table>

### 10. 웹 앱 호스팅 — Amazon CloudFront + S3 (선택)

`enable_app_hosting = true` 로 켜면 `/apps` 에서 정적 웹 앱(HTML 한 장, React·Vite 빌드
결과)을 올려 앱별 주소로 띄웁니다. 구조와 준비물은 [docs/app-hosting.md](docs/app-hosting.md)에
있습니다.

- 앱마다 공개본과 미리보기 두 주소가 있고, 여는 순간마다 플랫폼 서버가 소유자·공개 범위
  (본인·팀·조직 전체)·팀 구성원·중지 여부로 판단해 주소 하나에만 유효한 서명 쿠키를 줍니다.
  조직 전체 공개는 admin 승인을 거칩니다.
- 채팅의 artifact 패널에서 HTML artifact 를 **앱으로 게시**할 수 있습니다. 이렇게 만든
  버전은 출처 artifact 와 대화를 기록하고, 관리 시트에서 그 대화로 돌아갑니다.
- 관리 시트는 버전마다 올린 파일 이름과 번들에 든 파일 목록을 보여 줍니다.
- 카드에는 앱의 첫 화면이 뜹니다. 버전이 서빙되는 것을 확인한 뒤 서버가 AgentCore Browser
  세션으로 페이지를 열어 썸네일을 저장하므로 페이지의 코드는 서버 프로세스에서 실행되지
  않습니다. 썸네일이 없으면 제목 첫 글자를 보여 줍니다(`APP_HOSTING_THUMBNAILS=false` 로 끔).

<p align="center">
  <img src="docs/images/apps-gallery.png" alt="/apps — 앱 카드의 첫 화면 썸네일, 상태, 공개 범위(조직 전체·본인)" width="900"><br>
  <sub>/apps — 앱 카드의 첫 화면 썸네일, 상태, 공개 범위(조직 전체·본인)</sub>
</p>

### 11. 앱 빌더 — AgentCore Harness (선택)

`enable_app_builder = true` 로 켜면 `/apps` 의 **대화로 만들기** 로 웹 앱을 만드는 에이전트와
대화합니다. 결과는 채팅 옆에 버전별로 나타나고, 그대로 호스팅에 게시하거나 이미 올린 앱의
새 버전으로 올립니다. 켜는 방법과 한계는 [docs/app-builder.md](docs/app-builder.md)에 있습니다.

## 채팅 한 턴의 흐름

<p align="center">
  <img src="docs/images/chat-turn-sequence.png" alt="채팅 한 턴 — server 가 통행증을 쓰고 에이전트를 호출하며, 루프 안의 툴 호출은 Gateway 의 검문을 거칩니다" width="900"><br>
  <sub>채팅 한 턴 — server 가 통행증을 쓰고 에이전트를 호출하며, 루프 안의 툴 호출은 Gateway 의 검문을 거칩니다</sub>
</p>

## 보안 설계

- **인증** — Amazon Cognito User Pool 또는 Microsoft Entra ID(OIDC, Authorization Code +
  PKCE). 서버는 토큰의 `iss` 로 공급자를 가려 각자의 JWKS 로 서명을 검증합니다.
- **인가** — 역할(admin/user)과 리소스 소유권은 서버에서 강제합니다. 스레드·지식 베이스는
  생성자만 읽고 쓰며, Registry 상태 변경·Harness 수정과 삭제·운영·Settings
  는 admin 입니다. 프론트의 역할 게이트는 화면 편의일 뿐입니다.
- **실행 대상 고정** — 어떤 런타임·모델로 실행할지는 서버가 Registry 레코드와 허용 목록으로
  정합니다. 브라우저가 보낸 ARN 이나 모델 ID 는 쓰지 않습니다.
- **팀 범위** — 레코드 가시성과 harness 조합 재료는 호출자의 팀으로 좁히고, 턴별 모델은
  전역 허용 목록 안에서 팀 허용 모델로 다시 좁힙니다. 게이트웨이 툴은 호출자 실행 역할을
  AgentCore Policy(Cedar)가 판정하므로 harness 정의나 요청 바디로 우회할 수 없습니다.
  서버가 만드는 팀 실행 역할은 고정 경로와 permissions boundary 가 조건인 IAM 권한으로만
  만들어집니다.
- **네트워크** — `web`·`server` 는 프라이빗 서브넷에 있고 ALB 만 공개됩니다. MCP Apps 의
  HTML 은 별도 출처의 샌드박스 iframe 에서 실행됩니다.
- **최소 권한 IAM** — ECS 태스크, Runtime 실행 역할, Harness 역할, 게이트웨이 역할,
  Knowledge Base 서비스 역할을 각각 분리합니다. 게이트웨이는 `AWS_IAM` 인증이고, 사용자
  토큰은 툴 계층으로 흐르지 않습니다. 사람은 서버가 쓴 통행증으로 확인합니다.
- **툴 호출의 사용자 확인** — 서버가 턴 동안만 사는 통행증을 쓰고, 플랫폼이 만드는 게이트웨이
  (Lambda 툴·내장 툴·Knowledge Base)의 검문
  Lambda 가 `tools/call` 마다 통행 키·호출자 역할·게이트웨이·툴을 대조해 기록합니다
  (`identity_gate_mode`: `log_only` 는 기록만, `enforce` 는 거부). 차단된 사용자는 진행 중인
  턴도 1분 안에 통행증이 지워지고 턴이 취소됩니다. Entra(OIDC) 로그인도 Cognito 와 같이
  차단 목록을 확인합니다. 한계는 다음과 같습니다.
  - **쓰기 툴 권한은 admin 의 표시에 달려 있습니다.** 쓰기 툴을 읽기로 두면 플랫폼이 알아내지
    못합니다. 회수와 만료는 진행 중인 턴에 최대 20초 늦게 반영되고, `log_only` 에서는 기록만 합니다.
  - **게이트웨이를 거치지 않는 Harness 툴**(셸·파일 등 내장 툴, 네이티브 브라우저·코드
    인터프리터, 원격 MCP 서버)은 실행 역할 또는 무인증으로 동작하고 검문을 지나지 않습니다.
    이들은 에이전트 단위 `allowedTools` 와 실행 전 확인으로만 좁힙니다. 누가 썼는지는 서버의
    대화 기록과 사용량 기록에 남습니다.
  - 셸을 가진 에이전트는 실행 역할의 자격 증명으로 AWS API 를 직접 부를 수 있습니다. 이것은
    역할의 권한 경계가 막는 영역이고 사람 신원과 무관합니다.
  - 같은 실행 역할을 쓰는 에이전트가, 실행 중인 다른 세션의 세션 id 와 통행 키를 둘 다
    알아내면 그 턴 동안 그 사람으로 통과할 수 있습니다. 둘 다 서버와 그 세션의 호출 안에만
    있습니다.
  - Harness 가 `baggage` 로 세션 id 를 실어 주는 것은 문서에 없는 관찰된 동작입니다. 바뀌면
    Harness 의 게이트웨이 호출은 `no_pass` 가 됩니다(`enforce` 에서 거부, `log_only` 에서
    기록). 배포 확인 절차에 Harness 한 번 호출 → `allow` 로그 확인이 들어 있습니다.
  - 메모리의 `actor_id` 는 여전히 서버가 넘기는 값을 Runtime 이 믿습니다.
- **모델 안전** — Bedrock Guardrail 이 런타임과 Harness 의 모든 모델 호출 입력·출력에
  적용됩니다. 콘텐츠 필터와 프롬프트 공격 차단이 기본이고, 민감 정보(`guardrail_pii_block`
  은 턴을 거절, `guardrail_pii_mask` 는 답변에서만 가림, `guardrail_pii_patterns` 는 주민등록번호
  같은 사용자 정의 패턴)와 금지 주제(`guardrail_denied_topics`)는 조직 규칙에 맞춰 켭니다.
  마스킹은 모델에 들어가는 입력을 바꾸지 못하므로 모델에 보내면 안 되는 값은 차단으로 둡니다.
  마스킹은 Harness 에이전트의 답변에만 적용됩니다. Runtime 에이전트는 첫 글자를 빨리 내보내려고
  Guardrail 을 비동기로 돌리는데(`agent-runtime/agents/base.py`), Bedrock 은 비동기 모드에서
  마스킹을 하지 않습니다(도쿄 배포에서 확인: 같은 답이 Harness 에서는 `{EMAIL}`, Runtime 에서는
  원문). 어느 에이전트에서도 보이면 안 되는 값은 차단으로 둡니다.
  지식 베이스를 쓴 답변은 `guardrail_grounding_threshold` 를 켜면 검색된 문서와 대조해
  (contextual grounding) 근거가 약할 때 답변 아래에 주의 문구를 붙입니다. 답변이 이미
  스트리밍된 뒤라 차단이 아니라 알림입니다.
- **전송과 접근 기본값** — 인증서(`certificate_arn`) 없이는 plan 이 거절되고, ALB 허용
  대역(`alb_ingress_cidrs`)은 기본값이 없어 설치할 때 정해야 하며, WAF 는 기본으로 켜집니다.
  서버는 배포 환경(ECS)에서 인증 우회 플래그가 켜져 있으면 기동하지 않습니다.
- **데이터 보호** — DynamoDB 테이블은 PITR 과 삭제 보호가 켜져 있고, artifact 공유는
  최대 1시간 뒤 만료되는 presigned URL 로만 합니다. 공유 링크의 HTML·SVG 는 실행되지 않고
  소스로 열립니다.

> [!IMPORTANT]
> 평문 HTTP 배포는 `allow_insecure_http = true` 를 직접 써야만 가능합니다. 신뢰하는 망의
> 짧은 데모에만 쓰고, 실제 사용자에게 여는 배포는 ACM 인증서(`certificate_arn`)와
> 도메인(`public_host`)으로 올립니다. 웹의 `NEXT_PUBLIC_AUTH_DISABLED=true` 는 빌드 시
> 들어가는 값이라 서버가 막지 못하므로 배포 빌드에 넣지 않습니다.

## 저장소 구조

| 경로 | 내용 | 스택 |
| --- | --- | --- |
| `web/` | 채팅 UI, Registry·Harness·Knowledge·Apps·운영·Settings 화면, 로그인 | Next.js 16, React 19, TypeScript, Radix UI, Tailwind |
| `server/` | 인증·권한, 스트리밍 정규화, Registry·Harness·Knowledge Base·MCP·Insights·조직(팀 프로비저닝) API | FastAPI, boto3 |
| `agent-runtime/` | AgentCore Runtime 기본 에이전트와 배포 스크립트 | Strands Agents SDK |
| `app-builder/` | 앱 빌더의 작업 환경 이미지와 앱 기본 코드 | Node, React 19, Vite |
| `infra/` | 전체 AWS 인프라와 내장 툴 게이트웨이 배포 스크립트 | Terraform, boto3 |
| `installer/` | 배포 자동화 TUI (`./install.sh`) | Python 3.13, Textual |

## 배포

**[`DEPLOYMENT.md`](DEPLOYMENT.md)** 에 전체 절차가 있습니다. 기반 배포(state 백엔드 →
인프라 → 이미지)만으로 Harness 에이전트·Registry·Gateway 툴·Knowledge Base·운영 화면이
동작하고, Runtime 에이전트·내장 툴 게이트웨이·MCP 서버(MCP Apps 예제 포함)는 필요할 때 추가로
배포합니다. 아래는 요약입니다.

### 사전 요구사항

- AWS 계정과 관리자 수준 자격 증명, 리전 `ap-northeast-1`(도쿄, 기본값)
- Amazon Bedrock 에서 Anthropic Claude 모델 접근 권한
- Terraform, AWS CLI v2, Docker(`linux/amd64` 빌드 가능), Python 3.13, Node.js + Yarn

### 인스톨러 TUI (권장)

```bash
./install.sh                 # 배포 TUI 실행
./install.sh --dry-run       # 실행 없이 조립된 명령만 확인
```

인스톨러는 Terraform 변수를 폼으로 받아 `terraform.tfvars` 와 `.env` 를 채우고, state
백엔드·인프라 적용·이미지 빌드·AgentCore Memory 생성을 순서대로 실행합니다. Runtime
에이전트 배포는 그다음 `agent-runtime/scripts/deploy.sh` 로 합니다. 진행 상태를 따로
저장하지 않고 매번 실제 리소스를 조회하므로, CLI 로 중간까지 진행한 환경에서도
이어집니다. 접속 주소는 `terraform output alb_url` 입니다. 화면 캡처와 함께 단계별로
따라가는 안내는 [`docs/installer-guide.md`](docs/installer-guide.md) 에 있습니다.

인스톨러 없이 진행하는 수동 절차, Entra ID 설정, 모듈 목록은 [`infra/README.md`](infra/README.md)에 있습니다.

### 비용

이 샘플은 사용하지 않아도 비용이 나는 리소스(NAT 게이트웨이, ALB, WAF web ACL, Fargate 태스크)를
포함하고, 모델 호출·AgentCore Runtime·Evaluations·Knowledge Bases 는 사용량에 따라
과금됩니다. 쓰지 않는 동안은 다음으로 태스크를 0 으로 내리고 NAT·EIP 를 지울 수
있습니다(데이터·ALB·AgentCore 리소스는 보존).

```bash
infra/scripts/park.sh down   # 일시 중지
infra/scripts/park.sh up     # 재개
```

## 로컬 개발

```bash
cp server/env.example server/.env    # 값 채우기 (배포 스택 값은 terraform output 에서)
./run.sh                             # backend(:8000) + frontend(:3000) + 샌드박스(:3001)
./run.sh --install                   # 의존성(pip/yarn) 설치 후 실행
```

브라우저는 `http://localhost:3000` 만 엽니다. 각 기능은 환경 변수로 켜지므로 값이 없는
기능만 꺼지고 나머지는 그대로 뜹니다. 필요한 값과 효과는
[`server/env.example`](server/env.example)에 있습니다.

## 정리

Terraform 밖에서 만든 리소스를 먼저 지웁니다: 화면에서 만든 Harness·Knowledge Base 는
각 화면의 삭제로, 내장 툴 게이트웨이는 `infra/builtin_tools_gateway/deploy.py down` 으로,
`deploy.sh` 로 배포한 Runtime 에이전트는 AgentCore 콘솔이나 CLI 로 지웁니다.

그다음 스택을 지웁니다. DynamoDB 테이블은 삭제 보호가 켜져 있어 백업 → 보호 해제 →
삭제의 순서를 거칩니다([`infra/README.md`](infra/README.md)).

```bash
infra/scripts/backup.sh
cd infra/envs/standalone
terraform apply -var allow_destroy=true   # 1단계: 삭제 보호 해제
terraform destroy                          # 2단계
```

## 문서

- 인프라 배포: [`infra/README.md`](infra/README.md)
- 백엔드 아키텍처: [`server/ARCHITECTURE.md`](server/ARCHITECTURE.md)
- 에이전트 런타임: [`agent-runtime/README.md`](agent-runtime/README.md)
- 앱 빌더: [`docs/app-builder.md`](docs/app-builder.md)
- Lambda 툴 게이트웨이: [`infra/modules/mcp_gateway/README.md`](infra/modules/mcp_gateway/README.md)
- 내장 툴 게이트웨이: [`infra/builtin_tools_gateway/README.md`](infra/builtin_tools_gateway/README.md)
- 게이트웨이 정책(AgentCore Policy): [`infra/modules/gateway_policies/README.md`](infra/modules/gateway_policies/README.md)

## License

This project is licensed under the MIT-0 License. See the [LICENSE](../../LICENSE) file.
