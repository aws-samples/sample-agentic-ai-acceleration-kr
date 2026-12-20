# Backend Integration Tests with docker compose and AWS Emulator on AgentCore Runtime Instances

Amazon Bedrock AgentCore Runtime Instances 세션 안에서 Docker 엔진을 실행하고, 백엔드 서비스가 의존하는 오픈 소스 프로젝트와 AWS 관리형 서비스를 `docker compose`로 띄워 엔드 투 엔드 통합 테스트를 돌리는 예제입니다. 컨테이너 이미지가 있는 오픈 소스 프로젝트(메시지 브로커, 캐시, 데이터베이스 등)는 compose 서비스로 그대로 띄우고, 컨테이너로 띄울 수 없는 AWS 관리형 서비스는 [AWS Emulator](https://docs.aws.amazon.com/emulator/latest/userguide/what-is-service.html)가 대신합니다.

에이전트 런타임의 권한 모드(`privilegeMode`)를 `PRIVILEGED`로 지정하면 에이전트 컨테이너가 `docker run --privileged`와 같은 권한으로 실행되어 세션 안에서 컨테이너 엔진을 운영할 수 있습니다([개발자 안내서](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-instances-privilege-mode.html)). 기본값인 `STANDARD`에서는 dockerd가 시작되지 않고, `PRIVILEGED` 세션에는 그 에이전트 하나만 실행됩니다(`STANDARD` 에이전트는 같은 세션에 붙을 수 없음).

예제로는 Kafka와 Redis를 쓰고 DynamoDB, S3, SQS를 호출하는 Java 주문 서비스를 골랐습니다. Kafka와 Redis 자체가 목적은 아니며, compose 파일의 서비스만 바꾸면 PostgreSQL, RabbitMQ, OpenSearch 같은 다른 오픈 소스 프로젝트에도 같은 구성을 쓸 수 있습니다.

## 왜 AWS Emulator인가

AWS 관리형 서비스를 쓰는 코드를 통합 테스트하는 방법은 보통 세 가지입니다.

- **실제 AWS 리소스**: 가장 정확하지만, 테스트 환경에 자격 증명이 필요하고, 실행마다 리소스를 만들고 지우고, 동시 실행끼리 이름이 겹치지 않게 관리해야 합니다.
- **목(mock)이나 서드파티 에뮬레이터**: 빠르지만 실제 동작과 오류를 직접 흉내 내야 해서 AWS와 어긋나기 쉽습니다.
- **AWS Emulator**: AWS API를 로컬에서 제공하는 AWS의 에뮬레이터입니다. SDK와 CLI는 엔드포인트만 바꾸면 그대로 호출하고, 구현한 API는 AWS와 같은 결과와 오류를 돌려주는 것을 목표로 합니다.

이 예제가 AWS Emulator를 다른 오픈 소스 프로젝트와 같은 compose 서비스로 두는 이유는 다음과 같습니다.

- **자격 증명이 필요 없습니다.** 에뮬레이터는 실행마다 그 실행에서만 유효한 키를 만들고, 테스트 컨테이너에는 그 키만 들어갑니다.
- **세션마다 빈 상태로 시작합니다.** 상태를 메모리에만 두므로 정리할 리소스가 없고, 동시에 실행한 세션끼리 영향을 주지 않습니다.
- **AWS와 같은 오류를 확인할 수 있습니다.** 테스트는 코드가 의존하는 오류가 실제와 같은 형태로 오는지 확인합니다.
- **compose 파일 하나로 노트북, CI, AgentCore 세션이 같습니다.** 에이전트 이미지는 Docker와 작은 드라이버로 남아, 다른 프로젝트의 compose 파일도 실행할 수 있습니다.

한계: AWS Emulator는 IAM 정책을 AWS와 같은 방식으로 평가하지 않으므로 권한 테스트에는 쓸 수 없고, 서비스와 기능에 따라 AWS와의 일치도(fidelity)가 다릅니다([Fidelity](https://docs.aws.amazon.com/emulator/latest/userguide/fidelity.html)). 대부분의 통합 테스트는 에뮬레이터로 돌리고, 권한과 에뮬레이터가 다루지 않는 동작은 실제 AWS 계정에서 작은 테스트 묶음으로 확인하세요.

## 구성

```
.
├── lab.py                       # setup / images / runtimes / capacity / scenario / invoke / cleanup
├── agent/
│   ├── agent.py                 # 테스트 하네스 (GET /ping, POST /invocations): dockerd와 compose 스택을 다룸
│   └── Dockerfile               # docker:dind + python3 + tini + app/ + compose/
├── app/                         # 예제 Java 17 서비스 (order-pipeline)와 JUnit 통합 테스트
├── compose/
│   ├── docker-compose.yml       # Kafka, Redis, AWS Emulator, Gradle 테스트 러너
│   ├── aws-emulator/Dockerfile  # AWS Emulator 이미지 (RPM, 멀티 스테이지)
│   └── test-runner/Dockerfile   # Gradle 의존성 캐시를 넣은 테스트 러너 이미지
├── tests/                       # AWS 없이 실행하는 agent.py와 lab.py 테스트
└── requirements.txt
```

```
InvokeAgentRuntime (runtimeSessionId = S)
  └─ capacity provider: 세션 S = EC2 인스턴스 1대 (인바운드 없음, NAT로 이미지 받기)
       └─ compose 런타임 (PRIVILEGED): agent.py
            ├─ dockerd (unix 소켓, 데이터는 세션 볼륨 /mnt/work, 격리 규칙)
            └─ compose 프로젝트: kafka, redis, aws-emulator ◄── tests (Gradle, uid 1000)
```

**예제 서비스** `order-pipeline`은 `POST /orders`를 받아 Redis로 멱등성(idempotency) 키를 확인하고, DynamoDB에 주문을, S3에 영수증을 쓰고, Kafka에 이벤트를 발행합니다. 같은 프로세스의 워커가 이벤트를 소비해 주문 상태를 바꾸고 SQS로 알림을 보냅니다. 처리 중 오류가 나면 워커는 마지막으로 커밋한 오프셋부터 다시 처리하므로 알림은 유실되지 않고, 드물게 두 번 갈 수 있습니다(at-least-once). 통합 테스트는 전체 흐름, 멱등성, 처리 중인 요청과 같은 키로 온 중복 요청, 중간에 실패한 요청의 멱등성 키 해제, Kafka 재전송 시 중복 알림 방지, 여러 파티션에 걸친 배치를 포함한 알림 실패 뒤 재처리, 동시에 처리하는 워커의 중복 알림 방지, 동시 주문 25건, 입력 검증, AWS 오류 형태(`ConditionalCheckFailedException`, `ValidationException`, `NoSuchKey`, `QueueDoesNotExist`)를 확인합니다. 테스트는 STS가 에뮬레이터 계정 `000000000000`을 돌려줄 때만 실행되므로 실제 AWS 계정에 리소스를 만들지 않습니다.

**`agent.py`는 AI 에이전트가 아니라 테스트 하네스입니다.** AgentCore Runtime이 실행하는 컨테이너를 "에이전트"라고 부를 뿐, 모델을 호출하지 않고 정해진 동작(`diag`, `engine`, `registry_login`, `up`, `test`, `job`, `report`, `ps`, `logs`, `engine_log`, `down`)만 받습니다. 페이로드의 명령 문자열은 실행하지 않고, 서비스·작업 이름은 정해진 목록에서, 이미지는 `lab.py`가 지정한 ECR 리포지토리 하나(`LAB_IMAGE_REPO`)에서만 받습니다. AI 코딩 에이전트는 이 동작을 도구로 호출해 자기 QA에 쓸 수 있습니다. 코드를 고친 뒤 `up`, `test`, `report`로 통합 테스트를 돌리고 결과를 읽어 다시 고치는 식입니다. 더 자유롭게 탐색해야 하면 `InvokeAgentRuntimeCommand`로 셸 명령을 실행할 수 있지만, 그 명령은 root로 실행되므로 [보안 참고](#보안-참고)를 먼저 확인하세요.

## 사전 준비

- AWS 계정과 자격 증명, Runtime Instances를 쓸 수 있는 리전 (측정: `ap-northeast-2`)
- Python 3.10 이상과 `pip install -r requirements.txt` (boto3 1.44 이상)
- buildx가 있는 Docker. `images`는 `linux/amd64`와 `linux/arm64`를 함께 빌드합니다(다른 아키텍처는 QEMU 에뮬레이션)

## 로컬에서 먼저 실행하기

이 폴더(`projects/backend-compose`)에서 시작합니다. compose 스택은 AgentCore 없이도 동작합니다. Apple silicon에서는 `EMU_RPM_ARCH=aarch64`를 지정하세요.

```bash
cd compose
docker compose up -d --wait kafka redis aws-emulator
docker compose --profile test run --rm tests
docker compose --profile test down -v
```

## AgentCore Runtime Instances에서 실행

명령은 이 폴더(`projects/backend-compose`)에서 실행합니다.

```bash
# VPC(NAT 포함), IAM 역할, ECR 리포지토리, capacity provider (m8i.xlarge)
python lab.py --region ap-northeast-2 setup
#   기존 네트워크를 쓰려면: setup --subnets subnet-aaa,subnet-bbb --security-group sg-ccc (인바운드 규칙 없는 보안 그룹)

python lab.py images      # agent, aws_emulator, test_runner 이미지를 빌드해 ECR에 올림
python lab.py runtimes    # compose (PRIVILEGED), standard (STANDARD)

python lab.py scenario standard                       # STANDARD에서는 dockerd가 시작되지 않음
python lab.py scenario compose                        # 세션 안에서 에뮬레이터 이미지를 빌드해 compose up, 테스트 2회
python lab.py scenario compose --prebuilt             # 미리 빌드한 에뮬레이터·테스트 러너 이미지를 받아서 사용
python lab.py scenario scale --sessions 5 --prebuilt  # 새 세션 5개를 동시에

# capacity provider는 만든 뒤 바꿀 수 없으므로, 다른 인스턴스 유형이나 볼륨 처리량은 새로 만들어 런타임을 붙입니다
python lab.py capacity --instance-type m8g.xlarge                    # Graviton (LINUX_ARM64)
python lab.py capacity --instance-type m8i.xlarge --throughput 1000  # gp3 1000 MiB/s, 6000 IOPS
python lab.py scenario scale --sessions 3 --prebuilt --runtime compose_m8g_xlarge

python lab.py invoke compose diag --session <id>   # 동작 하나 호출
python lab.py cleanup
```

결과는 `.lab_data/<region>/results/*.json`에 남고, `.lab_data/`는 Git에 올라가지 않습니다.

## 동작 방식

- **dockerd**: `docker:dind`의 `dockerd-entrypoint.sh`가 cgroup v2 중첩을 준비합니다. 인자 없이 실행하면 인증 없는 `tcp://0.0.0.0:2375`를 열기 때문에 `--host=unix:///var/run/docker.sock`을 명시하고, 데이터는 개발자 안내서대로 capacity provider 볼륨(`--data-root=/mnt/work/docker`)에 둡니다.
- **AWS Emulator 연결**: 에뮬레이터는 `127.0.0.1:9297`에서 듣고 인증서도 루프백 주소용이므로, 테스트 러너를 `network_mode: service:aws-emulator`로 같은 네트워크 네임스페이스에 둡니다. 에뮬레이터가 0600으로 쓰는 키와 `truststore.p12`를 읽도록 같은 uid(1000)로 실행하고, 신뢰 저장소는 테스트 JVM에만 지정합니다(`app/build.gradle.kts`).
- **AWS SDK**: `Aws.java`는 `AWS_ENDPOINT_URL`이 있을 때만 엔드포인트, S3 경로 방식 주소, 호스트 접두사 주입 끄기를 적용하므로 실제 AWS에서의 동작은 바뀌지 않습니다.
- **미리 빌드한 이미지(`--prebuilt`)**: 호출하는 쪽이 이미지 받기만 허용한 IAM 역할(`<name>-pull-*`)로 ECR 토큰을 발급해 `registry_login`으로 넘깁니다. 에이전트는 호출자의 자격 증명을 보지 않고, 토큰은 `up`이나 `down`이 끝나면 성공 여부와 상관없이 `docker logout`으로 지웁니다. `up`이 실행 중이거나 다른 로그인이 진행 중이면 `registry_login`이 거부되므로 `up` 전에 로그인하세요.
- **작업 실행**: `up`과 `test`는 한 번에 하나만 실행되고, `up`, `test`, `down` 중 하나가 도는 중이면 거부됩니다. `down`은 다른 `down`이 실행 중일 때만 거부됩니다. 실행 중인 `up`이나 `test`가 있으면 먼저 취소해(진행 중인 명령을 종료하고 다음 단계를 시작하지 않음) 끝나기를 기다린 뒤 스택을 내리므로, 멈춘 `up`도 정리할 수 있습니다. 단계에서 예외가 나도 작업은 실패로 끝나고 다음 작업을 막지 않습니다.
- **세션 ID와 볼륨**: AgentCore가 세션을 중지하면 인스턴스는 종료되지만 볼륨은 남습니다. 중지된 세션의 `runtimeSessionId`로 다시 호출하면 새 인스턴스에 같은 `/mnt/work`가 다시 붙어 이미지 캐시가 남아 있었습니다. 세션을 삭제하면(`DeleteCapacityProviderSession`) 볼륨도 함께 삭제되고, 새 세션 ID는 빈 볼륨으로 시작합니다([개발자 안내서](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-instances-how-it-works.html#runtime-instances-persistent-volumes)). 신뢰할 수 없는 코드는 실행마다 새 세션 ID로 실행하세요.

## 보안 참고

[보안 모델 문서](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-instances-security.html)에 따르면 Runtime Instances의 격리 단위는 세션이고, 세션 하나가 EC2 인스턴스 하나에 대응합니다. `PRIVILEGED` 에이전트의 root 권한은 자기 인스턴스 안에서만 유효하고, 다른 세션이나 AgentCore에는 닿지 않습니다. 다만 그 인스턴스는 고객 계정과 VPC 안에 있으므로, 세션 안의 코드는 **자격 증명을 읽고, 내부망에 연결하고, 인터넷으로 데이터를 보낼 수 있습니다.** 우리 팀 코드만 실행한다면 위험이 작지만, 오염된 오픈 소스 라이브러리나 AI 에이전트가 만든 코드처럼 믿을 수 없는 코드가 섞이면 세 경로를 모두 막아야 합니다. 이 예제에서 root로 도는 것은 `agent.py`와 dockerd뿐이고, 테스트 대상 코드는 compose가 띄운 일반 컨테이너에서 uid 1000으로 실행됩니다.

### 자격 증명: 에이전트가 막습니다

세션 안에서 닿는 자격 증명은 두 가지입니다.

| 출처 | 내용 | 막기 전 |
|---|---|---|
| 인스턴스 메타데이터 서비스(169.254.169.254) | capacity provider 인스턴스 역할 | 에이전트와 호스트 네트워크 컨테이너에서 받을 수 있음(bridge 컨테이너는 IMDSv2 홉 제한으로 막힘) |
| 런타임 메타데이터 엔드포인트(`AWS_EC2_METADATA_SERVICE_ENDPOINT`, 기본 게이트웨이의 세션별 포트) | 런타임 **실행 역할** | 에이전트와 모든 컨테이너에서 받을 수 있음(홉 제한이 적용되지 않음) |

`engine`은 dockerd가 준비되면 다음 규칙을 넣고, 넣은 뒤 다시 확인합니다.

- 두 출처로 가는 연결을 `OUTPUT`(에이전트, 호스트 네트워크 컨테이너)과 `DOCKER-USER`(나머지 컨테이너)에서 거부합니다. 기본 게이트웨이는 기본 경로이기도 해서, 실행 역할 엔드포인트 포트로 가는 새 연결만 막습니다.
- 컨테이너 네트워크에서 에이전트의 8080 포트로 오는 연결을 거부합니다. 테스트 대상 코드가 에이전트에 직접 `down`이나 `registry_login`을 보내지 못하게 하기 위해서입니다.
- IPv6 메타데이터 주소(`fd00:ec2::254`)도 가능하면 막습니다.

규칙이 하나라도 빠지면 `up`과 `test`가 실행을 거부합니다(fail closed). 이 하네스는 자기 AWS 자격 증명이 필요 없어 둘 다 막을 수 있습니다. 에이전트 코드가 실행 역할로 AWS를 호출해야 한다면 `LAB_BLOCK_METADATA=0`으로 끄고 `DOCKER-USER` 쪽만 막도록 바꾸세요. 컨테이너를 탈출해 root를 얻은 코드는 규칙을 지울 수 있으므로, 마지막 방어선은 역할 권한입니다. 실행 역할에는 이미지 받기와 로그 쓰기처럼 실제로 쓰는 권한만 주세요.

### 네트워크: 필요한 곳만 허용합니다

이 예제는 아웃바운드를 제한하지 않습니다. 운영 환경에서는 테스트 세션이 갈 수 있는 곳을 **레지스트리, 연동할 내부 테스트 서버, 꼭 필요한 외부 서비스**로 한정하고 나머지는 막으세요.

- **아웃바운드**: capacity provider 보안 그룹을 VPC 엔드포인트(ECR, S3)와 테스트 서버의 주소·포트로 좁히거나, NAT 앞에 AWS Network Firewall을 두고 도메인 허용 목록을 적용합니다. 이미지는 ECR pull-through cache로 미러링하면 외부 레지스트리로 나갈 필요가 없습니다.
- **내부망**: 막을 대상은 내부망 전체가 아니라 운영 리소스입니다. 테스트 전용 VPC나 서브넷에서 실행하고, 테스트 서버로 가는 경로와 보안 그룹 규칙만 여세요. 가장 확실하게는 테스트 전용 AWS 계정과 SCP로 영향 범위를 그 계정 안에 가둡니다.

### 그 밖의 참고

- **제어 평면 권한**: `PRIVILEGED`를 설정하는 `CreateAgentRuntime`·`UpdateAgentRuntime`과, root로 셸 명령을 실행하는 `InvokeAgentRuntimeCommand`는 파이프라인 역할에만 허용하고 CloudTrail로 `privilegeMode` 변경을 감시하세요. `lab.py`가 만드는 받기 전용 역할도 팀에서 쓸 때는 파이프라인 역할만 맡을 수 있게 좁히세요.
- **공개 이미지의 기본 설정**: 공개 이미지는 관리 포트를 열어 두는 경우가 있습니다. `apache/kafka`는 기본으로 인증 없는 JMX를 모든 주소에 엽니다. 이 예제는 `KAFKA_JMX_OPTS`로 끄고, 모든 서비스를 자기 네트워크 네임스페이스에서 실행하며 포트를 게시하지 않습니다. 다른 오픈 소스 프로젝트로 바꿀 때도 확인하세요.
- **테스트 컨테이너가 쓰는 디렉터리**: 테스트 컨테이너는 볼륨의 프로젝트 사본에 쓸 수 있습니다. 에이전트는 root로 사본을 다시 만들 때 이전 사본을 지운 뒤 복사하고, JUnit 결과는 일반 파일만 읽습니다(심볼릭 링크, FIFO 제외).
- **STS 계정 확인은 `EndToEndTest` 안에만 있습니다.** 테스트 클래스를 추가할 때도 같은 확인을 거치게 하세요.
- **공급망**: 이미지는 다이제스트가 아닌 태그로 지정하고, AWS Emulator RPM은 `LTS/latest` 채널에서 받으며 GPG 서명을 확인하지 않습니다([확인 절차](https://docs.aws.amazon.com/emulator/latest/userguide/getting-started-linux.html)). Kafka는 Docker Hub에서 받고, Gradle 의존성 검증 파일도 없습니다. 운영 환경에서는 다이제스트와 에뮬레이터 버전을 고정하고, RPM 서명과 Gradle 의존성(`verification-metadata.xml`)을 검증하고, 이미지를 ECR로 미러링하세요.

## 비용과 정리

존재하는 동안 NAT 게이트웨이(`--subnets`를 쓰지 않은 경우)와 ECR 저장 비용이 청구되고, 실행 중인 세션마다 EC2 인스턴스와 EBS 볼륨이 청구되며, Runtime Instances는 EC2 비용에 AgentCore 관리 수수료를 더합니다. 중지된 세션도 삭제하기 전까지 EBS 볼륨 비용이 나옵니다. 시나리오는 끝나면 세션을 삭제하고, `cleanup`은 이 스크립트가 만든 세션, 런타임, capacity provider, ECR 리포지토리, 로그 그룹, 네트워크, IAM 역할을 삭제합니다. `--subnets`로 지정한 기존 네트워크는 삭제하지 않습니다. `cleanup`은 삭제할 때마다 상태 파일을 갱신하므로, 중간에 멈추면 출력된 원인을 해결한 뒤 다시 실행해 이어서 삭제하면 됩니다. `setup`이 중간에 실패해도 만든 리소스는 상태 파일에 남으니, 다시 `setup`하기 전에 `cleanup`을 실행하세요.

## 라이선스

MIT-0. 저장소 루트의 [LICENSE](../../LICENSE)를 참고하세요.
