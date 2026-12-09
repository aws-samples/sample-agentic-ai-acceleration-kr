# Code Emulator on AgentCore Runtime Instances

Amazon Bedrock AgentCore Runtime Instances의 중첩 가상화(nested virtualization)로 에이전트 세션 안에서 Android 에뮬레이터를 실행하고, 같은 세션의 빌더 런타임에서 앱을 빌드해 Espresso 테스트까지 돌리는 예제입니다.

capacity provider를 `cpuOptions.nestedVirtualization=ENABLED`로 만들면 그 위의 에이전트 컨테이너에 `/dev/kvm`이 들어옵니다. 이 예제는 그 위에서 다음을 확인합니다.

- 추가 권한이 없는 `STANDARD` 컨테이너에서 KVM 사용
- Android 에뮬레이터 헤드리스 부팅과 adb 조작, `InvokeAgentRuntime` 응답으로 스크린샷 받기
- 같은 `runtimeSessionId`로 호출한 빌더 런타임이 같은 인스턴스와 세션 볼륨(`/mnt/work`)을 공유해 Gradle 빌드 결과(APK)를 에뮬레이터에 넘기기
- 한 인스턴스에서 에뮬레이터 두 대 실행

## 데모 영상

[![Testing Android Apps on AWS AgentCore](https://img.youtube.com/vi/DAwixUrpgR4/hqdefault.jpg)](https://www.youtube.com/watch?v=DAwixUrpgR4)

AgentCore Runtime Instances에서 Android 에뮬레이터로 앱을 테스트하는 과정을 보여 줍니다([YouTube](https://www.youtube.com/watch?v=DAwixUrpgR4)).

## 구성

```
code-emulator/
├── lab.py                 # setup / images / runtimes / scenario / invoke / cleanup
├── agent.py               # 두 런타임이 함께 쓰는 프로브 에이전트 (GET /ping, POST /invocations)
├── Dockerfile.emulator    # 에뮬레이터 베이스 이미지 + 독립 실행형 CPython + agent.py
├── Dockerfile.builder     # 빌더 베이스 이미지 + android-sample + agent.py
├── builder/Dockerfile     # 빌더 베이스 이미지 (JDK 17 + Android command-line tools)
├── android-sample/        # 버튼을 누르면 카운터가 오르는 샘플 앱 (Espresso 테스트 2개)
├── tests/test_agent.py    # AWS 없이 실행하는 에이전트 테스트
└── requirements.txt
```

```
InvokeAgentRuntime (runtimeSessionId = S)
        │
        ▼
┌──────────── capacity provider (LINUX_X86_64, nestedVirtualization=ENABLED) ────────────┐
│  세션 S = EC2 인스턴스 1대 (m8i.2xlarge)                                                │
│  ┌─────────────────────────┐        ┌─────────────────────────┐                         │
│  │ emulator 런타임          │        │ builder 런타임           │                         │
│  │ /dev/kvm → Android 에뮬레이터│     │ Gradle assembleDebug     │                         │
│  │ adb, 스크린샷, Espresso   │        │                          │                         │
│  └───────────┬─────────────┘        └───────────┬─────────────┘                         │
│              └──────── 세션 볼륨 /mnt/work (APK 전달) ┘                                   │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

`agent.py`는 정해진 동작(`diag`, `kvmtest`, `boot`, `status`, `bench`, `screenshot`, `install_test`, `log`, `stop`, `build`, `job`)만 받고, 페이로드의 명령 문자열을 실행하지 않습니다. 에뮬레이터 실행 옵션도 `VARIANTS`에 정한 값 중에서만 고릅니다.

## 사전 준비

- AWS 계정과 자격 증명, Runtime Instances를 쓸 수 있는 리전 (측정: `us-east-1`, `ap-northeast-2`)
- Python 3.10 이상, `pip install -r requirements.txt` (boto3 1.44 이상이어야 `cpuOptions`를 압니다)
- finch 또는 docker (`CONTAINER_CLI=docker`로 전환). 이미지는 `linux/amd64`로 빌드합니다
- 아래 두 베이스 이미지를 lab과 같은 계정·리전의 ECR에 올려 둡니다

### 베이스 이미지 준비

에뮬레이터 베이스는 Google이 공개한 emu-docker 이미지(API 30)를 ECR로 옮겨 씁니다. 이 이미지를 쓰면 Android SDK 라이선스에 동의하는 것이므로, 사용 전에 라이선스를 확인하세요.

```bash
REGION=us-east-1
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
REGISTRY=$ACCOUNT.dkr.ecr.$REGION.amazonaws.com

aws ecr create-repository --region $REGION --repository-name kvm-lab-base
aws ecr get-login-password --region $REGION | finch login -u AWS --password-stdin $REGISTRY

# 에뮬레이터 베이스 (Google emu-docker, API 30)
finch pull --platform linux/amd64 us-docker.pkg.dev/android-emulator-268719/images/30-google-x64:latest
finch tag us-docker.pkg.dev/android-emulator-268719/images/30-google-x64:latest $REGISTRY/kvm-lab-base:emulator-api30
finch push --platform linux/amd64 $REGISTRY/kvm-lab-base:emulator-api30

# 빌더 베이스 (JDK 17 + Android command-line tools)
finch build --platform linux/amd64 -f builder/Dockerfile -t $REGISTRY/kvm-lab-base:builder builder
finch push --platform linux/amd64 $REGISTRY/kvm-lab-base:builder
```

## 실행

```bash
pip install -r requirements.txt

# VPC(NAT 포함), IAM 역할, ECR 리포지토리, 중첩 가상화를 켠 capacity provider와 세션 볼륨을 만듭니다
python lab.py setup --region $REGION \
  --emulator-base $REGISTRY/kvm-lab-base:emulator-api30 \
  --builder-base  $REGISTRY/kvm-lab-base:builder

python lab.py images      # emulator, builder 이미지를 빌드해 lab 리포지토리에 올립니다
python lab.py runtimes    # STANDARD 모드 에이전트 런타임 두 개 (--privileged, --second-emulator 선택)

python lab.py scenario all            # KVM 확인 → 에뮬레이터 부팅 → adb 지연 측정 → 스크린샷 → 빌드 → 설치 → Espresso
python lab.py scenario two-emulators  # runtimes --second-emulator 필요
```

결과는 `.lab_data/result-*.json`과 `.lab_data/screenshot.png`에 남습니다. `scenario`는 끝나면 세션(인스턴스)을 지웁니다. 세션을 남겨 두려면 `--keep`을 주고, 개별 동작은 `python lab.py invoke emulator diag --session <id>`로 호출합니다.

AWS 없이 에이전트만 확인하려면 `python -m pytest -q tests`를 실행합니다.

## 측정 결과 (m8i.2xlarge, 2026-11-26, API 30 에뮬레이터)

| 항목 | us-east-1 | 서울 |
|---|---|---|
| `STANDARD` 컨테이너의 `/dev/kvm` | 읽기·쓰기, KVM API 12 | 같음 |
| 에뮬레이터 부팅 (`sys.boot_completed`) | 36.7초 | 34.8초 |
| 같은 세션의 빌더 런타임에서 Gradle 빌드 (콜드 캐시) | 63.9초 | 76.0초 |
| 세션 볼륨으로 APK 설치 후 Espresso | `OK (2 tests)` | 같음 |
| `InvokeAgentRuntime` 응답으로 스크린샷 (PNG 약 140 KB, 한국에서 호출) | 1.65초 | 0.56초 |
| 새 세션의 첫 호출 (인스턴스 시작 + 이미지 약 1.8 GB pull) | 94–104초 (두 리전) | |
| 실행 중인 세션에 두 번째 런타임 합류 | 6–14초 | |

모든 수치는 한 번씩 측정한 값입니다.

## 알아 둘 점

- **열린 파일 수 한도.** Runtime Instances 컨테이너는 `RLIMIT_NOFILE` 1073741816을 물려받습니다. 이 값 그대로면 API 34 emu-docker 이미지가 부팅 중 멈추고 SIGSEGV로 끝났습니다. 에뮬레이터 프로세스만 soft 한도를 65536으로 낮추면(`ulimit -Sn 65536`과 같음) 34–44초에 부팅했습니다. `scenario emulator --alt --nofile 65536`으로 재현할 수 있습니다(`setup --emulator-alt-base`로 API 34 이미지 지정).
- **인스턴스 역할 이름.** AWS 관리형 운영자 정책은 `AmazonBedrockAgentCoreCapacityProviderDefaultInstanceRole*` 이름의 역할에만 `iam:PassRole`을 허용합니다. `lab.py`는 이 접두사로 역할을 만듭니다.
- **인바운드 경로 없음.** Instances 에이전트에는 `InvokeAgentRuntime`으로만 닿습니다. 화면과 UI 정보는 호출 응답으로 받거나, `InvokeAgentRuntimeWithWebSocketStream`으로 스트리밍해야 합니다.
- **`/invocations` 본문은 chunked로 옵니다.** `Content-Length` 없이 `Transfer-Encoding: chunked`로 오므로, 직접 HTTP 서버를 쓴다면 chunked 본문을 읽어야 합니다(`agent.py` 참고).
- **세션 단위 격리.** 한 세션의 모든 에이전트는 같은 인스턴스와 볼륨을 공유합니다. 사용자나 작업마다 세션을 나누세요.
- **앱 네트워크.** 에뮬레이터 안의 앱은 컨테이너 네트워크를 그대로 씁니다. 테스트 대상 앱을 실행할 때는 게스트 안 방화벽 규칙이나 프록시로 인스턴스 메타데이터와 에이전트 서버 접근을 막는 구성을 함께 검토하세요.

## 비용

lab이 살아 있는 동안 NAT 게이트웨이 1개, ECR 스토리지, 그리고 살아 있는 세션마다 `m8i.2xlarge` 1대(EC2 온디맨드 요금 + AgentCore 관리 수수료)가 청구됩니다. 최신 요금은 [Amazon Bedrock AgentCore 요금](https://aws.amazon.com/bedrock/agentcore/pricing/)에서 확인하세요.

## 리소스 정리

```bash
python lab.py cleanup
```

`cleanup`은 세션, 에이전트 런타임, capacity provider, VPC(NAT 게이트웨이, 서브넷, 보안 그룹 포함), IAM 역할, lab ECR 리포지토리, 로그 그룹을 삭제합니다. 베이스 이미지용으로 직접 만든 리포지토리는 따로 지웁니다.

```bash
aws ecr delete-repository --region $REGION --repository-name kvm-lab-base --force
```

남은 인스턴스가 없는지는 다음 명령으로 확인합니다.

```bash
aws ec2 describe-instances --region $REGION --include-managed-resources \
  --filters "Name=tag-key,Values=bedrock-agentcore:capacity-provider-id" \
  --query "Reservations[].Instances[?State.Name!='terminated'].InstanceId"
```
