# 기능 상세

[README](../README.md)의 기능 요약을 화면 캡처와 함께 자세히 설명합니다. 권한과 보안은
[security.md](security.md)에 있습니다.

## 1. 두 가지 실행 경로 — AgentCore Runtime 과 Harness

<p align="center">
  <img src="images/execution-paths.png" alt="두 실행 경로 — Runtime(코드 배포)과 Harness(코드 없는 조합)의 이벤트를 server가 하나의 SSE 스트림으로 정규화합니다" width="900"><br>
  <sub>두 실행 경로 — Runtime(코드 배포)과 Harness(코드 없는 조합)의 이벤트를 server가 하나의 SSE 스트림으로 정규화합니다</sub>
</p>

- **AgentCore Runtime** — `agent-runtime/` 의 Strands 에이전트를 컨테이너로 배포합니다.
  `scripts/deploy.sh` 한 번이 배포부터 Registry 등록까지 하고, `agents/` 에 모듈을
  추가하면 별도 Runtime 으로 배포됩니다. 기본 에이전트 `bap_default` 는 Gateway 툴과
  artifact 툴을 쓰며, AgentCore Memory 에서 최근 대화와 세션 요약을 사용자별로 복원합니다.
- **AgentCore Harness** — 시스템 프롬프트·모델·툴·스킬로 정의하는 관리형 에이전트입니다.
  메모리와 실행 루프는 AgentCore 가 관리합니다.
- **이 대화만 덮어쓰기** — 두 경로 모두 에이전트 정의는 그대로 둔 채 한 스레드에서만
  모델과 시스템 프롬프트를 바꿀 수 있습니다. 모델은 운영자 허용 목록(`allowed_models`)과
  팀 허용 모델 안에서만 고릅니다.
- **백그라운드 실행** — 요청 한 번의 실행은 서버의 백그라운드 태스크가 끝까지 처리합니다. 탭을 닫아도
  에이전트는 계속 실행되고, 스레드를 다시 열면 지금까지의 이벤트를 재생한 뒤 실시간으로
  이어집니다. Stop 을 누르면 실행을 실제로 중단합니다. 실행 중인 답변은 15초마다 저장하므로
  서버 태스크가 강제로 종료돼도 그때까지의 내용이 남습니다.
- **요청 예약** — 응답 중에도 다음 요청을 5개까지 예약할 수 있습니다. 서버가 순서대로
  실행하므로 창을 닫아도 됩니다. 앞선 실행이 중지되거나 실패하면 보류합니다.

<table>
  <tr>
    <td width="50%"><img src="images/chat-runtime-tools.png" alt="Runtime 에이전트의 툴 호출 박스(웹 검색·create_artifact)와 artifact 카드"></td>
    <td width="50%"><img src="images/chat-guardrail-blocked.png" alt="Bedrock Guardrail이 프롬프트 공격을 차단한 응답"></td>
  </tr>
  <tr>
    <td align="center"><sub>Runtime 에이전트의 툴 호출 박스(웹 검색·create_artifact)와 artifact 카드</sub></td>
    <td align="center"><sub>Bedrock Guardrail 이 프롬프트 공격을 차단한 응답</sub></td>
  </tr>
</table>

<p align="center">
  <img src="images/chat-thread-overrides.png" alt="이 대화만 덮어쓰기 — harness 의 기본 모델(Claude Haiku 5.5)과 시스템 프롬프트를 보여 주고 이 스레드에서만 바꿉니다" width="900"><br>
  <sub>이 대화만 덮어쓰기 — harness 의 기본 모델과 시스템 프롬프트를 보여 주고 이 스레드에서만 바꿉니다</sub>
</p>

## 2. 에이전트 카탈로그 — AgentCore Registry

- A2A 에이전트, MCP 서버, Agent Skills 레코드를 하이브리드 검색(semantic + keyword)으로
  찾습니다. 채팅에서 고르는 에이전트가 곧 Registry 레코드입니다.
- 레코드는 DRAFT → 제출 → 승인/반려 → 폐기를 거칩니다. 승인은 등록한 사람이 아닌 다른
  admin 이 **출처·권한 범위·네트워크 접근**을 확인하고 하며, 확인 내용은 감사 로그에
  남습니다. 검토하는 동안 내용이 바뀌면 승인되지 않습니다. 승인된 적 없는 레코드의 상세는
  등록한 사람과 admin 만 봅니다.
- Harness 를 만들면 자동 등록되고, Runtime 은 배포 스크립트나 화면의 **Sync deployed**
  로 등록합니다.
- 레코드마다 팀을 지정합니다. admin 은 전부, 그 외는 공유 레코드와 자기 팀 레코드만 봅니다.
- 레코드 상세에서 사용량(요청 수·사용자·토큰·Evaluations 점수)을 보고, MCP 서버의 툴은
  스키마대로 인자를 채워 시험 호출합니다.
- 레지스트리 자체가 MCP 서버여서 에이전트가 대화 중에 카탈로그를 검색하고, **IDE 연결**로
  Kiro·Claude Code 에서도 연결합니다.

<table>
  <tr>
    <td width="50%"><img src="images/registry-search.png" alt="자연어 하이브리드 검색 — 관련도순으로 나온 에이전트·스킬 레코드와 팀·소유자 메타데이터"></td>
    <td width="50%"><img src="images/registry-detail-usage.png" alt="MCP 레코드 상세 — 이 서버를 호출한 에이전트 기준의 요청 수·툴 호출과 연결된 에이전트"></td>
  </tr>
  <tr>
    <td align="center"><sub>자연어 하이브리드 검색 — 관련도순으로 나온 에이전트·스킬 레코드와 팀·소유자 메타데이터</sub></td>
    <td align="center"><sub>MCP 레코드 상세 — 이 서버를 호출한 에이전트 기준 사용량과 연결된 에이전트</sub></td>
  </tr>
</table>

<p align="center">
  <img src="images/registry-mcp-tool-tryout.png" alt="MCP 툴 시험 호출 — 스키마대로 인자를 채워 실행하고 원본 결과를 봅니다" width="900"><br>
  <sub>MCP 툴 시험 호출 — 스키마대로 인자를 채워 실행하고 원본 결과를 봅니다</sub>
</p>

## 3. 코드 없는 에이전트 조합 — AgentCore Harness + Registry

<p align="center">
  <img src="images/harness-compose-flow.png" alt="Harness 조합 — Registry의 재료로 CreateHarness를 호출하고, 결과를 A2A 레코드로 다시 등록합니다" width="900"><br>
  <sub>Harness 조합 — Registry 의 재료로 CreateHarness 를 호출하고, 결과를 A2A 레코드로 다시 등록합니다</sub>
</p>

- `/harness` 의 네 단계(기본 정보 → 도구·스킬 → 고급 설정 → 검토)에서 Registry 의 MCP
  서버·스킬, 내장 툴(Code Interpreter·Browser), Knowledge Base 를 골라 만듭니다. 만든
  harness 는 Registry 에 등록되어 곧바로 채팅에서 선택할 수 있습니다. admin 은 기존 harness 를
  ARN 을 유지한 채 수정합니다.
- **모델 백엔드** — Amazon Bedrock 또는 admin 이 등록한 **LLM 엔드포인트**(LiteLLM 프록시,
  OpenAI 호환 게이트웨이, `https` 만)의 모델을 사용합니다. API 키는 AgentCore Identity 에 보관합니다.
  엔드포인트 모델에는 Bedrock Guardrail 이 적용되지 않고, 프로세스 안에 API 키가 있으므로
  셸과 파일 쓰기를 뺀 안전 목록의 툴만 사용합니다.
- **팀 범위** — 팀에 속한 사용자가 만든 harness 는 그 팀의 실행 역할로 실행되고
  `allowedTools` 는 팀 허용 목록으로 제한됩니다.
- **실행 전 확인** — 만든 사람이 지정한 툴은 실행 직전에 멈추고, 대화 중인 본인이 채팅의
  확인 카드에서 **이번만 허용 / 이 대화에서 계속 허용 / 거부** 를 고릅니다. 최대 15분
  기다리고, 답이 없거나 오류가 나면 실행하지 않습니다. 결정은 감사 로그에 남습니다.
  Runtime 에이전트는 대상이 아닙니다.

<table>
  <tr>
    <td width="50%"><img src="images/harness-wizard-tools.png" alt="/harness 2단계 도구·스킬 — Registry 의 MCP 서버·스킬과 지식 베이스를 고릅니다"></td>
    <td width="50%"><img src="images/harness-llm-endpoint.png" alt="/harness 1단계 기본 정보 — 모델 백엔드로 LLM 엔드포인트를 고르고 모델 ID 를 적습니다"></td>
  </tr>
  <tr>
    <td align="center"><sub>2단계 도구·스킬 — Registry 의 MCP 서버·스킬과 지식 베이스를 고릅니다</sub></td>
    <td align="center"><sub>1단계 기본 정보 — 모델 백엔드로 LLM 엔드포인트를 고른 화면</sub></td>
  </tr>
</table>

## 4. 툴 — AgentCore Gateway

툴은 모두 AgentCore Gateway 의 MCP 엔드포인트로 제공되고 authorizer 는 `AWS_IAM` 입니다.

| 게이트웨이 | 타깃 | 툴 |
| --- | --- | --- |
| Lambda 툴 게이트웨이 (Terraform) | AWS Lambda + Web Search 커넥터 | 웹 검색(**AgentCore Web Search**), `fetch_url`, `current_time`, `calculate`, artifact 툴 |
| 내장 툴 게이트웨이 (boto3 스크립트) | Web Search 커넥터 + Lambda 브리지 | 웹 검색, **AgentCore Code Interpreter**, **AgentCore Browser** |
| Knowledge Base 게이트웨이 (KB 마다 하나) | Bedrock Knowledge Bases 커넥터 | 해당 KB 검색 |

- **역할별 권한** — 게이트웨이에 붙인 AgentCore Policy 가 호출자 실행 역할별로 허용 툴을
  Cedar 로 판정합니다. 플랫폼 역할은 전체, 팀 역할은 팀이 고른 툴과 공유 툴만 허용합니다.
  기본값은 `ENFORCE` 이고, `LOG_ONLY` 는 판정만 기록합니다.
- **사용자 확인** — 실행 역할만으로는 같은 에이전트를 쓰는 사람들을 구분할 수 없습니다.
  서버가 요청마다 60초 수명의 **권한 기록**(사용자, 팀, 쓸 수 있는 게이트웨이와 툴)을 DynamoDB 에 저장하고,
  게이트웨이의 사용자 확인 Lambda 가 `tools/call` 마다 대조해 기록합니다. `identity_gate_mode`
  기본값 `enforce` 는 맞지 않는 호출을 거부하고, `log_only` 는 기록만 합니다. 사용자
  토큰은 툴 계층에 전달하지 않습니다.
- **쓰기 툴과 개인 권한** — admin 이 `/org` 에서 툴마다 **쓰기**(상태를 바꾸는 툴)와 **팀
  전용**을 표시합니다. 쓰기 툴은 팀 설정에 사유가 있거나 사용자에게 승인된 개인 권한이 있어야
  쓸 수 있습니다. 사용자는 채팅의 "도구" 칩에서 권한을 요청합니다. 표시가 없는 툴은 읽기로
  취급합니다. 모의 쓰기 툴 `create_ticket`(`demo_tools`)으로 흐름을 볼 수 있습니다.
- **내장 툴** — Code Interpreter 와 Browser 는 Lambda 를 거쳐 MCP 툴로 제공하고 대화마다 별도
  세션을 사용합니다. 만든 파일(pptx·docx·pdf·이미지)은 artifact 로, 브라우저 스크린샷은
  툴 결과 안의 이미지로 채팅에 표시됩니다.

<p align="center">
  <img src="images/chat-browser-screenshot.png" alt="Browser 툴이 캡처한 스크린샷이 툴 결과 박스 안에 이미지로 표시된 응답" width="900"><br>
  <sub>Browser 툴이 캡처한 스크린샷이 툴 결과 박스 안에 이미지로 표시된 응답</sub>
</p>

## 5. 사내 문서 연결 — Amazon Bedrock Knowledge Bases

- `/knowledge` 에서 지식 베이스를 만들고 문서를 업로드하거나 S3 버킷을 동기화하면, 서버가
  관리형 Knowledge Base → S3 데이터 소스 → 전용 게이트웨이를 프로비저닝합니다. 완성된
  게이트웨이는 Harness 에 툴로 연결합니다.
- 게이트웨이는 해당 Knowledge Base 로 고정되어 다른 사용자의 지식 베이스를 조회할 수
  없습니다. 소유자만 읽고 쓰며 `shared` 로 표시하면 모두 읽습니다.

<p align="center">
  <img src="images/knowledge-detail.png" alt="Knowledge Base 상세 — 업로드한 문서와 색인 상태" width="900"><br>
  <sub>Knowledge Base 상세 — 업로드한 문서와 색인 상태</sub>
</p>

## 6. 산출물 — Artifacts (Amazon S3)

- 에이전트가 만든 문서(markdown·code·html·svg·mermaid·csv·json)와 샌드박스 파일은 채팅
  옆 패널에 렌더링됩니다. 저장은 서버가 하므로 런타임에 S3 권한을 주지 않습니다.
- 첨부한 이미지·문서는 S3 에 두고 메시지에는 참조만 남깁니다.

<table>
  <tr>
    <td width="50%"><img src="images/chat-artifact-markdown.png" alt="markdown artifact — 채팅 옆 패널의 미리보기·소스와 버전"></td>
    <td width="50%"><img src="images/chat-sandbox-files.png" alt="에이전트가 샌드박스에서 만든 파일(png·docx·xlsx·md) 카드와 패널의 이미지 미리보기"></td>
  </tr>
  <tr>
    <td align="center"><sub>markdown artifact — 채팅 옆 패널의 미리보기·소스와 버전</sub></td>
    <td align="center"><sub>에이전트가 샌드박스에서 만든 파일(png·docx·xlsx·md) 카드와 패널의 이미지 미리보기</sub></td>
  </tr>
</table>

## 7. 대화형 툴 UI — MCP Apps

- MCP Apps(SEP-1865)는 MCP 서버가 제공하는 HTML UI 를 호스트가 렌더링하는 MCP 공식
  확장입니다. 앱은 ALB 의 별도 출처에 있는 샌드박스 iframe 에서 앱마다 계산한 CSP 로
  렌더링됩니다.
- 규격을 따르는 MCP 서버면 Registry 에 등록해 에이전트에 연결할 수 있습니다. 공개 서버인
  Excalidraw 와 draw.io 로 확인했습니다([`DEPLOYMENT.md`](../DEPLOYMENT.md)).

<table>
  <tr>
    <td width="50%"><img src="images/mcp-apps-sequence.png" alt="툴 호출에서 iframe 마운트까지의 메시지 흐름"></td>
    <td width="50%"><img src="images/chat-mcp-app.png" alt="채팅 안에 렌더링된 Excalidraw 앱"></td>
  </tr>
  <tr>
    <td align="center"><sub>툴 호출에서 iframe 마운트까지의 메시지 흐름</sub></td>
    <td align="center"><sub>채팅 안에 렌더링된 Excalidraw 앱</sub></td>
  </tr>
</table>

## 8. 운영 · 에이전트 현황

admin 은 사이드바의 **운영**에서 **에이전트 현황**(`/insights`)과 **조직 관리**(`/org`)를
엽니다. 에이전트 현황은 조직 전체 메뉴(비용·모델, 팀·사용자, 구성 요소, 정책·가드레일)와
에이전트 분석 메뉴(사용량, 대화 추적, 품질 평가, 실패 분석)로 나뉩니다. 캡처의 수치는
예시 데이터입니다.

<p align="center">
  <img src="images/insights-overview.png" alt="에이전트 현황 개요 — 조직 전체·에이전트 분석 메뉴, 핵심 지표와 일별 추이" width="900"><br>
  <sub>에이전트 현황 개요 — 조직 전체·에이전트 분석 메뉴, 핵심 지표와 일별 추이</sub>
</p>

- **모델 비용** — 요청마다 토큰 사용량을 원장에 기록하고 그 시점의 토큰 가격으로 비용을
  매깁니다. 가격은 **AWS Cost Explorer** 의 실제 청구액과 대조해 보정하고, `/settings`
  에서 직접 고칠 수 있습니다.
- **AgentCore 기능별 비용** — 모델 토큰, Runtime CPU·메모리, Gateway, Memory 비용을
  구성별·에이전트별로 봅니다. Runtime 사용량은 세션(스레드) 단위까지 나눕니다.
- **안전** — **Bedrock Guardrails** 개입률과 필터별·에이전트별·사용자별 개입을 집계합니다.
  일치한 텍스트는 저장하지 않습니다.
- **품질** — **AgentCore Evaluations** 의 평가자 점수와 실패 원인·사용자 의도 클러스터를
  보고, 스레드 단위 span 은 **CloudWatch Logs Insights** 로 상세 조회합니다.
- **거버넌스** — 사용자·팀별 사용량, 게이트웨이 정책이 거부한 호출, MCP·스킬·툴의 재사용
  현황, 일일 비용 이상치 알림을 봅니다.

<p align="center">
  <img src="images/insights-cost.png" alt="비용·모델 메뉴의 구성별 비용과 에이전트별 비용 분포" width="900"><br>
  <sub>비용·모델 메뉴에서 본 구성별 비용과 에이전트별 비용</sub>
</p>

<p align="center">
  <img src="images/settings-model-prices.png" alt="/settings 모델 토큰 가격 — 모델별 1M 토큰당 입력·출력·캐시 가격, 모델 추가와 AWS 공시 가격 확인" width="900"><br>
  <sub>/settings 모델 토큰 가격 — 모델별 1M 토큰당 가격, 모델 추가와 AWS 공시 가격 확인</sub>
</p>

## 9. 운영 · 조직 관리

사용자는 Cognito 그룹 `team:<이름>` 으로 팀에 속하고, 팀마다 허용 모델·허용 툴·일일 비용
경고와 한도가 있습니다. 레코드 가시성, harness 실행 역할, 모델 선택, 게이트웨이 툴 호출이
모두 이 설정을 따릅니다.

- **팀 만들기** — `/org` 에서 팀을 만들면 서버가 Cognito 그룹 → 팀 실행 역할 → 게이트웨이
  Cedar 정책을 순서대로 만들고, 실패하면 그 단계부터 다시 시도합니다.
- **사용자** — 초대·역할·팀 배정·비활성화는 Cognito 풀에 직접 반영하고 실시간으로 조회합니다.
  Entra ID 사용자는 읽기만 합니다.
- **툴 속성과 권한 요청** — 툴마다 쓰기와 팀 전용을 켜고 끕니다. 팀의 허용 툴에 쓰기 툴을
  넣으려면 10자 이상의 사유가 필요합니다. 개인 권한 요청은 admin 이 기간을 정해 승인하거나
  반려하고, 사용자 시트에서 회수하거나 직접 부여합니다. 개인 권한으로도 실행 역할이 Cedar 로
  못 쓰는 툴은 열리지 않습니다.
- **일일 비용 한도** — 사용자 또는 팀의 오늘 사용량이 한도를 넘으면 새 요청을 429 로
  거절하고 자정에 해제합니다. 비용은 응답이 끝날 때 기록하므로 진행 중인 요청은 끝까지 실행됩니다.
- **감사 로그** — 이 페이지에서 한 작업은 감사 로그에, 콘솔에서 바꿔 어긋난 설정은
  드리프트 항목에 표시됩니다.

<table>
  <tr>
    <td width="50%"><img src="images/org-teams.png" alt="조직 관리의 모든 팀 — 팀별 구성원·허용 모델·정책 연결·30일 비용·오늘 비용과 일일 경고"></td>
    <td width="50%"><img src="images/org-team-detail.png" alt="팀 설정 — 일일 비용 경고와 한도, 허용 모델, 허용 툴"></td>
  </tr>
  <tr>
    <td align="center"><sub>조직 관리의 모든 팀 — 구성원·허용 모델·정책 연결·30일 비용·오늘 비용과 일일 경고</sub></td>
    <td align="center"><sub>팀 설정 — 일일 비용 경고와 한도, 허용 모델, 허용 툴(공유 표시)</sub></td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%"><img src="images/org-users.png" alt="조직 관리의 모든 사용자 — 역할·팀·상태와 30일 요청 수·비용, 초대"></td>
    <td width="50%"><img src="images/org-audit.png" alt="조직 관리의 감사 로그 — 운영 작업의 행위자·대상·변경 내용·결과"></td>
  </tr>
  <tr>
    <td align="center"><sub>모든 사용자 — Cognito 풀을 실시간으로 조회한 역할·팀·상태와 30일 요청 수·비용</sub></td>
    <td align="center"><sub>감사 로그 — 앱 생성·열기·공개 범위 변경·중지의 행위자·대상·변경 내용</sub></td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%"><img src="images/insights-teams.png" alt="팀·사용자 메뉴의 일별 팀 모델 비용, 팀별 비용 점유, 1인당 요청 수, 요청당 모델 비용"></td>
    <td width="50%"><img src="images/insights-policy.png" alt="정책·가드레일 메뉴의 ENFORCE 차단, LOG_ONLY 거부 판정, 허용 수와 팀·툴별 거부"></td>
  </tr>
  <tr>
    <td align="center"><sub>팀·사용자 메뉴에서 본 팀별 비용과 사용량</sub></td>
    <td align="center"><sub>정책·가드레일 메뉴에서 본 일별 정책 거부와 팀·툴별 차단</sub></td>
  </tr>
</table>

## 10. 웹 앱 호스팅 — Amazon CloudFront + S3 (선택)

`enable_app_hosting = true` 로 설정하면 `/apps` 에서 정적 웹 앱(HTML 한 장, React·Vite 빌드
결과)을 업로드해 앱별 주소로 제공합니다. 구조와 준비물은
[app-hosting.md](app-hosting.md)에 있습니다.

- 앱을 열 때마다 서버가 소유자·공개 범위(본인·팀·조직 전체)·중지 여부를 판단해 그 주소에만
  유효한 서명 쿠키를 줍니다. 조직 전체 공개는 admin 승인을 거칩니다.
- 채팅의 HTML artifact 를 **앱으로 게시**할 수 있고, 관리 시트에서 출처 대화로 이동합니다.
  같은 대화에서 다시 게시하면 이미 올린 앱의 새 버전으로 올릴 수 있습니다.
- 카드의 썸네일은 서버가 AgentCore Browser 세션으로 페이지를 열어 캡처합니다.

<p align="center">
  <img src="images/apps-gallery.png" alt="/apps — 앱 카드의 첫 화면 썸네일, 상태, 공개 범위(조직 전체·본인)" width="900"><br>
  <sub>/apps — 앱 카드의 첫 화면 썸네일, 상태, 공개 범위(조직 전체·본인)</sub>
</p>

## 11. 앱 빌더 — AgentCore Harness (선택)

`enable_app_builder = true` 로 설정하면 `/apps` 의 **대화로 만들기** 로 웹 앱을 만드는
에이전트와 대화합니다. 결과는 채팅 옆에 버전별로 나타나고 그대로 호스팅에 게시합니다. 켜는
방법과 한계는 [app-builder.md](app-builder.md)에 있습니다.

## 사용한 AWS 서비스

| 영역 | 서비스 | 이 샘플에서의 역할 |
| --- | --- | --- |
| 에이전트 | **Amazon Bedrock AgentCore Runtime** | Strands Agents SDK 로 만든 에이전트(`bap_default`)를 컨테이너로 호스팅. 세션 단위 격리 |
| | **Amazon Bedrock AgentCore Harness** | 시스템 프롬프트·모델·툴·스킬만으로 에이전트를 생성·수정 |
| | **Amazon Bedrock AgentCore Registry** | A2A 에이전트·MCP 서버·Agent Skills 레코드의 카탈로그, 하이브리드 검색, 승인 워크플로 |
| | **Amazon Bedrock AgentCore Gateway** | Lambda·내장 툴·Knowledge Base 를 MCP 엔드포인트로 노출, `AWS_IAM` 인증, REQUEST 인터셉터 |
| | **Amazon Bedrock AgentCore Policy** | 게이트웨이 툴 호출을 호출자 IAM 역할 기준 Cedar 정책으로 허용·거부. 팀 정책은 서버가 생성 |
| | **Amazon Bedrock AgentCore Memory** | Runtime 에이전트의 단기 대화 이벤트와 세션 요약 |
| | **Amazon Bedrock AgentCore Code Interpreter / Browser** | 대화별 샌드박스에서 코드 실행·파일 생성, 헤드리스 브라우징과 스크린샷 |
| | **Amazon Bedrock AgentCore Evaluations** | 레코드 단위 Batch Evaluation 과 실패 원인 분석(Insights, preview) |
| | **Amazon Bedrock AgentCore Identity** | Harness 가 쓰는 LLM 엔드포인트(LiteLLM·OpenAI 호환)의 API 키 보관 |
| | **Amazon Bedrock AgentCore Observability** | 런타임 span·vended `USAGE_LOGS` 를 CloudWatch Logs 로 전달 |
| 모델 | **Amazon Bedrock** | Anthropic Claude Sonnet 5.5 / Opus 5.5 / Haiku 5.5(global 추론 프로파일), 프롬프트 캐싱, 리즈닝 |
| | **Amazon Bedrock Guardrails** | 콘텐츠 필터와 프롬프트 공격 차단. 민감 정보·금지 주제·grounding 검사는 변수로 설정 |
| | **Amazon Bedrock Knowledge Bases** | 사용자별 관리형 지식 베이스, S3 데이터 소스 인덱싱 |
| 컴퓨팅·네트워크 | **Amazon ECS on AWS Fargate**, **Amazon ECR** | `web`·`server` 컨테이너 실행과 이미지 저장 |
| | **Elastic Load Balancing (ALB)**, **Amazon VPC**, **AWS WAF** | 공개 진입점, 프라이빗 서브넷 + NAT 게이트웨이, web ACL |
| | **Amazon CloudFront** (선택) | 앱 호스팅: 앱별 주소, 서명 쿠키, KeyValueStore 로 버전 전환 |
| | **AWS Lambda** | 게이트웨이 툴, 내장 툴 브리지, 사용자 확인 인터셉터, Harness 툴 실행 전 확인 훅 |
| 인증 | **Amazon Cognito** | User Pool 로그인, `admin` 그룹이 역할, `team:<이름>` 그룹이 팀 소속 |
| 데이터 | **Amazon DynamoDB** | 스레드·메시지, artifact 메타데이터, 사용량 원장, 팀·감사 로그, 권한 기록 (PITR·삭제 보호) |
| | **Amazon S3** | artifact·첨부·지식 문서·스킬 번들, 호스팅하는 앱의 파일 |
| 운영·비용 | **Amazon CloudWatch**, **Amazon SNS** | 지표·Logs Insights 상세 조회, 알람과 알림 |
| | **AWS Cost Explorer**, **AWS Price List API** | AgentCore 기능별 청구 비용과 모델 토큰 가격, `Platform` 태그로 스택 단위 스코핑 |
| | **AWS IAM** | 구성 요소별 최소 권한 역할. 팀 실행 역할은 서버가 permissions boundary 아래에서만 생성 |

Microsoft Entra ID(OIDC 로그인)는 선택이고, 웹 검색은 외부 API 키 없이 AgentCore Web
Search 로 합니다.
