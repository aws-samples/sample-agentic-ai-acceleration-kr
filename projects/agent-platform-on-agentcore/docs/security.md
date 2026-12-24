# 보안 설계

인증부터 툴 호출까지 요청 한 번이 거치는 확인 단계와 알려진 한계입니다.

## 채팅 요청 한 번의 흐름

<p align="center">
  <img src="images/chat-turn-sequence.png" alt="채팅 요청 한 번 — server 가 권한 기록을 저장하고 에이전트를 호출하며, 루프 안의 툴 호출은 Gateway 의 사용자 확인을 거칩니다" width="900"><br>
  <sub>채팅 요청 한 번 — server 가 권한 기록을 저장하고 에이전트를 호출하며, 루프 안의 툴 호출은 Gateway 의 사용자 확인을 거칩니다</sub>
</p>

## 설계 원칙

- **인증** — Amazon Cognito User Pool 또는 Microsoft Entra ID(OIDC, Authorization Code +
  PKCE). 서버는 토큰의 `iss` 로 공급자를 구분해 각자의 JWKS 로 검증합니다.
- **사용자 식별** — 서버는 검증한 발급자와 `sub` 쌍을 플랫폼 ID(`p1-…`)로 바꿔 소유권·
  메모리·사용량·비용 한도의 키로 씁니다. 발급자가 다르면 `sub` 가 같아도 다른 사용자로 구분합니다.
- **인가** — 역할(admin/user)과 리소스 소유권은 서버에서 강제합니다. 스레드·지식 베이스는
  생성자만 읽고 쓰고, Registry 상태 변경·Harness 수정·운영·Settings 는 admin 입니다.
- **실행 대상 고정** — 어떤 런타임·모델로 실행할지는 서버가 Registry 레코드와 허용 목록으로
  정합니다. 브라우저가 보낸 ARN 이나 모델 ID 는 쓰지 않습니다.
- **팀 범위** — 게이트웨이 툴은 호출자 실행 역할을 AgentCore Policy 가 판정하므로 harness
  정의나 요청 바디로 우회할 수 없습니다. 서버가 만드는 팀 실행 역할은 고정 경로와
  permissions boundary 조건 아래에서만 만들어집니다.
- **툴 호출의 사용자 확인** — 게이트웨이의 사용자 확인 Lambda 가 `tools/call` 마다 권한 기록을
  대조합니다([4. 툴](features.md#4-툴--agentcore-gateway)). 차단된 사용자는 진행 중인 요청도 1분 안에
  취소됩니다.
- **모델 안전** — Bedrock Guardrail 의 콘텐츠 필터와 프롬프트 공격 차단이 기본이고, 민감
  정보 차단·마스킹(`guardrail_pii_*`), 금지 주제(`guardrail_denied_topics`), 지식 베이스
  답변의 근거 검사(`guardrail_grounding_threshold`)는 변수로 설정합니다.
- **네트워크와 전송** — `web`·`server` 는 프라이빗 서브넷에 있고 ALB 만 공개됩니다.
  인증서(`certificate_arn`)가 없으면 plan 이 실패하고, ALB 허용 대역(`alb_ingress_cidrs`)은
  설치할 때 정해야 하며, WAF 는 기본으로 활성화됩니다.
- **데이터 보호** — DynamoDB 테이블은 PITR 과 삭제 보호를 사용하고, artifact 공유는
  최대 1시간 뒤 만료되는 presigned URL 로만 합니다. 공유 링크의 HTML·SVG 는 실행되지 않고
  소스로 열립니다.

## 알려진 한계

- **쓰기 툴 권한은 admin 의 표시에 달려 있습니다.** 쓰기 툴을 읽기로 두면 플랫폼이 알아내지
  못합니다. 회수와 만료는 진행 중인 요청에 최대 20초 늦게 반영되고, `log_only` 에서는 기록만
  합니다.
- **게이트웨이를 거치지 않는 Harness 툴**(셸·파일 등 내장 툴, 네이티브 브라우저·코드
  인터프리터, 원격 MCP 서버)은 사용자 확인 대상이 아닙니다. 에이전트 단위 `allowedTools` 와
  실행 전 확인으로만 제한합니다.
- 셸을 쓸 수 있는 에이전트는 실행 역할의 자격 증명으로 AWS API 를 직접 호출할 수 있습니다. 이 호출은
  역할의 권한 경계로 제한합니다.
- 앱 빌더의 셸 명령은 허용된 모델을 직접 호출할 수 있고, 이 호출은 사용량 기록과 가드레일을
  거치지 않습니다([app-builder.md](app-builder.md#권한과-한계)).
- 같은 실행 역할을 쓰는 에이전트가 다른 세션의 세션 id 와 확인 키를 둘 다 알아내면 그 요청
  동안 그 사람의 권한으로 툴을 호출할 수 있습니다.
- Harness 가 `baggage` 로 세션 id 를 전달하는 것은 문서에 없는 동작입니다. 이 동작이 바뀌면 Harness 의
  게이트웨이 호출은 `enforce` 에서 거부되므로, 배포 후 Harness 호출의 `allow` 로그를
  확인합니다.
- 메모리의 `actor_id` 는 서버가 넘기는 값을 Runtime 이 검증 없이 사용합니다.
- 민감 정보 마스킹은 Harness 에이전트의 답변에만 적용됩니다. Runtime 에이전트는 Guardrail
  을 비동기로 실행해 마스킹이 적용되지 않으므로, 노출되면 안 되는 값은 차단(`guardrail_pii_block`)으로
  둡니다.

> [!IMPORTANT]
> 평문 HTTP 로 배포하려면 `allow_insecure_http = true` 를 직접 적어야 합니다. 신뢰하는 망의
> 짧은 데모에만 쓰고, 실제 사용자가 쓰는 배포는 ACM 인증서(`certificate_arn`)와
> 도메인(`public_host`)을 설정합니다. 웹의 `NEXT_PUBLIC_AUTH_DISABLED=true` 는 빌드할 때
> 들어가는 값이라 서버가 차단하지 못하므로 배포 빌드에 넣지 않습니다.
