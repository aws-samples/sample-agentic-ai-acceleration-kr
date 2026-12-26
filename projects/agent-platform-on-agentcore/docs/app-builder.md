# 앱 빌더

대화로 업무용 웹 앱을 만드는 에이전트입니다. 말로 설명하면 코드를 작성하고, 결과를 채팅 옆에
보여 주고, 고친 뒤 [앱 호스팅](app-hosting.md)에 올립니다. 기본값은 꺼짐이고
`enable_app_builder = true` 로 켭니다.

## 구조

```
채팅 ──▶ server ──▶ AgentCore Harness (<project>_app_builder)
           │            └─ 작업 공간 /mnt/workspace/app  (세션 저장소)
           │  턴 시작: app-setup   작업 공간이 비었으면 백업에서 복원
           │  턴 끝:   dist/index.html 수집 ─▶ html artifact ─▶ 미리보기 · 앱으로 게시
           └─          app-save    커밋하고 git bundle 을 S3 로 백업
```

- **작업 환경** — `app-builder/` 의 이미지입니다. Node, React 기본 코드, 설치된 패키지, 화면 검수용
  Chromium 이 들어 있습니다. AgentCore 가 대화마다 microVM 을 따로 띄웁니다.
- **결과물** — 앱 전체를 HTML 한 파일로 빌드합니다. 그래서 기존 미리보기, 버전 기록, 게시 기능을
  그대로 씁니다. 같은 대화에서 다시 게시하면 이미 올린 앱의 새 버전으로 올릴 수 있습니다.
- **검수** — 에이전트가 `app-check` 를 실행합니다. 빌드한 뒤 미리보기와 같은 샌드박스와 보안
  정책에서 1280px, 390px 로 열어 오류, 빈 화면, 넘치는 요소를 찾습니다.
- **보존** — 세션 저장소는 14일 동안 쓰지 않거나 Harness 버전이 바뀌면 초기화됩니다. 그때는
  아티팩트 버킷의 `app-workspaces/<대화>/app.bundle` 에서 이력까지 복원합니다. 백업을 확인할 수
  없으면 턴을 시작하지 않습니다. 빈 프로젝트가 백업을 덮어쓰지 않게 하기 위해서입니다.

## 켜기

앱 호스팅이 먼저 켜져 있어야 합니다.

1. `terraform.tfvars` 에 추가하고 apply 합니다. 이미지 저장소와 실행 역할이 생깁니다.

   ```hcl
   enable_app_builder    = true
   app_builder_image_tag = "v1"
   ```

2. 이미지를 올립니다. AgentCore Harness 는 arm64 이미지만 받습니다.

   ```bash
   REPO=$(terraform -chdir=infra/envs/standalone output -raw app_builder_repository_url)
   aws ecr get-login-password --region <region> | docker login --username AWS --password-stdin "${REPO%%/*}"
   docker buildx build --platform linux/arm64 -t "$REPO:v1" --push app-builder
   ```

3. 관리자가 **앱** 화면에서 **앱 빌더 만들기** 를 누릅니다. 준비되면 레지스트리에 등록되고
   **대화로 만들기** 버튼이 나옵니다. 레지스트리가 승인을 요구하는 배포라면 승인해야 보입니다.

이미지를 바꿀 때는 새 태그로 올리고 `app_builder_image_tag` 를 바꿔 apply 한 뒤, 같은 화면에서
**앱 빌더 업데이트** 를 누릅니다. 저장소의 태그는 덮어쓸 수 없습니다.

끌 때는 에이전트 하네스 화면에서 앱 빌더를 먼저 삭제합니다. 화면에서 만든 리소스라
`terraform destroy` 가 지우지 않습니다.

## 권한과 한계

- 앱 빌더를 쓰는 사람은 에이전트에게 임의의 셸 명령을 시킬 수 있고, 명령은 실행 역할의 자격
  증명을 쓸 수 있습니다. 그래서 공용 Harness 역할 대신 전용 역할을 씁니다. 이 배포의 모델 호출,
  자기 이미지 받기, 로그만 허용하고 게이트웨이, 브라우저, 버킷, 시크릿은 허용하지 않습니다.
- 앱 빌더는 AgentCore Memory 를 쓰지 않습니다. 메모리에는 모든 사용자의 대화가 함께 들어가고 실행
  역할이 그것을 읽을 수 있어야 하기 때문입니다. 대신 서버가 요청마다 그 사람의 대화만 보냅니다.
  대화가 길면 최근 12만 자까지 보내고, 소스는 작업 공간에 그대로 있습니다.
- 셸 명령으로 모델을 직접 호출하면 플랫폼의 사용량 기록, 비용 한도, 가드레일을 거치지 않습니다.
  호출할 수 있는 모델은 이 배포에서 허용한 것뿐이지만, 비용은 AWS Budgets 로도 지켜봅니다.
- 작업 공간은 인터넷에 나갈 수 있습니다. 나갈 곳을 제한하려면 허용 목록이 있는 Network Firewall
  뒤의 서브넷을 `app_builder_subnet_ids`, `app_builder_security_group_ids` 로 지정합니다. VPC 안에서
  실행하면 보안 그룹이 허용하는 내부 주소에도 닿을 수 있습니다.
- 브라우저에서만 실행되는 정적 앱입니다. 사내 데이터와 외부 API 에 연결할 수 없습니다.
- 미리보기에는 브라우저 저장소가 없습니다. 기본 코드의 `src/storage.ts` 는 미리보기에서는 화면을
  닫을 때까지, 게시한 앱에서는 계속 값을 보관합니다.
- 코드를 고치는 즉시 화면이 바뀌지는 않습니다. 턴이 끝나면 새 버전이 나타납니다.
- 에이전트가 추가한 패키지는 설치 스크립트를 실행하지 않습니다.
- 세션 저장소는 AWS 프리뷰 기능입니다.

## 확인

```bash
python3 -m pytest app-builder/tests            # 작업 공간 준비·백업 프로그램
cd server && python3 -m pytest tests/test_app_builder_service.py
```
