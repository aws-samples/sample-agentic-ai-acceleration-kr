# Knowledge Graph Agent on AWS

*[English README](README.md)*

**여러분의 knowledge graph** 위에서 자연어 질문에 답하는 [Strands Agents](https://strandsagents.com)
에이전트입니다. 데이터를 `graph.yaml` 하나에 기술하고, 데이터를 적재한 뒤(또는 이미 있는
그래프를 지정한 뒤) 질문하면 됩니다. 예: "ledger-service가 다운되면 어디가 영향을 받나?",
"runbook이 없는 tier-1 서비스는?", "결제 사업부의 팀별 장애 건수는?".

코드 변경 없이 로컬에서는 **Neo4j**, 프로덕션에서는 **Amazon Neptune** 위에서 동작하고,
**Amazon Bedrock** 모델을 사용하며, **Amazon Bedrock AgentCore Runtime**에 배포됩니다.

> ⚠️ **샘플 코드입니다.** 학습과 참조를 위한 코드입니다. 프로덕션에 사용하기 전에 IAM 범위,
> 네트워크 노출, 비용, 데이터 처리 방식을 검토하세요. 함께 제공되는 데이터셋은 전부 가상의
> 데이터입니다.

## 왜 그래프 에이전트인가, 왜 이런 설계인가

Text-to-Cypher만으로는 실제 그래프에서 예측 가능한 방식으로 실패합니다. scope 필터(retired
레코드)를 빠뜨리고, 해당 label에 없는 property로 필터링하며(아무 경고 없이 0행 반환), 한 엔진은
받아들이지만 다른 엔진은 거부하는 쿼리를 작성하고, 거대한 결과 집합을 context에 그대로 쏟아
넣습니다. 이 에이전트는 읽기 전용 Cypher fallback 앞에 소수의 **범용적이고 spec 기반으로
동작하는 그래프 tool**을 둡니다.

| Tool | 용도 |
|---|---|
| `search_nodes(keyword, label)` | 진입점 — 여러 label에 걸친 순위화된 키워드 매칭(구문 → 단어 → 동의어) |
| `get_node(node_id)` | property와 relationship 개수를 반환해 모델이 무엇을 확장할지 판단할 수 있게 함 |
| `get_neighbors(node_id, relationship, direction, …)` | 1 hop 탐색, 페이지네이션, edge property 포함 |
| `traverse(node_id, relationship, direction, max_depth)` | 체인 탐색: 의존성, 선수 조건(prerequisite), 영향 범위(blast radius) — hop별로 그룹화 |
| `find_paths(from_id, to_id)` | 두 노드 사이의 최단 연결 |
| `count_nodes(label, group_by, filters, connected_to)` | Cypher를 직접 작성하지 않고 scope가 적용된 개수와 분류별 집계 |
| `navigate` / `get_subtree` | 계층 탐색과 한 번의 호출로 수행하는 rollup(spec이 hierarchy를 선언한 경우) |
| *여러분의 `query_tools`* | `graph.yaml`에 테스트된 Cypher로 담아 둔 도메인 질문 |
| `run_readonly_cypher(query)` | multi-hop 집계와 순위 질문을 위한 fallback |

모든 tool은 spec의 retired 레코드 필터를 스스로 적용하고, 더 깊이 탐색할 수 있도록 ID가 포함된
요약을 반환하며, Neptune과 Neo4j가 모두 받아들이는 openCypher 부분집합 안에서만 동작합니다.

이 설계는 AWS 기술 블로그에 소개된 프로덕션 그래프 에이전트
([1부](https://aws.amazon.com/ko/blogs/tech/woongjin-ai-ready-data-semantic-layer-part-1/),
[2부](https://aws.amazon.com/ko/blogs/tech/woongjin-ai-ready-data-graph-agent-part-2/))를 바탕으로,
어떤 그래프든 연결할 수 있도록 일반화한 것입니다. 골든셋 우선 설계, 코드로 강제하는 scope 규칙,
progressive disclosure, 구조적으로 보장하는 읽기 전용, 검증된 prompt caching, 예산 상한, 기본적으로
비공개인 배포 등 그 바탕이 된 19가지 원칙은 [docs/design-principles.ko.md](docs/design-principles.ko.md)에
정리되어 있습니다.

## 아키텍처

![배포 아키텍처: 호출자, VPC 모드의 AgentCore Runtime, Amazon Neptune, VPC 엔드포인트를 통한 Amazon Bedrock](docs/architecture/architecture.ko.png)

AWS 배포 구성입니다([docs/deploy.md](docs/deploy.md)에서 검증). 에이전트 내부 구조는 다음과 같습니다.

```
            graph.yaml  (labels, relationships, filters, hierarchy, query tools, examples)
                │
     ┌──────────┼──────────────────────────────┐
     ▼          ▼                              ▼
  ingest     system prompt (static, cached)   tools (generic + spec query tools)
  CSV → Neo4j / Neptune bulk files                 │
                                                   ▼
  Strands Agent ── Bedrock (Claude) ──────► GraphBackend (read-only guard, row caps, timeouts)
  (max-tokens retry, tool budget,                  ├── Neo4j (Bolt)            local / eval
   cache-safe conversation manager)                └── Amazon Neptune (SigV4)  production
```

```
kgagent/
├── spec/        graph.yaml model + loader, introspect (draft a spec), check (validate vs live graph)
├── ingest/      CSV → typed records → Neo4j loader / Neptune bulk-load CSVs
├── tools/       search, explore, aggregate, hierarchy, spec query tools, Cypher fallback
├── prompts/     system.md (instructions) + schema rendered from the spec
├── backend/     GraphBackend ABC, Neo4j, Neptune (SigV4), read-only guard
├── core/        config, SessionBuilder, conversation manager, guardrails
├── cli.py       kgagent validate | ingest | introspect | prompt | ask | chat
└── app.py       AgentCore Runtime entrypoint
datasets/anycompany-ops/   fictional sample: CSVs + graph.yaml + generator
evals/                     Strands Evals harness + verified cases for the sample
infra/                     CloudFormation (VPC, Neptune, bastion, AgentCore access) + loader
```

## 빠른 시작 (로컬, 약 5분)

요구 사항: Python 3.10 이상, Docker 또는 [Finch](https://github.com/runfinch/finch),
Claude에 대한 Amazon Bedrock 액세스 권한이 있는 AWS 자격 증명.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[evals,runtime]"
cp .env.example .env && set -a && . ./.env && set +a

docker compose up -d                       # or: finch compose up -d   (Neo4j on localhost)

kgagent validate --data                    # check the sample spec and its CSVs
kgagent ingest                             # load them into Neo4j
kgagent validate --graph                   # spec vs live graph; runs examples + query tools

kgagent ask --trace "If config-service fails, which tier-1 services are affected?"
kgagent chat
```

`.env`의 `GRAPH_SPEC`이 명령들이 `datasets/anycompany-ops/graph.yaml`을 사용하도록 지정합니다.
다른 spec을 사용하려면 `--spec`을 전달하세요.

## 자체 데이터 연결하기

데이터가 있는 위치에 맞는 경로를 선택하세요.

### A. 일반 CSV / 테이블 export → 그래프

1. `datasets/anycompany-ops/graph.yaml`을 CSV 파일 옆에 복사합니다.
2. 각 엔티티마다 `source: {file, key}` 블록을 가진 `nodes:` 항목을 추가하고, 각 연결(foreign
   key 컬럼 또는 join 테이블)마다 `source: {file, from_key, to_key}`를 가진 `relationships:`
   항목을 추가합니다. property를 매핑하고, 컬럼 이름은 `column:`으로 바꿉니다.
3. retired / soft-delete된 레코드는 `active:`로 표시하고, 각 relationship의 `description`에
   방향이 무엇을 의미하는지 적습니다.
4. 검증하고 적재합니다.

   ```bash
   kgagent validate --spec my/graph.yaml --data          # missing columns, bad types, dangling edges
   kgagent ingest   --spec my/graph.yaml                 # → local Neo4j
   kgagent ingest   --spec my/graph.yaml --target neptune-bulk --out build/bulk   # → Neptune
   ```

### B. 이미 Neo4j 또는 Neptune에 있는 데이터 → spec

```bash
kgagent introspect --out my/graph.yaml          # samples labels, relationships, properties
# edit the TODOs: descriptions, name/search properties, suggested active filters
kgagent validate --spec my/graph.yaml --graph
```

노드에는 문자열 identity property가 필요합니다(기본값은 `_id`이며, 자체 property를 사용하려면
`id_property`를 설정하세요).

### C. 품질 높이기

- 데이터에 포함 관계 트리가 있다면 `hierarchy:`를 추가합니다(org → team → service,
  course → module → lesson, region → site → device).
- 사용자가 가장 자주 묻는 질문 3–5개를 `query_tools`로 만듭니다.
- Cypher로만 답할 수 있는 질문에는 검증된 `examples:`를 추가합니다.
- 케이스마다 `golden_cypher`를 하나씩 가진 eval 케이스를 작성하고, eval을 실행합니다(아래 참고).

필드 레퍼런스: [docs/graph-spec.md](docs/graph-spec.md).

## 평가

```bash
GRAPH_SPEC=datasets/anycompany-ops/graph.yaml pytest evals/test_output.py -s
pytest                          # unit tests; + integration tests when Neo4j has the sample loaded
python evals/verify_cases.py    # re-run each case's golden_cypher after a data change
```

샘플 데이터 기준 baseline(22개 케이스, 2026-11-30 측정, 에이전트
`global.anthropic.claude-opus-5-5`, judge `global.anthropic.claude-sonnet-5`):

| 지표 | 로컬 Neo4j | Amazon Neptune |
|---|---|---|
| 검증된 답변 대비 fact recall (평균 / 0.8 이상인 케이스 비율) | 0.950 / 82% | 0.953 / 86% |
| tool 결과에 대한 faithfulness (평균 / 통과율) | 0.875 / 100% | 0.920 / 100% |
| Judge 오류 | 0 | 0 |
| 질문당 tool 호출 수 (평균) | 1.6 | 1.5 |
| prompt cache에서 제공된 입력 토큰 | 약 99.9% | 약 99.9% |

LLM judge 점수는 실행할 때마다 몇 포인트씩 달라집니다. 자체 데이터에 맞는 케이스 작성 방법은
[evals/README.md](evals/README.md)를 참고하세요.

## AWS에 배포

[docs/deploy.md](docs/deploy.md): private VPC, Neptune(IAM 인증), SSM 전용 bastion,
AgentCore VPC 액세스를 구성하는 CloudFormation, bulk load, 검증용 SSM 터널, 컨테이너 빌드,
VPC 모드의 AgentCore Runtime을 다룹니다. public endpoint는 생성되지 않습니다. 이 절차 전체를
2026-11-30에 샘플 데이터셋으로 us-east-1에서 처음부터 끝까지 실행해 검증했습니다.

## 구성

모든 설정은 환경 변수로 지정합니다. [.env.example](.env.example)을 참고하세요.
backend 선택 우선순위: `GRAPH_BACKEND` → `NEPTUNE_ENDPOINT` 설정 여부 → Neo4j.

| 변수 | 기본값 | |
|---|---|---|
| `GRAPH_SPEC` | `graph.yaml` | graph spec 경로 |
| `LLM_MODEL_ID` | `global.anthropic.claude-opus-5-5` | Bedrock 모델 / inference profile |
| `LLM_MAX_TOKENS` | `16000` | 출력 상한(thinking 토큰도 포함) |
| `GRAPH_ROW_LIMIT` / `GRAPH_CYPHER_TIMEOUT_S` | `200` / `30` | 쿼리당 상한 |
| `KGAGENT_MAXTOKEN_RETRY` | `1` | 출력이 잘리면 간결하게 재시도 |
| `KGAGENT_TOOL_BUDGET` / `AGENT_MAX_TOOL_CALLS` | `0` / `20` | 턴당 tool 호출 상한(선택 사항) |

## 안전성

- **읽기 전용 이중 검사.** 쓰기 및 프로시저 절(`CREATE`, `MERGE`, `SET`, `DELETE`, `CALL`,
  `LOAD`, …)은 Cypher tool에서 거부되고, 모든 backend에서 한 번 더 거부됩니다. 주석과 문자열
  리터럴은 검사에서 제외되므로 일반 텍스트 때문에 잘못 차단되지 않습니다. spec query tool은
  spec을 로드할 때 검사됩니다. 데이터베이스 자격 증명도 읽기 전용으로 사용하세요.
- **범위 제한.** row limit이 주입되고 상한이 적용되며, 모든 쿼리에 timeout이 있고, multi-hop
  확장은 각 frontier의 크기를 제한합니다.
- **public endpoint 없음.** Neptune은 IAM 인증을 사용하는 VPC 전용 구성이며, AgentCore
  runtime은 SigV4로 호출합니다.
- **감사 가능.** 모든 그래프 쿼리는 JSON 한 줄(tool, 쿼리, 행 수, 잘림 여부, 지연 시간, 오류)로
  로그를 남깁니다.
- **최소한의 응답.** AgentCore entrypoint는 텍스트, tool 이름/입력, 최종 답변을 스트리밍하며,
  원시 tool 결과나 내부 객체는 내보내지 않습니다.

## 라이선스

MIT-0. 저장소의 [LICENSE](../../LICENSE)를 참고하세요.
