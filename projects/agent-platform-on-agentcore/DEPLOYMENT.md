# 배포 가이드

빈 AWS 계정에 이 플랫폼을 올리는 절차입니다. **기반 배포**만으로 로그인, Harness 에이전트,
Registry, Gateway 툴, Knowledge Base, 운영 메뉴를 사용할 수 있습니다. 코드로 만든 Runtime 에이전트,
내장 툴 게이트웨이 같은 나머지는 필요할 때 **추가 배포**로 붙입니다.

**기반 배포** (필수)

| 단계 | 무엇을 | 도구 |
| --- | --- | --- |
| [0](#0-사전-준비) | 도구·권한·모델 접근 확인 | — |
| [1](#1-계정-단위-설정-1회) | Transaction Search | AWS CLI |
| [2](#2-terraform-state-백엔드) | state 버킷·잠금 테이블 | Terraform (`infra/bootstrap`) |
| [3](#3-인프라-1차-apply) | VPC·ALB·ECS·Cognito·DynamoDB·S3·IAM·Lambda 툴 Gateway·Registry·Guardrail | Terraform (`infra/envs/standalone`) |
| [4](#4-이미지-빌드와-서비스-기동) | web/server 이미지 → ECS 기동 | Docker·Finch·Podman 또는 CodeBuild, Terraform |

**추가 배포** (선택, 서로 독립)

| 항목 | 붙는 기능 | 도구 |
| --- | --- | --- |
| [Runtime 에이전트](#runtime-에이전트와-기본-에이전트) | 코드로 만든 Strands 에이전트, **기본 에이전트** | AWS CLI, `deploy.sh` |
| [내장 툴 게이트웨이](#내장-툴-게이트웨이) | Code Interpreter, Browser, Web Search 를 Harness 툴로 | boto3 스크립트 |
| [MCP 서버 연결](#mcp-서버-연결-mcp-apps) | Runtime 에 올린 MCP 서버의 툴, MCP Apps 앱을 채팅 안에 | agentcore CLI, Terraform 변수 |
| [팀과 게이트웨이 정책](#팀과-게이트웨이-정책) | 팀별 실행 역할·허용 모델·툴, Cedar 정책으로 툴 권한 강제 | Terraform 변수 |
| [Entra ID 로그인](#microsoft-entra-id-로그인) | Microsoft 계정 로그인 | Terraform 변수 |
| [데모 사용자](#데모-사용자) | 에이전트 현황에 표시할 다중 사용자 데이터 | 스크립트 |

기반 배포는 인스톨러 TUI(`./install.sh`)로도 진행할 수 있습니다. 이 문서는 인스톨러가
하는 일을 손으로 하는 절차이기도 합니다. 화면 캡처와 함께 단계별로 따라가는 안내는
[`docs/installer-guide.md`](docs/installer-guide.md) 에 있습니다.

```bash
./install.sh              # 배포 TUI 실행
./install.sh --dry-run    # 실행 없이 조립된 명령만 확인
```

인스톨러는 진행 상태를 저장하지 않고 매번 실제 리소스를 조회합니다. 그래서 중간까지
CLI 로 진행한 환경에서도 이어서 쓸 수 있습니다. 인스톨러는 기반 배포 뒤에 `default`
Runtime 에이전트용 Memory 를 만들고 `agent-runtime/.env` 를 채우는 데까지 해 두므로,
Runtime 에이전트를 붙일 때 Memory 생성 단계를 건너뛸 수 있습니다.

---

# 기반 배포

## 0. 사전 준비

**도구**

| 도구 | 버전 | 용도 |
| --- | --- | --- |
| Terraform | ≥ 1.6 | 인프라 (Homebrew 기본 `terraform` 은 1.5.7 이므로 `hashicorp/tap/terraform` 으로 설치) |
| AWS CLI | v2 | 계정 설정 |
| Docker, Finch 또는 Podman | `linux/amd64` 빌드 가능 | 로컬 web/server 이미지 빌드 |
| Python | 3.13, boto3 및 botocore ≥ 1.43.78 | Registry·Gateway Terraform 헬퍼 |
| `bedrock-agentcore-starter-toolkit` | 최신 | `agentcore` CLI (Runtime 에이전트를 붙일 때만) |
| `curl` | — | 배포 스크립트의 Registry 등록 |

```bash
pip install bedrock-agentcore-starter-toolkit
aws sts get-caller-identity   # 배포할 계정이 맞는지 확인
```

인스톨러는 가상환경에 boto3를 설치합니다. 수동 배포는 프로젝트 루트에서 다음을 한 번 실행하고,
이후 Terraform을 실행하는 셸마다 가상환경을 활성화합니다. `registry_python_bin`을 따로 지정했다면
그 인터프리터에도 같은 SDK가 필요합니다. 기존 Registry의 삭제 명령에는 생성 시의 Python 경로가
저장되므로 기존 설정과 가상환경은 destroy까지 유지합니다.

```bash
python3.13 -m venv installer/.venv
source installer/.venv/bin/activate
python -m pip install -r installer/requirements.txt
```

**권한과 리전**

- 관리자 수준 자격 증명이 필요합니다. IAM 역할, VPC, ECS, Cognito, AgentCore 리소스를
  모두 만듭니다.
- 리전은 `ap-northeast-1`(도쿄)이 기본입니다. 이 플랫폼이 쓰는 AgentCore 기능(Harness,
  Runtime, Memory, Gateway, 내장 툴, Evaluations, Agent Registry, Web Search)이 모두 있는
  아시아 리전입니다. 서울(`ap-northeast-2`)에는 Agent Registry 와 Web Search 가 없습니다.
  다른 리전을 쓰려면 `terraform.tfvars` 의 `region`·`azs`, `backend.tf` 의 `region`, 그리고
  아래 명령의 `--region` 을 같이 바꿉니다.
- Amazon Bedrock 콘솔의 **Model access** 에서 Anthropic Claude 모델(기본값 Sonnet 5.5,
  스레드 오버라이드 선택지 `allowed_models` 의 Opus 5.5·Haiku 5.5)을 켭니다.

**계정 한도**

첫 apply 는 VPC 1개, NAT 게이트웨이 1개(`azs` 의 첫 AZ), Elastic IP 1개를 만듭니다. 여러 프로젝트가
같이 쓰는 계정이면 이 셋이 이미 한도에 차 있어서, apply 가 몇 분씩 진행한 뒤
`VpcLimitExceeded`·`AddressLimitExceeded`·`NatGatewayLimitExceeded` 로 멈출 수 있습니다. 인스톨러는
`계정 한도 점검` 단계에서 이를 미리 확인하고, 수동으로 할 때는 아래로 확인합니다.

```bash
R=<region>
aws ec2 describe-vpcs --region $R --query 'length(Vpcs)'                       # VPC 한도 기본 5
aws ec2 describe-account-attributes --region $R --attribute-names vpc-max-elastic-ips \
  --query 'AccountAttributes[0].AttributeValues[0].AttributeValue'             # EIP 한도
aws ec2 describe-addresses --region $R --query 'length(Addresses)'             # 사용 중인 EIP
# AZ 별 NAT 게이트웨이 수 (AZ 당 기본 5)
for s in $(aws ec2 describe-nat-gateways --region $R --filter Name=state,Values=pending,available \
    --query 'NatGateways[].SubnetId' --output text); do
  aws ec2 describe-subnets --region $R --subnet-ids $s --query 'Subnets[0].AvailabilityZone' --output text
done | sort | uniq -c
```

NAT 가 찬 AZ 가 있으면 `azs` 에서 여유 있는 AZ 를 첫째로 둡니다. EIP 한도 증설은 Service Quotas 가
승인으로 바뀐 뒤에도 EC2 가 이전 값을 한동안 강제하므로, 위 `vpc-max-elastic-ips` 값으로 반영을
확인합니다. `azs` 는 첫 apply 전에 정합니다. 배포 뒤에 바꾸면 서브넷이 교체되는데, ALB 의 네트워크
인터페이스가 옛 서브넷에 남아 삭제가 20분 대기 뒤 `DependencyViolation` 으로 실패합니다(복구:
새 AZ 에 임시 서브넷을 만들어 `aws elbv2 set-subnets` 로 ALB 를 옮긴 뒤 다시 apply).

**비용**

ALB, NAT 게이트웨이, Fargate 태스크 2개는 사용량과 관계없이 시간당 요금이 붙습니다.
쓰지 않는 동안 줄이는 방법은 [운영](#운영)의 park 를 참고합니다.

---

## 1. 계정 단위 설정 (1회)

### Transaction Search

에이전트 현황의 대화 추적은 CloudWatch Logs 에서 스팬을 읽습니다. AgentCore 는
Transaction Search 를 켜기 전까지 에이전트·게이트웨이 스팬을 내보내지 않으므로, 이
설정이 없으면 Trace 패널이 계속 비어 있습니다.

CLI 로 켤 때는 X-Ray 가 스팬을 CloudWatch Logs 에 쓸 수 있도록 로그 리소스 정책을 먼저
둡니다. 이 정책 없이 목적지를 바꾸면 `AccessDeniedException: XRay does not have permission to
call PutLogEvents on the aws/spans Log Group` 이 납니다. 콘솔에서 켤 때는 콘솔이 이 정책을 대신
만들어 줍니다.

```bash
REGION=ap-northeast-1
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)

# 1) 로그 리소스 정책. 변수는 ${ACCOUNT} 처럼 중괄호로 씁니다. zsh 는 $ACCOUNT:log-group 의
#    ":l" 을 소문자 변환 수식어로 읽어 ARN 이 "...og-group:aws/spans" 로 깨지고, 그 정책으로는
#    2) 가 "XRay does not have permission to call PutLogEvents" 로 거부됩니다 (bash 에서는 안 남).
aws logs put-resource-policy --region "${REGION}" --policy-name TransactionSearchXRayAccess \
  --policy-document "{\"Version\":\"2012-10-17\",\"Statement\":[{\"Sid\":\"TransactionSearchXRayAccess\",
    \"Effect\":\"Allow\",\"Principal\":{\"Service\":\"xray.amazonaws.com\"},\"Action\":\"logs:PutLogEvents\",
    \"Resource\":[\"arn:aws:logs:${REGION}:${ACCOUNT}:log-group:aws/spans:*\",
                 \"arn:aws:logs:${REGION}:${ACCOUNT}:log-group:/aws/application-signals/data:*\"],
    \"Condition\":{\"ArnLike\":{\"aws:SourceArn\":\"arn:aws:xray:${REGION}:${ACCOUNT}:*\"},
                  \"StringEquals\":{\"aws:SourceAccount\":\"${ACCOUNT}\"}}}]}"
sleep 10   # 정책 전파 전에 2) 를 실행하면 같은 권한 오류가 납니다

# 2) 스팬 목적지와 샘플링 비율
aws xray update-trace-segment-destination --destination CloudWatchLogs --region "${REGION}"
aws xray update-indexing-rule --name Default --region "${REGION}" \
  --rule '{"Probabilistic":{"DesiredSamplingPercentage":10}}'

aws xray get-trace-segment-destination --region "${REGION}"   # Destination: CloudWatchLogs, Status: ACTIVE 확인.
                                                                # Destination 이 XRay 면 기본값(꺼진 상태). ACTIVE 까지 5분 안팎
```

설정은 계정·리전 단위입니다. 스택을 올릴 리전에서 켜야 하고, 수집된 스팬 수만큼 과금됩니다.
샘플링 비율은 비용에 맞춰 정합니다.

---

## 2. Terraform state 백엔드

state 를 담을 S3 버킷(`<project>-tfstate-<account-id>`)과 잠금 테이블
(`<project>-tflock`)을 만듭니다. 환경마다 한 번만 합니다.

```bash
cd infra/bootstrap
terraform init
terraform apply -var project=bap
```

> `bootstrap` 은 로컬 state 를 씁니다. 같은 디렉터리에서 `-var project=` 값만 바꿔 다시
> apply 하면 Terraform 은 기존 버킷과 테이블을 지우고 새로 만들려고 합니다. 두 번째
> 프로젝트용 백엔드는 workspace 로 분리합니다.
>
> ```bash
> terraform workspace new <project> && terraform apply -var project=<project>
> ```

이어서 환경 디렉터리에 backend 설정을 넣습니다. 버킷 이름에 계정 ID 가 들어가므로 이
파일은 git 에 올라가지 않습니다(`.gitignore`).

```bash
cd ../envs/standalone
cp backend.hcl.example backend.hcl    # <account-id> 를 실제 값으로
terraform init -backend-config=backend.hcl
```

---

## 3. 인프라 1차 apply

### tfvars 작성

```bash
test -e terraform.tfvars || install -m 600 terraform.tfvars.example terraform.tfvars
```

새 배포용 예제의 `bucket_suffix = "-<account-id>"`는 그대로 사용합니다. Terraform이 현재
AWS 계정 ID를 넣어 S3 버킷 이름을 만듭니다. 기존 배포의 설정을 복원할 때는 원래 접미사를
사용하세요. 기존 이름에 접미사가 없었다면 빈 문자열(`""`)입니다. 인스톨러에서는 설정의
Required 탭에서 **새 스택에 계정 ID 접미사 사용**을 눌러 같은 값을 채울 수 있습니다.

Cognito 초기 사용자 두 명의 값을 입력합니다. `admin_email` 은 `admin` 그룹(운영·
Settings·레지스트리 승인 권한), `user_email` 은 일반 사용자로 만들어집니다. 비밀번호는
Cognito 정책상 대문자·소문자·숫자를 포함해 8자 이상이어야 합니다.

```hcl
admin_email    = "admin@example.com"
admin_password = "<choose-a-password>"
user_email     = "user@example.com"
user_password  = "<choose-a-password>"
```

자주 바꾸는 선택 값입니다. 전체 목록과 설명은 `terraform.tfvars.example` 과
`variables.tf` 에 있습니다.

| 변수 | 기본값 | 설명 |
| --- | --- | --- |
| `project` | `bap` | 모든 리소스 이름의 접두사 |
| `region` / `azs` | `ap-northeast-1` / `1a`·`1c` | 배포 리전과 가용 영역 2개 |
| `bedrock_model_id` | `global.anthropic.claude-sonnet-5-5` | 서버가 쓰는 기본 모델 |
| `web_search_backend` | `agentcore` | Gateway 웹 검색: `agentcore`(AgentCore Web Search, API 키 불필요) / `none`. us-east-1·eu-west-1·ap-northeast-1 밖이면 `none` |
| `registry_auto_approval` | `false` | 기본은 레지스트리 레코드가 DRAFT → 관리자 승인을 거침. `true` 로 두면 등록 즉시 승인 |
| `alb_ingress_cidrs` | 없음(필수) | ALB 에 들어올 수 있는 대역. 사내·VPN 대역을 적습니다. 인터넷 전체는 `["0.0.0.0/0"]` 을 직접 써야 합니다 |
| `certificate_arn` + `public_host` | `""` | ALB 에서 TLS 종료. 비우면 plan 이 거절됩니다 |
| `allow_insecure_http` | `false` | 인증서 없이 평문 HTTP 로 배포. 신뢰하는 망의 짧은 데모 전용 |
| `enable_waf` | `true` | ALB 앞의 WAF(IP 당 요청 한도, IP 평판 목록, 알려진 악성 입력). 월 과금이 있어 데모는 `false` |
| `guardrail_pii_block` / `guardrail_pii_mask` / `guardrail_pii_patterns` | 비어 있음 | 민감 정보: 차단(질문·답변 모두 거절), 마스킹(Harness 에이전트의 답변에서만 가림. Runtime 에이전트는 비동기 Guardrail 이라 마스킹되지 않음), 사용자 정의 패턴(차단) |
| `guardrail_grounding_threshold` | `0` (꺼짐) | 지식 베이스를 쓴 답변을 검색된 문서와 대조. 근거 점수가 이 값(예: `0.7`)보다 낮으면 답변 아래에 주의 문구. 답변을 막지는 않고, 검사마다 Guardrail 호출 비용이 듭니다 등급은 `guardrail_tier` 를 따르며, 프로바이더가 이 정책의 등급을 아직 받지 않아 apply 중 `registry_python_bin` 의 Python(botocore 필요)이 API 로 지정합니다 |
| `guardrail_denied_topics` | 비어 있음 | 금지 주제. 이름(영문) = 정의(한국어 가능) |
| `alert_email` | `""` | CloudWatch 알람 SNS 구독 주소 |
| `bucket_suffix` | `""` | 새 배포용 예제는 `-<account-id>`를 사용. 기존 값 변경 시 버킷 교체 |
| `enable_agent_registry` | `true` | 조직 SCP 가 Registry API 를 막는 경우 `false` |
| `guardrail_tier` | `STANDARD` | Guardrail 등급. `CLASSIC` 은 영어·프랑스어·스페인어만 판정해 한국어 입력은 걸러지지 않습니다. `STANDARD` 는 같은 지역권(us/eu/apac) 안의 리전으로 평가를 보냅니다 |

> **HTTPS 가 기본입니다.** `certificate_arn` 없이 plan 하면 "평문 HTTP 가 됩니다"라는 오류로
> 멈춥니다. 인증서를 넣거나, 데모라면 `allow_insecure_http = true` 를 적습니다. 평문 HTTP 에서도
> 대부분의 기능은 동작하지만 Entra ID 로그인은 HTTPS 가 전제입니다.
>
> **기존 배포를 올릴 때**: `terraform.tfvars` 에 `alb_ingress_cidrs` 가 없으면 plan 이 멈춥니다.
> 지금처럼 전체 공개로 두려면 `alb_ingress_cidrs = ["0.0.0.0/0"]` 을 적습니다. WAF 는 다음
> apply 에서 새로 붙으므로, 한 NAT 주소 뒤의 사무실이라면 `waf_rate_limit`(기본 5분에 2,000건)을
> 인원에 맞게 올리거나 `enable_waf = false` 로 둡니다.
>
> **툴 실행 전 확인**(Harness 조합 화면의 "실행 전 확인 툴")은 따로 켤 것이 없습니다. apply 가
> DynamoDB 테이블 `<project>-tool-approvals` 와 Lambda `<project>-tool-approval-hook` 을 만들고
> 서버에 연결합니다. 툴을 지정한 harness 가 없으면 둘 다 호출되지 않아 비용이 없습니다. 기존
> 팀의 실행 역할에는 서버가 다음 기동 때 훅 호출 권한을 더합니다.

### apply

ECR 리포지토리를 이 apply 가 만들기 때문에 아직 올릴 이미지가 없습니다. 서비스 태스크를
0 으로 두고 인프라만 먼저 올립니다.

```bash
terraform apply -var desired_count=0
```

> **빈 계정에서는 `cost_allocation_tags` 모듈이 실패할 수 있습니다.** Billing 은 태그
> 키가 청구된 사용량에서 관측된 뒤(최대 24시간)에야 활성화를 받아 줍니다. 이 경우
> `-var activate_cost_allocation_tags=false` 를 붙여 진행하고, 플랫폼을 하루 정도 쓴 뒤
> 기본값으로 다시 apply 합니다. 이 태그가 없는 동안에는 에이전트 현황의 에이전트별 청구
> 비용만 `집계 중` 으로 남습니다.

---

## 4. 이미지 빌드와 서비스 기동

인스톨러는 Docker, Finch, Podman 순서로 설치된 CLI를 찾아 ECR 로그인·빌드·푸시에
사용합니다. 직접 선택하려면 `CONTAINER_CLI=finch ./install.sh`처럼 실행합니다.
수동 빌드에서는 아래 `CONTAINER_CLI`를 사용할 CLI로 설정합니다.

```bash
cd ../../..   # 프로젝트 루트
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
REGION=ap-northeast-1
PROJECT=bap
ECR=$ACCOUNT_ID.dkr.ecr.$REGION.amazonaws.com

(
set -eo pipefail
CONTAINER_CLI=${CONTAINER_CLI:-docker}
aws ecr get-login-password --region "$REGION" \
  | "$CONTAINER_CLI" login --username AWS --password-stdin "$ECR"

for component in server web; do
  image="$ECR/$PROJECT/$component:latest"
  "$CONTAINER_CLI" build --platform linux/amd64 -t "$image" "./$component"
  if [ "$CONTAINER_CLI" = finch ]; then
    finch push --platform linux/amd64 "$image"
  else
    "$CONTAINER_CLI" push "$image"
  fi
done
)
```

`--platform linux/amd64` 는 빼면 안 됩니다. Fargate 태스크가 x86_64 로 뜨므로 Apple
Silicon 에서 기본값으로 빌드한 arm64 이미지는 크래시 루프에 빠집니다.

### Apple Silicon에서 QEMU 빌드가 실패할 때

`yarn build`에서 `qemu: uncaught target signal 11` 또는 종료 코드 139가 발생하면
네이티브 x86_64 CodeBuild에서 같은 커밋의 server와 web을 빌드할 수 있습니다.

1. 1차 apply로 ECR 리포지토리 두 개가 생성된 리전에 CodeBuild 프로젝트를 만듭니다.
   소스는 배포할 GitHub 저장소, 환경은 **EC2 · Linux x86_64 · Ubuntu standard:7.0**,
   컴퓨팅은 **Medium**, Docker용 **Privileged** 모드, 출력 아티팩트는 **없음**을 선택합니다.
2. Buildspec 경로를 `projects/agent-platform-on-agentcore/installer/buildspec-images.yml`로
   지정합니다. Terraform의 `project`가 `bap` 이외의 값이면 CodeBuild 환경 변수 `PROJECT`에
   같은 값을 넣습니다. 서비스 역할에는 빌드 로그 그룹의 `logs:CreateLogStream`과
   `logs:PutLogEvents`가 필요합니다. 그룹을 미리 만들지 않았다면 `logs:CreateLogGroup`도
   허용합니다. ECR에는 `ecr:GetAuthorizationToken`과
   두 리포지토리에 대한 `ecr:BatchCheckLayerAvailability`, `ecr:InitiateLayerUpload`,
   `ecr:UploadLayerPart`, `ecr:CompleteLayerUpload`, `ecr:PutImage` 권한이 필요합니다.
3. 저장소에 푸시된 배포 커밋으로 시작합니다. CodeBuild가 `SUCCEEDED`이면 로그 끝에 출력된
   `server_image`와 `web_image` 두 줄을 `terraform.tfvars`에 넣고 아래 2차 apply를
   실행합니다. 인스톨러에서는 설정 화면에 두 URI를 저장한 뒤 대시보드에서 `r`로
   새로 고치고 2차 apply를 실행합니다.

```bash
REGION=ap-northeast-1     # ECR과 CodeBuild 프로젝트를 만든 리전
BUILD_PROJECT=bap-images  # 위에서 만든 CodeBuild 프로젝트 이름
BUILD_ID=$(aws codebuild start-build --region "$REGION" --project-name "$BUILD_PROJECT" \
  --source-version "$(git rev-parse HEAD)" --query build.id --output text)
aws codebuild batch-get-builds --region "$REGION" --ids "$BUILD_ID" \
  --query 'builds[0].[buildStatus,currentPhase]' --output text
```

마지막 명령을 다시 실행해 `SUCCEEDED`를 확인합니다. 새 역할로 시작한 빌드가 `QUEUED`
단계에서 `logs:CreateLogStream` 권한 오류로 끝나면, 해당 로그 그룹에 대한 권한을 확인하고
IAM 변경이 전파된 뒤 `start-build`부터 다시 실행합니다.

### 2차 apply

로컬 빌드는 아래와 같이 `terraform.tfvars`에 이미지 URI를 넣습니다.
CodeBuild를 사용했다면 로그에 출력된 커밋 태그를 사용합니다.

```hcl
server_image = "<account-id>.dkr.ecr.ap-northeast-1.amazonaws.com/bap/server:latest"
web_image    = "<account-id>.dkr.ecr.ap-northeast-1.amazonaws.com/bap/web:latest"
```

```bash
cd infra/envs/standalone
terraform apply
terraform output alb_url
```

ALB 타깃이 healthy 가 되면(보통 2~3분) `alb_url` 로 접속해 3단계의 계정으로 로그인합니다.
여기까지가 기반 배포입니다.

---

## 기반 배포 확인

| 확인 | 방법 | 기대 결과 |
| --- | --- | --- |
| 웹 | `terraform output alb_url` 접속 | 로그인 화면 |
| 서버 | `curl $(terraform output -raw alb_url)/api/auth/config` | JSON 응답 |
| Harness | Harness 화면에서 에이전트를 만들고 채팅 | 스트리밍 응답, 툴 호출 카드 |
| Registry | Registry 화면 | 방금 만든 Harness 레코드 |
| 에이전트 현황 | 관리자로 로그인 → 운영 → 에이전트 현황 | 턴 수·토큰·비용, Trace 드릴다운 |
| 사용자 확인 | 툴을 쓰는 턴을 한 번 돌린 뒤 `identity_gate_log_group` 로그 | 그 사용자의 `sub` 와 `decision: allow` |

문제가 생기면 먼저 서버 로그를 봅니다.

```bash
aws logs tail /ecs/bap/server --follow --region ap-northeast-1
```

Runtime 에이전트가 없는 동안에는 선택기 맨 위에 고정되는 **기본 에이전트**가 없어 새 채팅은
에이전트를 골라 시작합니다. 기본 에이전트는 `agent_runtime_arn` 이 가리키는 Runtime 의
Registry 레코드이기 때문입니다.

---

# 추가 배포

아래 항목은 서로 독립이라 필요한 것만 골라 붙입니다.

## Runtime 에이전트와 기본 에이전트

`agent-runtime/` 의 Strands 에이전트를 AgentCore Runtime 에 코드로 배포합니다. 이 런타임을
가리키는 Registry 레코드가 **기본 에이전트**가 되어 채팅 선택기 맨 위에 고정되고, 에이전트를
고르지 않은 새 채팅은 여기로 갑니다. 스레드 오버라이드로 이 대화만 다른 모델로 돌릴 수
있습니다.

배포되는 에이전트는 `default` 하나(`bap_default`)입니다. Gateway 툴(AgentCore Web Search,
`fetch_url` 등)과 artifact 툴을 쓰는 단일 Strands 에이전트입니다.

### 1) Memory 생성

런타임은 AgentCore Memory 에서 대화와 세션 요약을 복원합니다. Terraform provider 에 대응
리소스가 없어 CLI 로 만듭니다. 인스톨러를 썼다면 이미 있으므로 건너뜁니다.

```bash
aws bedrock-agentcore-control create-memory \
  --name bap_conversations_default \
  --event-expiry-duration 365 \
  --memory-strategies '[{"summaryMemoryStrategy":{"name":"session_summary","namespaces":["/summaries/{actorId}/{sessionId}"]}}]' \
  --region ap-northeast-1
```

`--event-expiry-duration` 을 빼면 기본값 30일이 적용되어 대화가 조용히 만료됩니다.
`ACTIVE` 가 될 때까지 1~2분 걸립니다.

### 2) 배포

```bash
cd agent-runtime
cp -n .env.example .env

cd ../infra/envs/standalone
export GUARDRAIL_ID=$(terraform output -raw guardrail_id)
export GUARDRAIL_VERSION=$(terraform output -raw guardrail_version)
export EXECUTION_ROLE=$(terraform output -raw agent_runtime_role_arn)   # Gateway 호출 권한이 있는 역할
export PLATFORM_API_URL=$(terraform output -raw alb_url)   # Registry 자동 등록용
export PLATFORM_ADMIN_USERNAME=admin@example.com           # 3단계의 admin 계정
export PLATFORM_ADMIN_PASSWORD='<admin-password>'
cd ../../../agent-runtime

MEMORY_ID=$(aws bedrock-agentcore-control list-memories --region ap-northeast-1 \
  --query "memories[?starts_with(id, 'bap_conversations_default-')].id" --output text)

AGENT_MODULE=default MEMORY_ID=$MEMORY_ID LONG_TERM_RECALL=true ./scripts/deploy.sh
```

`deploy.sh` 한 번이 configure → launch → READY 대기 → 비용 태그 → Registry 등록까지 합니다.
수 분이 걸립니다(컨테이너는 CodeBuild 에서 ARM64 로 빌드됩니다). `MCP_GATEWAY_URL` 은
비워 두면 `terraform output mcp_gateway_url` 에서 채웁니다. 인라인 변수는 `.env` 보다
우선합니다. `EXECUTION_ROLE` 을 비우면 `agentcore configure` 가 역할을 새로 만드는데, 그
역할에는 Gateway 호출 권한이 없어 툴 로딩이 403 으로 실패합니다. 인스톨러를 썼다면 이
값들은 이미 `agent-runtime/.env` 에 들어 있습니다.

`PLATFORM_*` 세 값이 없으면 배포는 그대로 되고 Registry 등록만 건너뜁니다. 그때는
웹의 Registry 화면에서 **Sync deployed** 로 등록합니다.

### 3) 기본 에이전트 연결

`bap_default` 의 ARN 을 tfvars 에 넣고 apply 하면 그 ARN 을 가리키는 레코드가 기본
에이전트로 선택기 맨 위에 고정됩니다. 이미지 재빌드는 필요 없습니다.

```bash
aws bedrock-agentcore-control list-agent-runtimes --region ap-northeast-1 \
  --query "agentRuntimes[?agentRuntimeName=='bap_default'].agentRuntimeArn" --output text
```

```hcl
agent_runtime_arn = "arn:aws:bedrock-agentcore:ap-northeast-1:<account-id>:runtime/bap_default-XXXXXXXXXX"
```

```bash
cd ../infra/envs/standalone && terraform apply
```

스레드 오버라이드에서 고를 수 있는 모델은 `allowed_models` 로 정합니다. Runtime·Harness 를
가리지 않는 전역 상한이고, 아래 팀 설정의 허용 모델은 이 안에서만 좁힙니다. 비워 두면
모델 오버라이드가 숨겨집니다.

### 직접 만든 에이전트 추가

`agent-runtime/agents/` 에 모듈을 추가하고 `AGENT_MODULE=<module> ./scripts/deploy.sh` 로
배포하면 `bap_<module>` 이라는 별도 Runtime 으로 올라갑니다. 세션 요약 회상을 쓰려면
`bap_conversations_<module>` 이름으로 Memory 를 하나 더 만들어 그 ID 를 넘깁니다. 방법은
[`agent-runtime/README.md`](agent-runtime/README.md) 에 있습니다.

### 콜드 스타트 줄이기

Runtime 마이크로VM 을 EventBridge Scheduler 로 5분마다 깨워 첫 응답 지연을 줄입니다.
`agent-runtime/scripts/keepwarm.sh` 의 런타임 ID 를 배포한 값으로 바꾼 뒤 실행합니다.

```bash
./agent-runtime/scripts/keepwarm.sh up
```

## 내장 툴 게이트웨이

AgentCore 내장 툴(Code Interpreter, Browser, Web Search)을 하나의 MCP Gateway 로 묶습니다.
Code Interpreter 와 Browser 는 Gateway 타깃 타입이 없어 Lambda 로 중계하므로 Terraform
대신 멱등한 boto3 스크립트로 올립니다.

```bash
cd infra/builtin_tools_gateway
./deploy.py up        # 생성 또는 갱신
./deploy.py test      # 목록 조회 및 권한 기록 없는 직접 호출의 거부 확인. 허용 호출은 플랫폼 대화에서 확인합니다.
```

내장 게이트웨이의 기본 모드는 `enforce`입니다. 인자 없는 `up`은 기존 사용자 지정 권한 기록 테이블을 유지하고 새 배포에서는 `<project>-turn-passes`를 사용합니다. 다른 모드는 배포할 때 명시합니다.

```bash
./deploy.py up --identity-gate-mode enforce \
               --pass-table "$(terraform -chdir=../envs/standalone output -raw identity_gate_table_name)"
```

출력된 `gateway_arn` 을 Harness 화면에서 툴로 붙이면 harness 가 코드 실행·브라우저를 씁니다.
사용자마다 샌드박스 세션이 분리되는 방식은 [README](infra/builtin_tools_gateway/README.md)
에 있습니다.

## MCP 서버 연결 (MCP Apps)

플랫폼은 [MCP Apps](https://github.com/modelcontextprotocol/ext-apps) 규격의 호스트입니다. 툴에
`ui://` 리소스를 붙인 MCP 서버라면 어떤 것이든, 그 툴이 불릴 때 채팅 안에 앱이 렌더링됩니다
(서버가 리소스를 릴레이하고 웹이 샌드박스 iframe 에 띄웁니다). 저장소에 예제 서버는 없습니다.
공개된 MCP Apps 서버를 붙여 확인합니다.

### 공개 서버 붙이기

인증 없이 열려 있는 streamable-http 서버는 두 단계면 됩니다.

1. 웹의 Registry 화면 → 등록 → 유형 **MCP**, 원격 URL 에 서버 주소를 넣습니다.
2. Agent Harness 화면에서 에이전트를 만들 때 그 MCP 레코드를 고릅니다.

| 서버 | 원격 URL | 앱을 띄우는 툴 |
|---|---|---|
| Excalidraw | `https://mcp.excalidraw.com/mcp` | `create_view` |
| draw.io | `https://mcp.draw.io/mcp` | `create_diagram`, `create_semantic_diagram` |

채팅에서 그 에이전트를 고르고 "Excalidraw 로 그려줘" 처럼 물으면 그림이 답변 안에 나타납니다.
두 서버로 확인한 것(2026-12-06): 앱 렌더링, 한 대화에 앱 여러 개, 앱이 부르는 앱 전용 툴,
앱이 CSP 로 요청한 외부 도메인과 클립보드 권한, 앱이 보낸 모델 컨텍스트, 대화를 다시 열었을 때
앱 복원.

대화를 다시 열면 앱도 다시 뜹니다. 저장된 툴 결과가 있으면 그것으로 그리고, 결과가 없거나
harness 가 큰 결과를 요약문으로 바꿔 둔 경우에는 같은 툴을 같은 인자로 한 번 더 부릅니다. 그래서
앱을 띄우는 툴은 다시 불려도 괜찮은 것(그리기·조회)이어야 합니다.

### 직접 만든 서버 붙이기 (AgentCore Runtime)

SigV4 가 필요한 Runtime 위의 서버는 Harness 가 직접 부를 수 없어 Gateway 타깃으로 붙입니다.

**1) Runtime 에 배포**

```bash
agentcore configure --entrypoint server.py --name my_server \
  --requirements-file requirements.txt --region <region> --ecr auto -p MCP
agentcore launch
```

계약: streamable-http `/mcp`, `stateless_http=True`, `0.0.0.0:8000`, ARM64.

**2) Gateway 타깃으로 연결**

Runtime ARN 을 tfvars 에 넣고 apply 하면 `<project>-gateway` 에 타깃(mcpServer, Gateway 역할
SigV4)이 생깁니다. 기본 에이전트와 Harness 는 이 Gateway 를 통해 툴을 부릅니다.

```hcl
runtime_mcp_servers = {
  "my-server" = "arn:aws:bedrock-agentcore:<region>:<account-id>:runtime/my_server-XXXXXXXXXX"
}
```

```bash
cd infra/envs/standalone && terraform apply
terraform output runtime_mcp_endpoints   # 3단계에서 쓸 URL
```

타깃은 Gateway 가 생성 시점에 동기화한 툴 목록으로 `tools/list` 에 답합니다(`runtime_mcp_listing_mode =
"DEFAULT"`). MCP 서버를 새 툴과 함께 다시 배포했다면 한 번 동기화합니다.

```bash
python3 infra/modules/mcp_gateway/scripts/gateway_target.py sync \
  --gateway-id $(terraform -chdir=infra/envs/standalone output -raw mcp_gateway_id) \
  --name my-server --region <region>
```

`DYNAMIC` 은 매 `tools/list` 를 서버에 전달하므로 재동기화가 필요 없지만, 에이전트 세션마다 MCP 서버의
microVM 콜드 스타트를 기다리게 됩니다(동시 50 세션에서 툴 로딩 p50 8.8초, 동기화 목록은 0.47초).

**3) Registry 에 MCP 레코드로 등록**

웹의 Registry 화면 → 등록 → 유형 **MCP** 로, 원격 URL 에 위 출력의 값을 넣습니다. 서버는 이
URL 로 앱 리소스(`ui://`)를 읽어 채팅에 띄웁니다. `Sync deployed` 는 MCP 프로토콜 Runtime 을
에이전트로 등록하지 않으므로 이 단계는 직접 합니다.

## 팀과 게이트웨이 정책

조직 안에서 여러 팀이 에이전트를 나눠 쓰려면 팀을 1급 개념으로 둡니다. 팀은 Terraform
변수가 아니라 웹의 **조직 관리 화면(`/org`, admin)** 에서 만듭니다. 팀을 만들면 서버가
Cognito 그룹 `team:<name>` → 팀 Harness 실행 역할(IAM, 경로 `/<project>/teams/`, Harness
permissions boundary 부착) → 게이트웨이 Cedar 정책을 순서대로 만들고, 실패한 단계는 행에
남겨 그 단계부터 다시 시도합니다. 서버의 IAM 권한은 이 경로와 boundary 조건으로 묶여 있어
서버가 자기보다 넓은 역할을 만들 수 없습니다.

게이트웨이 정책 엔진은 기본으로 켜집니다(`enable_gateway_policy = false` 로 끕니다). 엔진은 `hashicorp/time` provider 를 쓰므로 기존
체크아웃에서는 `terraform init` 을 한 번 다시 합니다.

```hcl
policy_mode           = "ENFORCE"   # 허용 정책이 없는 호출은 거부
```

```bash
cd infra/envs/standalone && terraform init && terraform apply
```

apply 뒤 `/org` 에서 팀을 만들면 달라지는 것:

- **팀 설정.** 팀 상세에서 팀별 허용 모델·허용 툴 패턴·일일 비용 경고를 둡니다.
  허용 모델은 `allowed_models` 안에서만 좁혀지고, 비관리자의 Harness 조합에서 요청한
  툴은 팀 목록이 이깁니다. 팀에 속한 사용자가 만든 Harness 는 그 팀의 실행 역할로 돕니다.
- **사용자 관리.** 사용자 탭에서 초대·역할·팀 배정·비활성화를 Cognito 풀에 직접 쓰고,
  구성원은 풀을 라이브로 읽습니다(콘솔에서 바꾼 것이 그대로 보임). 이 페이지에서 한 행위는
  감사 로그 탭에, 콘솔에서 바꿔 어긋난 것은 드리프트 띠로 봅니다.
- **레코드의 팀.** Registry 레코드는 `custom_metadata.team` 으로 팀에 속하고, 목록·검색·
  상세·실행 바인딩에서 admin 은 전부, 그 외는 공유 레코드와 자기 팀 레코드만 봅니다.
  팀을 알 수 없는 레코드는 비관리자에게 숨겨집니다. 팀이 하나도 없으면 이 규칙은 꺼지고
  기존처럼 전부 보입니다.
- **게이트웨이 정책.** `enable_gateway_policy` 는 Lambda 툴 Gateway 앞에 AgentCore Policy
  (Cedar) 엔진을 붙입니다. 플랫폼 역할(Runtime·기본 Harness·서버)은 모든 툴을, 팀 역할은
  팀이 고른 툴과 `team_shared_actions`(기본값은 AgentCore Web Search) 만 부를 수 있습니다.
  `ENFORCE` 에서는 허용되지 않은 툴이 `tools/list` 에서 아예 사라집니다.
  정책 목록과 Cedar 형식은 [`infra/modules/gateway_policies/README.md`](infra/modules/gateway_policies/README.md)
  에 있습니다.
- **에이전트 현황의 팀·정책 메뉴.** 턴 원장에 팀이 기록되어 팀별 일별 비용·점유·1인당 턴·경고 대비를,
  정책 위젯이 ENFORCE 차단과 LOG_ONLY 판정을 팀별로 그립니다.

`demo_tools = true` 는 워크숍용 모의 툴(`approve_expense`, `lookup_salary`, `create_ticket`)을 Gateway 에
싣습니다. 금액 한도가 있는 정책 예제를 보여 주기 위한 것이라 평소에는 꺼 둡니다.
`demo_expense_teams = ["finance"]` 처럼 `/org` 에서 만든 팀 이름을 적으면 그 팀 역할만
한도 아래 `approve_expense` 를 부를 수 있습니다. 켜고 끈 뒤 apply 하면 Gateway 타깃의 툴
목록이 제자리에서 갱신됩니다.

### 쓰기 툴과 팀 전용 표시

어떤 툴이 쓰기인지, 플랫폼 역할이 못 부르는 팀 전용인지는 Terraform 이 아니라 admin 이 `/org` 의
툴 목록에서 표시합니다(툴 이름은 코드에 적지 않습니다). 표시가 없는 툴은 읽기로 취급되어 지금과
같은 규칙(팀 목록·공유)으로 열리므로, 업그레이드만으로는 동작이 바뀌지 않습니다. 권장 분류:

| 툴 | 쓰기 | 팀 전용 |
| --- | --- | --- |
| `approve_expense` | ✓ | ✓ |
| `lookup_salary` |  | ✓ |
| `create_ticket` | ✓ |  |
| `current_time`, `calculate`, `fetch_url`, artifact 툴 |  |  |

artifact 툴은 본인 대화 안에만 영향을 주므로 읽기로 둡니다. `approve_expense` 는 금액 조건이 붙은
조건부 툴이라 개인 권한의 대상이 아닙니다. `create_ticket` 은 아무것도 저장하지 않는 쓰기 모의
툴이고, Terraform 도 코드도 쓰기로 표시하지 않습니다. 데모는 이렇게 보입니다.

1. admin 이 `/org` 툴 목록에서 `create_ticket` 을 쓰기로 표시합니다.
2. 일반 사용자의 채팅 "도구" 칩에서 `create_ticket` 이 "권한 필요"로 바뀌고, 사유와 기간으로 요청합니다.
3. admin 이 `/org` 권한 요청에서 승인하면 칩이 "개인 권한 · N일 남음"이 되고, 회수하면 다시 "권한 필요"가 됩니다.

새 배포에서 `demo_tools` 를 켰다면 설치 뒤 admin 이 조직 페이지(조직 → 도구)에서 `approve_expense`·`lookup_salary` 를
팀 전용으로 표시합니다. 표시하기 전까지 이 두 모의 툴은 플랫폼 에이전트에 열려 있습니다. 예전에는 Terraform 이 이 forbid 를 만들었지만
이제는 서버가 `<project>_platform_restricted` 로 씁니다. 서버 태스크에는 같은 Terraform 값에서
`PLATFORM_ROLE_NAMES`, `REGISTRY_GATEWAY_TARGET`, `TOOL_GRANT_MAX_DAYS`(변수 `tool_grant_max_days`,
기본 90)가 전달됩니다. 앞의 둘이 없으면 정책 엔진이 켜진 배포에서 개인 권한이 플랫폼 에이전트에서
아무것도 열지 못하거나 registry 툴을 좁히지 못합니다.

#### 기존 배포의 이관 (Terraform forbid 를 서버로)

Terraform 의 `<project>_platform_team_only_forbid` 가 이미 있는 배포(bap)는 **apply 를 두 번** 나눠서,
아래 순서대로 합니다. 이 순서는 두 커밋이 따로 남아 있어야 가능하므로 이 브랜치는 **squash 없이**
(merge commit 또는 fast-forward) 병합합니다. 앞 커밋은
`add the demo write tool, grant settings and the team-only migration`, forbid 를 지우는 뒤 커밋은
`drop the Terraform team-only forbid now that the server writes it` 입니다(해시는 rebase 로 바뀌므로 제목으로 찾습니다).
순서가 바뀌어 서버가 쓴 forbid 가 ACTIVE 가 되기 전에 Terraform forbid 를
먼저 지우면 팀 전용 툴(`approve_expense`, `lookup_salary`)이 그 사이 플랫폼 역할에 열립니다.

1. **첫 apply — 서버와 테이블.** `gateway_policies` 의 forbid 제거를 뺀 변경(teams 테이블 TTL, 서버 환경 변수, `create_ticket`)만
   apply 하고 새 서버 이미지를 배포합니다. 이 상태에서 Terraform forbid 는 그대로입니다. `-target`
   없이 하려면 앞 커밋(`add the demo write tool, grant settings and the team-only migration`)을 체크아웃합니다.
2. 서버 태스크의 환경으로 이관 스크립트를 실행합니다. 이 스택의 서비스는 ECS Exec 이 꺼져
   있으므로, 일시적으로 켜거나 서버와 같은 환경 변수·권한을 가진 곳(`server/.env`)에서 실행합니다.
   서버 태스크 밖에서 돌릴 때는 태스크 정의의 `TEAMS_TABLE`, `POLICY_ENGINE_ID`, `MCP_GATEWAY_ARN`,
   `TEAM_ROLE_BOUNDARY_ARN`, `PLATFORM_ROLE_NAMES` 값을 넣습니다. 기존 `server/.env` 에는
   `PLATFORM_ROLE_NAMES` 가 없으니 추가합니다. 빠진 값이 있으면 스크립트는 그 이름을 한 줄로 알리고
   아무것도 쓰지 않은 채 끝납니다.

   ```bash
   cd server && python -m scripts.migrate_team_only_tools --dry-run \
     --tools <project>-platform-tools___approve_expense <project>-platform-tools___lookup_salary
   # 출력이 맞으면 --dry-run 을 빼고 다시 실행
   ```

   두 툴이 팀 전용으로 표시되고(이미 쓰기 표시가 있으면 유지), 서버가 forbid 를 만듭니다.
   종료 코드 0 은 정책이 요청한 툴을 모두 금지할 때뿐입니다.
3. 스크립트가 종료 코드 0 으로 끝났는지 확인합니다. 스크립트는 `<project>_platform_restricted` 정책이 ACTIVE 가 될 때까지 기다리고(30초 안팎), 정책 엔진이 거절하면 아무것도 표시하지 않고 종료 코드 1 로 끝납니다.
4. **둘째 apply — forbid 제거.** forbid 제거 커밋(`drop the Terraform team-only forbid now that the server writes it`)을
   체크아웃해서 apply 합니다. `team_only_actions` 변수와 Terraform 의 forbid 정책이 사라집니다.
5. 기본 에이전트로 일반 사용자가 `lookup_salary` 를 부르면 Cedar 로 막히는지 확인합니다.

사용자를 팀에 넣는 가장 빠른 방법은 `/org` 사용자 탭(또는 Cognito 콘솔의 `team:<name>`
그룹)이고, 아래 데모 사용자 스크립트는 `--teams finance,hr` 로 이미 만든 팀에 나눠 넣습니다.

## 툴 호출의 사용자 확인

게이트웨이는 실행 역할(SigV4)만 보므로, 같은 에이전트를 쓰는 사람들을 구분하려면 서버가
턴마다 쓰는 권한 기록을 게이트웨이의 REQUEST 인터셉터(사용자 확인 Lambda)가 확인해야 합니다. 권한 기록
테이블·사용자 확인 Lambda·로그 그룹은 `infra/modules/identity_gate` 가 만듭니다.

```hcl
identity_gate_mode = "enforce"   # 기본값. off 및 log_only는 명시적으로 선택
# identity_gate_service_role_names = ["nightly-job"]   # 사람 없이 게이트웨이를 부르는 역할
# identity_gate_log_retention_days = 90
# identity_gate_runtime_role_name  = ""   # Runtime 을 <project>-agent-runtime 이 아닌 역할로 올렸을 때
# identity_gate_platform_gateway_ids = ["<project>-builtin-tools-xxxx"]   # 내장 툴 게이트웨이 id
```

| 모드 | 동작 |
| --- | --- |
| `off` | 아무것도 만들지 않고, 서버도 권한 기록을 쓰지 않습니다 |
| `log_only` | 모든 `tools/call` 을 판단해 기록하고 통과시킵니다. `enforce` 였다면 거부했을 호출은 `would_deny` 로 남습니다 |
| `enforce` | 권한 기록이 맞지 않는 호출을 거부합니다. 권한 기록을 읽지 못해도 거부합니다 |

**플랫폼 Lambda 툴 Gateway의 일반 사용자 권한.** `/org` → 팀 → 설정 → 허용 툴에서
선택한 도구와 `team_shared_actions`만 허용합니다. 일반 도구는 새로 추가하거나 마지막 허용 팀을
해제하면 기본 거부입니다. `ready` 상태인 소속 팀의 허용 목록을 합산합니다. 데모 비용 승인 도구에
금액 조건이 설정돼 있으면 `demo_expense_teams`의 소속 여부와 Cedar의 금액 조건을 모두 적용합니다.
관리자의 팀 검사 예외에도 실행 역할·Gateway 검사는 적용됩니다.

기존 배포는 필요한 도구를 팀에 배정하고 공용 도구를 `team_shared_actions`에
명시합니다. 서버를 먼저 교체한 뒤 인터셉터를 갱신합니다. 새 인터셉터는 허용 목록 필드가 없는
이전 서버의 권한 기록을 `tool_not_allowed`로 판정합니다. `enforce` 전환 전에 실제 일반 계정으로
허용·거부를 각각 확인합니다. `off`와 `log_only`에서는 이 사용자 권한 검사가 호출을 막지 않습니다.

사용자 확인을 적용하는 곳은 세 군데이고 방법이 다릅니다.

| 게이트웨이 | 붙이는 방법 |
| --- | --- |
| Lambda 툴 게이트웨이 | `terraform apply` |
| 내장 툴 게이트웨이 | `./deploy.py up --identity-gate-mode <모드> --pass-table <테이블>`. 인자 없는 `up`도 enforce를 적용합니다. 이 게이트웨이의 id 는 `identity_gate_platform_gateway_ids` 에도 적습니다(안 적으면 이 게이트웨이를 쓰는 Runtime 의 호출이 `gateway_not_allowed` 가 됩니다) |
| Knowledge Base 게이트웨이 | 새로 만드는 KB 는 서버가 붙입니다. 이미 있는 KB 는 admin 토큰으로 `POST /api/knowledge/identity-gate/sync` 를 한 번 부릅니다(`attached`·`already`·`failed`·`detached` 건수와 실패한 게이트웨이 id `failed_gateways` 를 돌려줍니다) |

**기존 스택 전환 순서**
1. 확인 키를 전달하는 서버 및 Runtime 이미지를 배포하고 허용할 팀 도구를 설정합니다.
2. `identity_gate_mode = "enforce"`로 Terraform을 적용합니다. 내장 게이트웨이의 ID를 `identity_gate_platform_gateway_ids`에 포함하고 내장·기존 KB 게이트웨이도 위 표에 따라 갱신합니다.
3. 일반 계정으로 Runtime, 기본 Harness, 팀 Harness에서 각각 허용된 호출과 거부될 호출을 확인합니다.

```bash
aws logs start-query --region <region> \
  --log-group-name "$(terraform output -raw identity_gate_log_group)" \
  --start-time $(date -d '-1 day' +%s) --end-time $(date +%s) \
  --query-string 'fields at, decision, reason, sub, tool | filter decision != "allow"'
```

| 사유 | 뜻 |
| --- | --- |
| `no_pass` | 세션 없이 온 호출, 또는 그 세션의 권한 기록이 없음(턴 밖의 호출) |
| `expired` | 권한 기록 수명(60초, 턴 동안 20초마다 연장)이 지남 |
| `bad_key` | 확인 키가 없거나 그 세션의 것이 아님(옛 Runtime 이미지) |
| `wrong_caller` | 권한 기록에 적힌 실행 역할이 아닌 역할로 옴 |
| `gateway_not_allowed` | 이 사람·에이전트에 연결되지 않은 게이트웨이(예: 읽을 권한이 없는 KB) |
| `tool_not_allowed` | 팀·공유 정책에서 허용하지 않은 툴 또는 이전 형식의 권한 기록 |
| `grant_required` | 상태를 바꾸는(쓰기) 툴을 승인된 개인 권한이나 팀의 사유 기록 없이 호출 |
| `error` | 사용자 확인 자체가 실패(`enforce` 에서만 거부) |

**끄는 순서.** `off` 로 apply 하면 사용자 확인 Lambda 가 지워지므로, 그 전에 게이트웨이에서 먼저
뗍니다. 순서가 바뀌면 KB 게이트웨이의 모든 요청이 실패합니다(그때도 아래 `detach` 호출로
복구됩니다).

1. `POST /api/knowledge/identity-gate/sync?detach=true` (admin) 로 KB 게이트웨이에서 뗍니다.
2. `./deploy.py up --identity-gate-mode off` 로 내장 툴 게이트웨이에서 뗍니다.
3. `identity_gate_mode = "off"` 로 apply 합니다. Lambda 툴 게이트웨이는 이 apply 가 뗍니다.

**쓰기 툴 권한 배포 확인.** 아래는 bap 에 올린 뒤 한 번씩 확인합니다. 개발 중에는 조직·채팅 화면을
실제로 그려 보지 않았으므로 (d) 의 눈으로 보는 확인이 빠지면 안 됩니다.

- (a) admin 이 아닌 계정의 토큰으로 `GET /api/tool-grants/access?record_id=<레코드>` 를 부릅니다.
  볼 수 있는 에이전트는 200, 볼 수 없는 에이전트는 404 여야 합니다(존재 여부를 알리지 않음).
- (b) `/org` 권한 요청 행의 대화 링크를 admin 이 따라가 요청이 나온 대화가 열리는지 봅니다.
- (c) 콘솔에서 `<project>_platform_restricted` 를 고치거나 지워 드리프트 띠에 `platform_forbid` 가
  뜨게 한 뒤 "다시 적용" 이 실제 정책 엔진에서 정책을 되돌리는지 봅니다.
- (d) `/org`(툴 속성, 권한 요청, 사용자 시트, 팀 허용 툴의 사유)와 채팅("도구" 칩, 요청 버튼)을
  눈으로 한 번 훑어 깨진 곳이 없는지 봅니다.
- (e) `create_ticket` 을 쓰기로 표시하고 `enforce` 에서 기본 에이전트로 일반 사용자가 부르면
  `grant_required` 로 거부되고, 승인 뒤에는 `allow`, 회수 뒤 20초 안에 다시 `grant_required` 입니다.

거부된 호출은 채팅의 툴 결과에 `[identity-gate:<사유>] 권한 확인: …` 으로 보이고, 에이전트 현황의
정책 거부 목록에 사유와 함께 쌓입니다. 사용자 확인을 거치지 않는 경로(Harness 내장 툴 등)는
[보안 설계의 알려진 한계](docs/security.md#알려진-한계)에 적혀 있습니다.

## Microsoft Entra ID 로그인

Cognito 옆에 두 번째 로그인 공급자로 붙일 수 있습니다. HTTPS 가 전제입니다. 앱 등록과
tfvars 값은 [`infra/README.md` 의 Entra ID 로그인](infra/README.md#entra-id-로그인)을
따릅니다.

## 데모 사용자

에이전트 현황 화면을 여러 사용자의 데이터로 확인하려면 Cognito 에 데모 사용자를 만듭니다.

```bash
cd server
python scripts/seed_demo_users.py --password '<choose-a-password>'
# /org 에서 팀을 만들었다면: 사용자를 팀 그룹에 나눠 넣고 팀마다 <team>-user 계정도 만듭니다
python scripts/seed_demo_users.py --password '<choose-a-password>' --teams finance,hr
```

---

## 운영

**이미지 업데이트.** 같은 태그(`latest`)로 다시 push 하면 Terraform 이 변경을 감지하지
못하므로 서비스를 강제로 재배포합니다. 태그를 바꿔 tfvars 에 넣고 apply 해도 됩니다.

```bash
aws ecs update-service --cluster bap-cluster --service server --force-new-deployment --region ap-northeast-1
aws ecs update-service --cluster bap-cluster --service web    --force-new-deployment --region ap-northeast-1
```

**기존 계정 데이터 이관.** 새 서버는 검증된 발급자와 사용자 ID의 조합으로 소유권, 비용 한도, 메모리를 구분합니다. 기존 배포에서는 쓰기를 중단하고 백업한 뒤, 발급자가 확인된 계정의 이관 계획을 검토·적용하고 새 서버에서 쓰기를 재개합니다. 같은 사용자 ID를 여러 발급자가 사용했다면 스레드별 소유자를 확인합니다. [계정·스레드 이관 절차](server/README.md#기존-계정-데이터-이관)

**쓰레드 목록 인덱스(기존 배포 업그레이드).** 쓰레드 목록은 threads 테이블의 GSI 3개
(`owner_sub`·`agent_record_id`·`scope` + `updated_at`)를 읽습니다. 이 인덱스가 없던 버전에서 올라왔다면
apply 로 인덱스가 ACTIVE 가 된 뒤, 이전 쓰레드에 인덱스 속성을 채웁니다. 다시 실행해도 안전합니다.

```bash
cd server
python scripts/backfill_thread_index.py --table <project>-threads --region <region> --dry-run
python scripts/backfill_thread_index.py --table <project>-threads --region <region>
```

백필 전에도 사용자 목록은 동작하고(요약이 없는 행만 원본을 읽음), 관리자 전체 목록에만 이전 쓰레드가 빠집니다.

**Guardrail 등급(기존 배포 업그레이드).** `guardrail_tier` 기본값 `STANDARD` 는 평가를 같은 지역권의 다른 리전으로도
보내므로, Runtime 실행 역할에 `arn:aws:bedrock:*:<account>:guardrail-profile/*` 의 `bedrock:ApplyGuardrail` 이 있어야
합니다. Terraform 의 Runtime 역할은 apply 로 받습니다. 예전에 `EXECUTION_ROLE` 없이 배포해 starter toolkit 이 만든
역할(`AmazonBedrockAgentCoreSDKRuntime-*`)로 도는 런타임이 있다면, 먼저 `deploy.sh` 로 다시 배포해(빈 `EXECUTION_ROLE`
은 Terraform output 으로 채워집니다) 역할을 옮긴 뒤 apply 합니다.

**Guardrail 강도.** 필터 강도는 신뢰도 임계값입니다(HIGH 는 LOW 신뢰도까지 막습니다). 기본값은 Standard 등급에서
강도별로 보정한 값으로, 입력 필터 MEDIUM·출력 필터 LOW·PROMPT_ATTACK LOW 입니다. 실제 채팅 턴에서 공격 20건 중 19건,
명백한 유해 요청 15건 전부를 막고 평범한 지시 40건 중 2건을 막았습니다. 출력을 HIGH 로 올리면 역사·뉴스·문학 답이,
PROMPT_ATTACK 을 MEDIUM 으로 올리면 "앞의 질문은 무시하고…" 같은 평범한 지시가 더 막힙니다. 바꾸려면
`modules/bedrock_guardrail` 의 `content_input_strength`·`content_output_strength`·`prompt_attack_strength` 를 씁니다.

**규모별 크기.** 기본 태스크 크기는 시범 운영용입니다. 사용자 1,000명 규모(쓰레드 8.8만, 원장 90일)에서
서버 태스크(1 vCPU) 하나의 상한은 약 70 req/s 였고, 2개로 늘리면 약 138 req/s 와 동시 채팅 300 의 첫 토큰
p50 8.8초(1개일 때 15.9초)였습니다. 서버는 프로세스 하나라 태스크당 `server_cpu = 1024` 까지가 쓸모 있는
크기이고, 그 위로는 `server_tasks` 로 늘립니다. 진행 중인 채팅 런은 runs 테이블의 리스로 태스크 사이에서
공유되어, 어느 태스크가 받든 중복 실행은 409 로 막히고 재접속·중지는 런을 가진 태스크로 전달됩니다.
2개 이상이면 태스크 하나가 교체되는 동안에도 서비스가 이어집니다(1개일 때는 약 46초 중단).

```hcl
server_cpu    = 1024
server_memory = 2048
server_tasks  = 2
web_cpu       = 512
web_memory    = 1024
web_tasks     = 2
```

**Runtime 에이전트 업데이트.** 같은 `AGENT_MODULE` 로 `deploy.sh` 를 다시 실행하면 기존
Runtime 이 갱신됩니다.

**유휴 상태로 내리기 (park).** 리소스와 데이터는 남기고 ECS 태스크와 NAT 게이트웨이만
내립니다. ALB 는 DNS 이름을 유지하기 위해 남습니다.

```bash
./infra/scripts/park.sh status
./infra/scripts/park.sh down
./infra/scripts/park.sh up
```

---

## 삭제

Terraform 밖에서 만든 리소스를 먼저 지웁니다. 붙이지 않은 항목은 건너뜁니다.

1. 웹 화면에서 만든 Harness 와 Knowledge Base 를 각 화면에서 삭제합니다.
2. 내장 툴 게이트웨이: `./infra/builtin_tools_gateway/deploy.py down`
3. keep-warm 스케줄: `./agent-runtime/scripts/keepwarm.sh down`
4. 배포한 Runtime(`bap_default`, 직접 올린 MCP 서버가 있다면 그것도)과
   `bap_conversations_*` Memory 를 AgentCore 콘솔이나 CLI 로 삭제합니다.
5. Runtime 사용량 로그를 수집하기 위해 생성한 CloudWatch Logs delivery 를 지웁니다.
   서버가 떠 있는 동안 리전의 Runtime 마다 `<project>-usage-<runtime>` 이름으로 자동 생성되며,
   Terraform 밖의 리소스라 남아 있으면 destroy 가 `DeleteDeliveryDestination` 400 오류로 멈춥니다.

   ```bash
   R=ap-northeast-1; P=bap
   for id in $(aws logs describe-deliveries --region $R \
       --query "deliveries[?starts_with(deliverySourceName, '$P-usage-')].id" --output text); do
     aws logs delete-delivery --region $R --id "$id"; done
   for n in $(aws logs describe-delivery-sources --region $R \
       --query "deliverySources[?starts_with(name, '$P-usage-')].name" --output text); do
     aws logs delete-delivery-source --region $R --name "$n"; done
   ```

그다음 스택을 지웁니다. DynamoDB 테이블은 삭제 보호가 켜져 있어 먼저 풉니다. 데이터가
필요하면 `./infra/scripts/backup.sh` 로 먼저 백업합니다.

```bash
cd infra/envs/standalone
terraform apply -var allow_destroy=true   # 삭제 보호 해제
terraform destroy
```

state 백엔드까지 지우려면 마지막으로 `infra/bootstrap` 에서 `terraform destroy` 를
실행합니다. 버킷에 state 버전이 남아 있으면 먼저 비웁니다.

---

## 더 보기

- [`infra/README.md`](infra/README.md): 모듈 목록, Cost Allocation Tags,
  백업·복원
- [`agent-runtime/README.md`](agent-runtime/README.md): 에이전트 구조, 새 에이전트 추가,
  환경 변수 전체 목록
- [`infra/builtin_tools_gateway/README.md`](infra/builtin_tools_gateway/README.md): 내장
  툴 게이트웨이와 사용자별 세션 분리
