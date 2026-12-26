# server (FastAPI 백엔드)

agent-platform의 백엔드입니다. 채팅/스트리밍, Agent Registry, Harness, Knowledge Base,
MCP / MCP Apps, Artifacts, Insights, 인증을 담당합니다. 전체 구성은 루트
[`README.md`](../README.md), 계층 구조는 [`ARCHITECTURE.md`](ARCHITECTURE.md) 참고.

- FastAPI + boto3, Python 3.13, 포트 8000
- Layered: `routes/`(컨트롤러) → `services/`(비즈니스 로직) →
  `repositories/`(DynamoDB) + `agents/`(AgentCore 클라이언트)
- 스트리밍(SSE)은 blocking 스트림 읽기를 워커 스레드로 넘겨 이벤트 루프를 잡지
  않습니다 (자세한 이유는 루트 README의 "스트리밍은 이벤트 루프를 잡지 않습니다").

## 사전 요구사항

- AWS 자격증명 (`aws configure` 또는 `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`)
- Bedrock 모델 접근 권한(콘솔에서 활성화). 채팅 실행은 AgentCore Runtime / Harness가
  담당하므로, 그쪽 리소스는 `infra/`로 배포하거나 기존 스택의 `terraform output`을 씁니다.

## 실행

루트의 `run.sh`가 backend·frontend·샌드박스를 함께 띄웁니다 (권장).

```bash
cd .. && ./run.sh backend    # backend만 (:8000)
```

직접 띄우려면 **`server/` 디렉터리에서** 실행합니다.

```bash
cd server
pip install -r requirements.txt
cp env.example .env          # 아래 환경 변수 채우기
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

- API: http://localhost:8000 · 문서: `/docs` · ReDoc: `/redoc`
- `uvicorn --reload`는 `.env`를 다시 읽지 않으니 env 변경 후에는 재시작합니다.

## 환경 변수

`env.example`을 복사해 채웁니다. 배포된 스택 값은
`cd infra/envs/standalone && terraform output`에서 가져옵니다.

기능은 env로 게이트됩니다 — 값이 없으면 그 기능만 꺼지고 서버는 뜹니다.

| 그룹 | 키 | 없을 때 |
| --- | --- | --- |
| 인증(Cognito) | `COGNITO_USER_POOL_ID`, `COGNITO_USER_POOL_CLIENT_ID`, `COGNITO_REGION` | 비밀번호 로그인 없음. Entra 도 없으면 인증 라우트 503. 로컬은 `AUTH_ENFORCED=false`로 우회(배포 금지) |
| 인증(Entra ID) | `OIDC_PROVIDERS_JSON`(terraform) 또는 `OIDC_ISSUER_URL`·`OIDC_CLIENT_ID`·`OIDC_REDIRECT_URIS`·`OIDC_ADMIN_GROUPS`, `USERS_TABLE` | SSO 버튼 없음. `USERS_TABLE` 없으면 Entra 사용자는 에이전트 현황에 sub 로만 보임 |
| 스레드 | `DYNAMODB_THREADS_TABLE`, `AWS_REGION` | 필수 |
| 기본 런타임 | `AGENT_RUNTIME_ARN`, 선택 `AGENT_RUNTIME_DISCOVERY_REGIONS` | 레코드가 ARN 을 안 주는 채팅의 실행 대상이 없고, 선택기에 기본 에이전트가 고정되지 않음(`is_default` 레코드 없음) |
| 모델 오버라이드 | `ALLOWED_MODELS`(쉼표 구분 inference profile id) | 스레드 오버라이드의 모델 선택이 사라지고 `model_id` 를 보낸 턴은 403. 팀 허용 목록은 이 목록을 더 좁힐 수만 있다 |
| Registry | `AGENT_REGISTRY_ID`, `AP_USE_REGISTRY`(`auto`/`true`/`false`) | Registry 페이지가 안내 표시. 채팅 바인딩·harness 조합은 배포된 AgentCore 리소스로 폴백 |
| Harness | `HARNESS_EXECUTION_ROLE_ARN`, `SKILLS_BUCKET` | harness 조합 비활성(`/api/config` 의 `harnessEnabled` false) |
| Artifacts | `ARTIFACTS_BUCKET`, `ARTIFACTS_TABLE` | 화면에만 표시(저장·공유 비활성) |
| Knowledge | `KNOWLEDGE_BUCKET`, `KNOWLEDGE_TABLE`, `KB_SERVICE_ROLE_ARN`, `KB_GATEWAY_ROLE_ARN`; 선택 `KNOWLEDGE_SOURCE_BUCKETS`, `KNOWLEDGE_PLATFORM_SOURCE_BUCKET` | 넷 중 하나라도 없으면 `/api/knowledge` 501. 소스 버킷이 없으면 업로드형 KB 만 |
| Insights | `USAGE_TABLE`(필수), `PREFS_TABLE`, `USAGE_TIMEZONE`(기본 UTC), `PLATFORM`(기본 `bap`), `COLLECTOR_ENABLED`(일별 런타임 비용 수집기, 기본 off), `USAGE_LOG_GROUP`(세션별 런타임 비용), `MODEL_COST_AIP_ENABLED`(기본 off) | `USAGE_TABLE` 없으면 Insights 501. `PREFS_TABLE` 없으면 위젯 배치·메뉴 노출 설정이 저장되지 않음 |
| 조직 관리(`/org`) | `TEAMS_TABLE`(필수), `TEAM_ROLE_BOUNDARY_ARN`(팀 생성에 필수), `POLICY_ENGINE_ID`·`MCP_GATEWAY_ARN`(Cedar 정책), `TEAM_SHARED_ACTIONS`, `TEAM_CONDITIONED_ACTIONS` | `TEAMS_TABLE` 없으면 `/api/org/*` 501 이고 팀은 없다. boundary 없으면 팀 목록·편집은 되지만 생성 501. 정책 엔진 없으면 팀은 "정책 미연결" |
| Harness 출력 | `HARNESS_OUTPUT_SWEEP`, `HARNESS_OUTPUT_ROOTS`, `HARNESS_OUTPUT_EXTENSIONS` 등 | 출력 sweep 비활성 |
| Browser 스크린샷 | `BROWSER_SCREENSHOT_BUCKET`(쉼표 구분), `BROWSER_SCREENSHOT_TOOLS`(기본 `builtin-tools___browser_screenshot`) | 버킷 미설정 시 원본 서명 링크로만 열 수 있음 |

스크린샷을 만료 후에도 복원하려면 내장 도구 게이트웨이의 인터셉터와 Lambda도 함께 업데이트합니다. 대화 세션을 식별할 수 있는 캡처는 S3 보존 기간 동안 복원됩니다. 세션 정보가 없는 기존 캡처는 원본 서명 링크가 유효한 동안 열 수 있습니다.

DynamoDB 테이블을 로컬/수동 생성: `python dynamodb_setup.py`.

## 라우트

| 라우터 | 경로 | 요약 |
| --- | --- | --- |
| `health` | `/` | 헬스 체크 |
| `config` | `/api/config` | 기능 플래그(`registryEnabled`·`harnessEnabled`·`allowedModels` 오버라이드 허용 모델). 공개 |
| `auth` | `/api/auth/*` | `config`(로그인 공급자 목록, 공개) · Cognito 로그인(`USER_PASSWORD_AUTH`)·갱신(`GetTokensFromRefreshToken`) · `session`(OIDC 로그인 직후 프로필·사용자 기록) |
| `threads` | `/threads/*` | 스레드 CRUD, 첨부 업로드, `POST /threads/{id}/runs/stream`(SSE 시작), `GET /threads/{id}/runs/stream`(진행 중 런에 재접속: 재생+라이브), `POST /threads/{id}/runs/cancel`(Stop), browser 스크린샷 |
| `registry` | `/api/registry/*` | Agent Registry 조회·검색·등록·편집·상태변경·sync, 스킬 번들 검증·업로드·버킷 관리 (쓰기 admin) |
| `harness` | `/api/harnesses/*` | 카탈로그·조회·조합(로그인), 수정(`PUT`)·삭제(admin) |
| `knowledge` | `/api/knowledge/*` | 사용자별 지식 베이스 |
| `mcp` | `/api/mcp/records/*` | 레지스트리 MCP 레코드 툴 목록·시험 호출 (admin) |
| `mcp_apps` | `/api/mcp-apps/*` | MCP Apps 릴레이 (로그인만) |
| `artifacts` | `/api/artifacts/*` | 산출물 조회·다운로드·공유·미리보기 |
| `insights` | `/api/insights/*` | 사용량·비용·평가·트레이스·토큰 가격(`rates`)·위젯 배치(`layout`). 집계(summary/telemetry/composition/users)는 admin, `me` 는 본인(또는 admin) |
| `settings` | `/api/settings/nav` | 일반 사용자에게 보일 메뉴 (읽기 로그인, 쓰기 admin) |

새 대화에서는 `POST /threads`로 먼저 스레드를 생성하고, 반환된 `thread_id`로 첨부를 업로드하거나 첫 턴을 시작합니다. 존재하지 않거나 삭제된 ID로 첨부 또는 스트리밍을 요청하면 `404`를 반환합니다.

스레드 저장은 행 리비전을 검사하고 충돌한 변경을 최신 행에 다시 적용합니다. 전체 행이 DynamoDB의 400 KiB 한도를 넘으면 서버가 원문을 `ARTIFACTS_BUCKET`의 `thread-state/`에 저장합니다. 목록은 요약을, 스레드를 열면 전체 본문을 반환합니다. 로컬에서 버킷을 구성하지 않으면 긴 메시지를 축약하고, 그래도 담을 수 없는 파일이나 메타데이터의 상태 변경에는 `413`을 반환합니다.

여러 서버 태스크를 사용할 때는 `RUNS_TABLE`을 설정하세요. 잠금 저장소에 접근할 수 없으면 턴 시작이 `503`으로 실패합니다. 실행 중 잠금 갱신에 실패하거나 유효시간이 지나면 서버가 해당 실행을 취소합니다. 각 실행의 스레드 쓰기는 같은 트랜잭션에서 잠금 소유권을 확인합니다.

이 변경을 배포할 때는 기존 대화 실행을 마치고 이전 서버 태스크의 쓰기를 중단한 뒤 새 버전의 쓰기 트래픽을 여세요. 이전 서버는 행 전체를 덮어쓸 때 리비전과 S3 원문 참조를 제거합니다.

S3 업로드 직후의 프로세스 종료 등으로 남은 원문은 운영자가 다음 명령으로 조회할 수 있습니다(`server/`에서 실행). 적용 전에는 같은 배포의 버킷·테이블인지 확인하고, 스레드 쓰기 트래픽을 중단한 뒤 진행 중인 쓰기가 끝날 때까지 기다리세요. 업로드와 참조 저장 사이에는 아직 참조 없는 후보가 존재하기 때문입니다.

```bash
python scripts/reconcile_thread_snapshots.py --bucket "$ARTIFACTS_BUCKET" --table "$DYNAMODB_THREADS_TABLE"
python scripts/reconcile_thread_snapshots.py --bucket "$ARTIFACTS_BUCKET" --table "$DYNAMODB_THREADS_TABLE" --apply
```

명령은 현재 스레드가 참조하지 않는 버전에 최초 확인 시각과 테이블 ID를 S3 태그로 기록합니다. 이후 적용 시 같은 테이블에서 처음 확인한 뒤 35일이 지난 버전만 삭제합니다. 이 기간은 DynamoDB 시점 복구용입니다. 원문이 생성된 날짜는 기준에 포함하지 않습니다. 현재 참조된 키의 모든 버전과 삭제 마커는 보존합니다. 같은 버킷을 사용하는 별도 복구 테이블이 있으면 해당 본문을 분리된 버킷에 백업한 뒤 정리하세요. 운영 역할에는 버킷의 `s3:ListBucketVersions`, 원문 버전의 `s3:GetObjectVersionTagging`, 테이블의 `dynamodb:DescribeTable`과 `dynamodb:GetItem`이 필요합니다. 적용에는 원문 버전의 `s3:PutObjectVersionTagging`과 `s3:DeleteObjectVersion`도 필요합니다.

도구 확인을 사용하는 배포에서는 기존 실행을 마치고 확인 훅 Lambda와 서버를 함께 갱신하세요. 훅은 질문에 실행 ID를 저장하며 중지는 해당 실행이 만든 질문만 거절합니다.

역할 강제는 서버에서 합니다. bearer 의 `iss` 가 Cognito 풀이면 access token 으로,
설정된 OIDC 공급자(Entra ID)면 id_token 으로 각자의 JWKS 에 검증하고, 관리자 판정은
Cognito 는 `cognito:groups` 의 `admin`, Entra 는 공급자 설정의 `admin_groups` 또는 검증된 `email`(`email_verified=true`)에 대한 `admin_emails` 설정을 사용합니다.
조회 경로는 로그인만, 생성·편집·상태변경·삭제·sync와 harness·MCP Tools는 admin을
요구합니다. 스레드는 `owner_sub`에 귀속되어 소유자만 스트리밍합니다.

서버는 검증한 발급자와 원본 `sub` 쌍을 고정 길이 플랫폼 ID(`p1-…`)로 변환합니다.
스레드 소유권과 목록 인덱스, AgentCore Memory의 actor, 지식 베이스, 호스팅 앱, 사용량 및 사용자별 한도가 이 ID를 사용합니다.
OIDC 공급자의 표시 이름이나 로그인 이메일이 바뀌어도 ID는 유지됩니다.

### 기존 계정 데이터 이관

기존 배포에서는 쓰기를 일시 중지하고 데이터를 백업한 뒤 이전 서버 태스크를 종료하세요.
이전 행의 원본 `sub`만으로 발급자를 확정할 수 없으므로 자동 연결하지 않습니다.
발급자별 로그인 기록과 감사 로그로 한 발급자가 해당 원본 ID의 모든 이전 데이터를 소유했음을 확인할 수 있다면,
다음 명령을 사용하세요. `--verified-subject`는 여러 번 지정할 수 있습니다.
서버 환경의 `DYNAMODB_THREADS_TABLE`, `KNOWLEDGE_TABLE`, `APPS_TABLE`, `TEAMS_TABLE`,
`USAGE_TABLE`, `PREFS_TABLE`, `USERS_TABLE` 이름을 전달하고 출력된 대상 테이블과 변경할 행을 검토하세요.
기본값은 읽기 전용입니다. OIDC 디렉터리 행을 옮길 때는 원래 공급자 ID를 `--provider`로 지정하세요.

```bash
cd server
python scripts/migrate_legacy_principals.py --issuer "$VERIFIED_ISSUER" --verified-subject "$RAW_SUB"
# 검토한 동일 인자에 --apply를 추가해 적용
```

이 명령은 스레드, 지식 베이스·호스팅 앱 소유자와 게시 요청자·업로더, 개인 예산과 일별 사용량,
사용자별 설정과 로그인 디렉터리 행의 키를 이전합니다. 개인별 도구 권한(`GRANT`)은 대상자·요청자·결정자의 확인된 ID를 이전하고 권한 상태와 만료 시각을 보존합니다. 기존 지식 베이스 S3 경로는 유지됩니다.
기본키를 옮길 때 삭제·생성을 하나의 트랜잭션으로 처리하며, 목적지 행이 이미 있으면 덮어쓰지 않고 실패합니다.
쓰기 재개 전 같은 명령을 읽기 전용으로 다시 실행해 미처리 행이 없는지 확인하세요.
기존 토큰의 폐기 시각은 원본 키에서도 계속 확인합니다.
아직 이전되지 않은 기존 개인 한도와 당일 사용액은 보수적으로 차단에만 반영하며, 다른 발급자의 사용자에게 기존 사용액을 노출하지 않습니다.
메모리는 새 actor에서 시작합니다.

두 발급자가 같은 원본 ID를 사용했다면 계정 전체를 이전하지 마세요. 스레드별 소유자를 확인한 후
아래 명령을 실행하고, 검토한 동일 인자에서 `--dry-run`을 빼서 적용하세요.
소유자 필드가 없는 스레드는 `--unowned`를 추가합니다. 첨부와 산출물은 스레드의 소유권을 따릅니다.
이 경우 소유권을 확인할 수 없는 자원과 과거 사용량은 원본 키에 남기고 확인된 각 계정에 별도로 예산을 설정하세요.

```bash
python scripts/backfill_thread_owner.py --table "$DYNAMODB_THREADS_TABLE" \
  --thread-id "$THREAD_ID" --issuer "$VERIFIED_ISSUER" --owner-sub "$RAW_SUB" --dry-run
```

## MCP Apps (SEP-1865)

MCP 서버가 제공하는 대화형 UI 도구를 호스트가 렌더링하는 공식 확장입니다
([SEP-1865](https://github.com/modelcontextprotocol/ext-apps/blob/main/specification/2026-01-26/apps.mdx)).

- `POST /api/mcp-apps/resources/read` — 호출에 저장한 `record_id`·`record_revision`과 `_meta.ui.resourceUri`로 HTML·CSP·권한 메타 조회
- `POST /api/mcp-apps/tools/call` — iframe 앱이 호출한 MCP 도구를 서버로 릴레이

두 엔드포인트는 **로그인만** 요구합니다(저권한). 엔드포인트는 `record_id`로만 정하고
요청 본문의 서버 설정은 받지 않습니다. 도구
`visibility`가 `["app"]`이면 에이전트 목록에서 숨기고 앱 안에서만 호출합니다(spec MUST).

## 검증

```bash
pytest tests/ -k <focused>   # focused 테스트로 검증
```

> 로컬 `.env`가 헐린 테이블/스택을 가리키면 전체 pytest가 collection에서 죽을 수
> 있습니다. 바뀐 부분만 focused 테스트로 돌리십시오.
