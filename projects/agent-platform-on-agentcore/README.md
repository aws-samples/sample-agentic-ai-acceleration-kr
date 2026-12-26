# Agentic AI Platform on Amazon Bedrock AgentCore

**Amazon Bedrock AgentCore** 위에 조직용 에이전트 플랫폼을 구축하는 레퍼런스 구현입니다.
코드로 배포하는 에이전트(**AgentCore Runtime**)와 코드 없이 조합하는 에이전트
(**AgentCore Harness**)를 한 채팅 화면에서 쓰고, 에이전트·MCP 서버·스킬은
**AgentCore Registry**에서 찾고 승인합니다. 툴은 **AgentCore Gateway**로 모아
**AgentCore Policy**(Cedar)로 팀별 권한을 강제하고, 안전성·품질·비용은 팀 단위까지
측정합니다. 인프라는 Terraform 코드로 관리하고 인스톨러 TUI 로 배포합니다.

<p align="center">
  <a href="https://youtu.be/yte8TJr7obo">
    <img src="docs/images/demo-video-thumbnail.png" alt="전체 데모 영상 보기 (YouTube) — Harness 에이전트가 AgentCore Code Interpreter 로 만든 PPTX 를 채팅 옆 artifact 패널에 표시한 화면" width="900">
  </a><br>
  <sub>▶ <a href="https://youtu.be/yte8TJr7obo">전체 데모 영상 보기 (YouTube)</a></sub>
</p>

## 기능

| 기능 | 내용 |
| --- | --- |
| 두 가지 실행 경로 | 코드형은 AgentCore Runtime, 구성형은 AgentCore Harness 로 실행하고 서버가 하나의 스트림으로 정규화 |
| 에이전트 카탈로그 | AgentCore Registry 의 하이브리드 검색과 승인 워크플로 |
| 코드 없는 에이전트 조합 | Registry 의 MCP 서버·스킬, 내장 툴, Knowledge Base 를 골라 Harness 생성 |
| 툴 | AgentCore Gateway 로 Lambda 툴·Code Interpreter·Browser·웹 검색을 MCP 로 제공, AgentCore Policy 로 역할별 허용 |
| 사내 문서 연결 | Amazon Bedrock Knowledge Bases 를 게이트웨이 툴로 만들어 Harness 에 연결 |
| 산출물 | 에이전트가 만든 문서와 파일을 채팅 옆 패널에 표시 (Amazon S3) |
| 대화형 툴 UI | MCP Apps 의 HTML UI 를 샌드박스 iframe 에 렌더링 |
| 에이전트 현황 | 모델·AgentCore 기능별 비용, Guardrails 개입, AgentCore Evaluations 점수 |
| 조직 관리 | 팀별 허용 모델·툴·일일 비용 한도, 사용자 관리, 감사 로그 |
| 앱 빌더 (선택) | 대화로 웹 앱을 만들고 미리 보고 고쳐서 호스팅에 게시 (AgentCore Harness) |
| 웹 앱 호스팅 (선택) | 정적 웹 앱을 앱별 주소(CloudFront + S3)로 제공 |

기능별 설명과 화면은 **[docs/features.md](docs/features.md)** 에 있습니다.

<table>
  <tr>
    <td width="50%"><img src="docs/images/chat-runtime-tools.png" alt="Runtime 에이전트의 툴 호출과 artifact 카드"></td>
    <td width="50%"><img src="docs/images/registry-search.png" alt="Registry 하이브리드 검색"></td>
  </tr>
  <tr>
    <td align="center"><sub>채팅 — 툴 호출과 artifact</sub></td>
    <td align="center"><sub>Registry — 하이브리드 검색</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/images/harness-wizard-tools.png" alt="Harness 생성 2단계 도구·스킬"></td>
    <td width="50%"><img src="docs/images/insights-overview.png" alt="에이전트 현황 개요"></td>
  </tr>
  <tr>
    <td align="center"><sub>Harness — 도구·스킬 선택</sub></td>
    <td align="center"><sub>에이전트 현황 — 지표와 일별 추이</sub></td>
  </tr>
</table>

## 아키텍처

<p align="center">
  <img src="docs/images/architecture.png" alt="전체 구성 — ALB 에 연결된 web·server(ECS Fargate)가 AgentCore Runtime·Harness 를 호출하고, 둘 다 같은 Gateway 로 툴을 씁니다" width="900">
</p>

- `web`(Next.js)과 `server`(FastAPI)는 프라이빗 서브넷의 ECS Fargate 태스크이고, ALB 가
  `web` 만 외부에 노출합니다. 인증·권한·저장은 `server` 가 담당합니다.
- `server` 가 Registry 레코드에 따라 Runtime 또는 Harness 를 호출합니다. 두 경로 모두 같은
  AgentCore Gateway 를 각자의 실행 역할로 호출하고, AgentCore Policy 가 호출마다 허용 여부를
  판정합니다.
- 모델은 Amazon Bedrock 의 Anthropic Claude 이고 Bedrock Guardrails 를 적용합니다. 대화와
  사용량은 DynamoDB, 파일은 S3 에 둡니다.

인증·인가, 툴 호출의 사용자 확인, 알려진 한계는 **[docs/security.md](docs/security.md)**,
백엔드 내부 구조는 [`server/ARCHITECTURE.md`](server/ARCHITECTURE.md)에 있습니다.

## 저장소 구조

| 경로 | 내용 |
| --- | --- |
| `web/` | 채팅 UI 와 관리 화면 (Next.js 16, React 19) |
| `server/` | 인증·권한, 스트리밍 정규화, API (FastAPI) |
| `app-builder/` | 앱 빌더의 작업 환경 이미지와 앱 기본 코드 (React, Vite) |
| `agent-runtime/` | AgentCore Runtime 기본 에이전트와 배포 스크립트 (Strands Agents SDK) |
| `infra/` | AWS 인프라 (Terraform) |
| `installer/` | 배포 TUI (Python 3.13, Textual) |

## 배포

사전 요구사항:

- AWS 계정과 관리자 수준 자격 증명. 기본 리전은 `ap-northeast-1`(도쿄)
- Amazon Bedrock 의 Anthropic Claude 모델 접근 권한
- Terraform, AWS CLI v2, Docker·Finch·Podman 중 하나(`linux/amd64` 빌드 가능), Python 3.13, Node.js + Yarn

```bash
./install.sh                 # 배포 TUI 실행
./install.sh --dry-run       # 실행 없이 명령만 확인
```

인스톨러가 Terraform 변수를 폼으로 받아 state 백엔드, 인프라, 이미지 빌드를 순서대로
실행합니다. 접속 주소는 `terraform output alb_url` 로 확인합니다. 화면별 안내는
[`docs/installer-guide.md`](docs/installer-guide.md), 수동 절차와 추가 배포(Runtime 에이전트,
내장 툴 게이트웨이, MCP 서버)는 [`DEPLOYMENT.md`](DEPLOYMENT.md)에 있습니다.

> [!IMPORTANT]
> 실제 사용자가 쓰는 배포는 ACM 인증서(`certificate_arn`)와 도메인(`public_host`)을
> 설정합니다. 평문 HTTP(`allow_insecure_http = true`)는 신뢰하는 망의 짧은 데모에만 씁니다.

NAT 게이트웨이, ALB, WAF, Fargate 태스크는 사용하지 않아도 비용이 납니다. 쓰지 않는 동안은
`infra/scripts/park.sh down` 으로 일시 중지하고 `up` 으로 재개합니다.

## 로컬 개발

```bash
cp server/env.example server/.env    # 값 채우기 (배포 스택 값은 terraform output 에서)
./run.sh                             # backend(:8000) + frontend(:3000) + 샌드박스(:3001)
./run.sh --install                   # 의존성 설치 후 실행
```

## 정리

화면에서 만든 Harness·Knowledge Base, 내장 툴 게이트웨이, Runtime 에이전트를 먼저 지운 뒤
스택을 지웁니다. DynamoDB 테이블에 삭제 보호가 있어 두 단계로 진행합니다. 자세한 순서는
[`DEPLOYMENT.md`](DEPLOYMENT.md)의 삭제 절에 있습니다.

```bash
infra/scripts/backup.sh
cd infra/envs/standalone
terraform apply -var allow_destroy=true   # 삭제 보호 해제
terraform destroy
```

## 문서

| 문서 | 내용 |
| --- | --- |
| [`docs/features.md`](docs/features.md) | 기능별 설명과 화면, 사용한 AWS 서비스 |
| [`docs/security.md`](docs/security.md) | 채팅 요청의 흐름, 보안 설계, 알려진 한계 |
| [`DEPLOYMENT.md`](DEPLOYMENT.md) | 배포 전체 절차, 운영, 삭제 |
| [`docs/installer-guide.md`](docs/installer-guide.md) | 인스톨러 화면별 안내 |
| [`infra/README.md`](infra/README.md) | 인프라 모듈, 수동 배포, Entra ID 설정 |
| [`server/README.md`](server/README.md), [`server/ARCHITECTURE.md`](server/ARCHITECTURE.md) | 백엔드 |
| [`agent-runtime/README.md`](agent-runtime/README.md) | 에이전트 런타임 |
| [`docs/app-hosting.md`](docs/app-hosting.md) | 웹 앱 호스팅 |
| [`docs/app-builder.md`](docs/app-builder.md) | 대화로 앱을 만드는 앱 빌더 |

## License

This project is licensed under the MIT-0 License. See the [LICENSE](../../LICENSE) file.
