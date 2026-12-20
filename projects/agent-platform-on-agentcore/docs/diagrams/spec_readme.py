"""README 의 구조 그림 다섯 장.

aws-diagram-design 스킬의 생성기로 다시 만든다:
    python3 <skill>/scripts/pygen/build.py docs/diagrams --out /tmp/readme-diag --langs ko --png --strict
만들어진 <slug>-ko.png 를 docs/images/<slug>.png 로 복사한다.
"""
from awsdiag import Canvas, min_node_w, text_w, LABEL_SIZE

H = 56
up4 = lambda v: int(-(-v // 4) * 4)


def width(*pairs):
    return up4(max(min_node_w(n, s, True, H) for n, s in pairs))


# --------------------------------------------------------------------------- 1. 전체 구성
def architecture():
    ac = [("Registry", "A2A · MCP · 스킬 카탈로그"), ("Runtime", "Strands 에이전트"), ("Harness", "코드 없는 에이전트"),
          ("Memory", "대화 · 세션 요약"), ("Policy", "Cedar · 팀별 툴 권한"), ("Evaluations", "품질 점수 · 실패 분석")]
    tools = [("Lambda 툴", "fetch_url · 시간 · 계산"), ("Code Interpreter", "코드 실행 샌드박스"), ("Browser", "웹 페이지 조작"),
             ("Web Search", "커넥터 · API 키 없음"), ("Knowledge Bases", "사내 문서 검색")]
    data = [("Amazon DynamoDB", "대화 · 사용량 · 권한 기록"), ("Amazon S3", "artifact · 지식 · 스킬"),
            ("Amazon CloudWatch", "지표 · 로그 · 알람"), ("AWS Cost Explorer", "기능별 청구 비용")]
    edge = [("ALB", "443 앱 · 8443 샌드박스"), ("web", "Next.js · Fargate"), ("server", "FastAPI · Fargate"),
            ("Amazon Cognito", "User Pool · 로그인"), ("Claude 모델", "global 추론 프로파일"), ("Guardrails", "모든 모델 호출에 적용")]
    W = width(*ac, *tools, *data, *edge); G = 56
    col = [280 + i * (W + G) for i in range(4)]
    right = col[3] + W
    c = Canvas(right + 24 + 24 + 40, 960, "architecture", "전체 구성",
               "ALB 에 연결된 web 과 server 가 AgentCore Runtime 과 Harness 를 호출하고, 둘은 같은 Gateway 로 툴을 쓰며, "
               "모델은 Amazon Bedrock, 상태는 DynamoDB 와 S3 에 둔다", "ko")
    c.zone(232, 40, right + 48 - 232, 880, "AWS Cloud", kind="cloud")
    # 바깥: 사용자, Entra
    c.node(40, 120, 152, H, "사용자", "브라우저", icon="User", kind="input")
    c.node(40, 232, 152, H, "Entra ID", "OIDC · 선택", icon="azure", kind="external")
    c.path(c.vline(116, 176, 232), dashed=True); c.label(132, 209, "로그인", anchor="start")
    c.path(c.hline(192, 148, col[0]), style="link"); c.label(236, 136, "HTTPS")
    # VPC
    c.zone(256, 80, col[2] + W + 24 - 256, 120, "VPC", kind="vpc")
    c.node(col[0], 120, W, H, *edge[0], icon="ALB")
    c.node(col[1], 120, W, H, *edge[1], icon="ECS")
    c.node(col[2], 120, W, H, *edge[2], icon="ECS")
    c.path(c.hline(col[0] + W, 148, col[1]))
    c.path(c.hline(col[1] + W, 148, col[2])); c.label(col[1] + W + G / 2, 136, "/api")
    c.node(col[3], 120, W, H, *edge[3], icon="Cognito", kind="security")
    c.path(c.hline(col[2] + W, 148, col[3])); c.label(col[2] + W + G / 2, 136, "JWKS")
    # AgentCore
    c.zone(256, 272, right + 24 - 256, 216, "Amazon Bedrock AgentCore", icon="AgentCore")
    A, B = 312, 408
    c.node(col[0], A, W, H, *ac[3], icon="AgentCoreMemory", kind="store")
    c.node(col[1], A, W, H, *ac[1], icon="AgentCoreRuntime")
    c.node(col[2], A, W, H, *ac[2], icon="AgentCoreRes")
    c.node(col[3], A, W, H, *ac[0], icon="AgentCoreRes")
    c.node(col[0], B, W, H, *ac[4], icon="AgentCorePolicy", kind="security")
    gw_w = col[2] + W - col[1]
    c.node(col[1], B, gw_w, H, "Gateway", "모든 툴의 MCP 입구 · AWS_IAM · 사용자 권한 확인", icon="AgentCoreGateway", kind="focal")
    c.node(col[3], B, W, H, *ac[5], icon="AgentCoreEvaluations")
    sc = col[2] + W // 2                         # server 아래 세 갈래
    rt, hn, rg = col[1] + W // 2, col[2] + W // 2, col[3] + W // 2
    c.path(c.elbow_vhv(sc - 44, 176, rt, A, mid=228), style="accent"); c.label((rt + sc - 44) / 2, 216, "InvokeAgentRuntime")
    c.path(c.vline(sc, 176, A), style="accent"); c.label(sc + 16, 298, "InvokeHarness", anchor="start")
    c.path(c.elbow_vhv(sc + 44, 176, rg, A, mid=252)); c.label((sc + 44 + rg) / 2, 240, "검색 · 등록")
    c.path(c.hline(col[1], A + 28, col[0] + W))
    c.path(c.vline(rt, A + H, B)); c.label(rt + 16, B - 14, "SigV4", anchor="start")
    c.path(c.vline(hn, A + H, B)); c.label(hn + 16, B - 14, "SigV4", anchor="start")
    c.path(c.hline(col[1], B + 28, col[0] + W), dashed=True); c.label(col[0] + W + G / 2, B + 16, "판정")
    # 툴
    c.zone(256, 536, col[2] + W + 24 - 256, 216, "게이트웨이가 제공하는 툴")
    gx = col[1] + gw_w // 2
    c.path(c.vline(gx, B + H, 536)); c.label(gx + 16, 518, "tools/call", anchor="start")
    icons = ["Lambda", "AgentCoreCodeInterpreter", "AgentCoreBrowser", "Internet", "Bedrock"]
    for i, (t, ic) in enumerate(zip(tools, icons)):
        c.node(col[i % 3], 576 + 96 * (i // 3), W, H, *t, icon=ic)
    # 모델
    c.zone(col[3] - 24, 536, W + 48, 216, "Amazon Bedrock", icon="Bedrock")
    c.path(c.vline(rg, 488, 536), dashed=True); c.label(rg + 16, 518, "모델 호출", anchor="start")
    c.node(col[3], 576, W, H, *edge[4], icon="Bedrock")
    c.node(col[3], 672, W, H, *edge[5], icon="Bedrock", kind="security")
    # 데이터 · 운영
    c.zone(256, 776, right + 24 - 256, 120, "데이터 · 운영 (server 가 읽고 씀)")
    for i, (t, ic) in enumerate(zip(data, ["DynamoDB", "S3", "CloudWatch", "Arch_AWS-Cost-Explorer_48"])):
        c.node(col[i], 816, W, H, *t, icon=ic, kind="store")
    return c


# --------------------------------------------------------------------------- 2. 두 실행 경로
def execution_paths():
    c = Canvas(1248, 464, "execution-paths", "두 실행 경로",
               "server 가 Runtime 또는 Harness 를 호출하고 두 경로의 이벤트를 하나의 SSE 로 바꿔 브라우저에 보내며, "
               "두 경로는 같은 Gateway 로 툴을 쓴다", "ko")
    T = 56
    c.node(40, T, 152, H, "사용자", "브라우저", icon="User", kind="input")
    c.node(256, T, 176, H, "web", "Next.js 프록시", icon="ECS")
    c.node(496, T, 256, H, "server", "두 경로의 이벤트를 정규화", icon="ECS", kind="focal")
    for x1, x2, up, down in ((192, 256, "HTTPS", "SSE"), (432, 496, "/api", "SSE")):
        c.path(c.hline(x1, T + 20, x2)); c.label((x1 + x2) / 2, T + 8, up)
        c.path(c.hline(x2, T + 36, x1), style="accent", dashed=True); c.label((x1 + x2) / 2, T + 55, down)
    yc, yr, top = 148, 172, 248
    c.zone(40, 208, 560, 120, "경로 A · 코드 배포")
    c.zone(648, 208, 560, 120, "경로 B · 코드 없는 조합")
    c.node(64, top, 236, H, "AgentCore Runtime", "Strands 컨테이너", icon="AgentCoreRuntime")
    c.node(340, top, 236, H, "AgentCore Memory", "최근 대화 · 세션 요약", icon="AgentCoreMemory", kind="store")
    c.node(672, top, 236, H, "샌드박스 (microVM)", "내장 툴 · 스킬 · 결과 파일", icon="AgentCoreCodeInterpreter", kind="store")
    c.node(948, top, 236, H, "AgentCore Harness", "프롬프트 · 모델 · 툴 조합", icon="AgentCoreRes")
    c.path(c.elbow_vhv(536, 112, 200, top, mid=yc), style="accent"); c.label(368, yc - 12, "InvokeAgentRuntime")
    c.path(c.elbow_vhv(224, top, 576, 112, mid=yr), dashed=True); c.label(400, yr + 19, "이벤트 스트림")
    c.path(c.elbow_vhv(712, 112, 1072, top, mid=yc), style="accent"); c.label(892, yc - 12, "InvokeHarness")
    c.path(c.elbow_vhv(1048, top, 672, 112, mid=yr), dashed=True); c.label(860, yr + 19, "이벤트 스트림")
    c.path(c.hline(300, top + 28, 340)); c.path(c.hline(948, top + 28, 908))
    c.path(c.vline(140, top + H, 368)); c.label(156, 354, "SigV4", anchor="start")
    c.path(c.vline(1108, top + H, 368)); c.label(1124, 354, "SigV4", anchor="start")
    c.node(64, 368, 1120, H, "AgentCore Gateway", "Lambda 툴 · 내장 툴 · Knowledge Bases 를 하나의 MCP 입구로 노출 · AWS_IAM", icon="AgentCoreGateway")
    return c


# --------------------------------------------------------------------------- 3. Harness 조합
def harness_compose():
    w_web = width(("web", "/harness 조합 화면")); w_srv = width(("server", "조합 요청 검증 · 등록"), ("AgentCore Registry", "MCP · 스킬 · KB 재료"))
    w_c = width(("Runtime", "함께 생기는 실행 환경"), ("Memory", "관리형 요약 전략"))
    x_web = 280; x_srv = x_web + w_web + 40
    zx = x_srv + w_srv + 104; x_h = zx + 24; w_h = 2 * w_c + 40
    c = Canvas(x_h + w_h + 24 + 24 + 40, 392, "harness-compose-flow", "Harness 조합",
               "server 가 Registry 의 재료로 CreateHarness 를 호출하고 만들어진 harness 를 A2A 레코드로 Registry 에 다시 등록한다", "ko")
    c.zone(232, 40, x_h + w_h + 48 - 232, 312, "AWS Cloud", kind="cloud")
    y1, y2 = 120, 248
    c.node(40, y1, 152, H, "사용자", "브라우저", icon="User", kind="input")
    c.node(x_web, y1, w_web, H, "web", "/harness 조합 화면", icon="ECS")
    c.node(x_srv, y1, w_srv, H, "server", "조합 요청 검증 · 등록", icon="ECS")
    c.node(x_srv, y2, w_srv, H, "AgentCore Registry", "MCP · 스킬 · KB 재료", icon="AgentCoreRes", kind="store")
    c.path(c.hline(192, y1 + 28, x_web), style="link"); c.label(236, y1 + 16, "HTTPS")
    c.path(c.hline(x_web + w_web, y1 + 28, x_srv))
    a, b = x_srv + w_srv // 3, x_srv + 2 * w_srv // 3
    c.path(c.vline(a, y1 + H, y2)); c.label(a - 16, 218, "재료 조회", anchor="end")
    c.path(c.vline(b, y1 + H, y2), style="accent", dashed=True); c.label(b + 16, 218, "A2A 등록", anchor="start")
    c.zone(zx, 80, w_h + 48, 248, "Amazon Bedrock AgentCore", icon="AgentCore")
    c.node(x_h, y1, w_h, H, "Harness", "프롬프트 · 모델 · 툴 · 스킬 · 메모리", icon="AgentCoreRes", kind="focal")
    c.path(c.hline(x_srv + w_srv, y1 + 28, x_h), style="accent"); c.label((x_srv + w_srv + x_h) / 2, y1 + 16, "CreateHarness")
    c.node(x_h, y2, w_c, H, "Runtime", "함께 생기는 실행 환경", icon="AgentCoreRuntime")
    c.node(x_h + w_c + 40, y2, w_c, H, "Memory", "관리형 요약 전략", icon="AgentCoreMemory", kind="store")
    for x in (x_h + w_c // 2, x_h + w_c + 40 + w_c // 2):
        c.path(c.vline(x, y1 + H, y2), dashed=True)
    c.label(x_h + w_c // 2 + 16, 218, "AWS 가 함께 생성", anchor="start")
    return c


# --------------------------------------------------------------------------- 시퀀스 공통
def actors(c, items, x0, step, w, bottom):
    xs = [x0 + i * step for i in range(len(items))]
    for x, (name, sub, icon, kind) in zip(xs, items):
        c.lifeline(x, 96, bottom)
        c.node(x - w // 2, 40, w, H, name, sub, icon=icon, kind=kind)
    return xs


def msg(c, xs, y, i, j, text, style="default", dashed=False):
    c.path(c.hline(xs[i], y, xs[j]), style=style, dashed=dashed)
    c.label((xs[i] + xs[j]) / 2, y - 10, text)


def loop_frame(c, x, y, w, h, guard):
    c.zones.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="4" fill="rgba(35,47,62,0.03)" stroke="rgba(35,47,62,0.28)" stroke-width="1"/>'
                   f'<rect x="{x}" y="{y}" width="52" height="20" rx="2" fill="#FFFFFF" stroke="rgba(35,47,62,0.28)" stroke-width="1"/>')
    c.note(x + 26, y + 14, "LOOP", size=10)
    c.note(x + 64, y + 14, guard, anchor="start", size=12)


# --------------------------------------------------------------------------- 4. 채팅 한 턴
def chat_turn():
    items = [("브라우저", "web · Next.js", "User", "input"), ("server", "FastAPI", "ECS", "step"),
             ("DynamoDB · S3", "상태 · 권한 · 파일", "DynamoDB", "store"), ("Runtime · Harness", "AgentCore", "AgentCoreRuntime", "step"),
             ("Gateway", "사용자 확인 Lambda", "AgentCoreGateway", "step"), ("Amazon Bedrock", "Claude · Guardrails", "Bedrock", "step")]
    S, y0 = 48, 152
    c = Canvas(1304, y0 + 12 * S + 24, "chat-turn-sequence", "채팅 요청 한 번의 흐름",
               "server 가 토큰과 소유권을 확인하고 권한 기록을 저장한 뒤 에이전트를 호출하고, 에이전트 루프의 툴 호출은 Gateway 의 사용자 확인을 거치며, "
               "결과는 하나의 SSE 로 브라우저에 돌아온다", "ko")
    xs = actors(c, items, 132, 208, 196, c.h - 32)
    y = lambda n: y0 + n * S
    msg(c, xs, y(0), 0, 1, "POST …/runs/stream · JWT", style="link")
    msg(c, xs, y(1), 1, 2, "소유권 · 고정된 레코드 확인")
    msg(c, xs, y(2), 1, 2, "권한 기록 발급 · 60초 수명")
    msg(c, xs, y(3), 1, 3, "InvokeAgentRuntime / InvokeHarness · 확인 키", style="accent")
    loop_frame(c, xs[2] - 32, y(4) - 36, xs[5] - xs[2] + 64, 4 * S + 56, "에이전트 루프")
    msg(c, xs, y(4), 3, 5, "모델 호출 · Guardrail 적용")
    msg(c, xs, y(5), 5, 3, "텍스트 · 리즈닝 · 툴 호출", dashed=True)
    msg(c, xs, y(6), 3, 4, "tools/call · SigV4 + 확인 키")
    msg(c, xs, y(7), 4, 2, "권한 기록 확인 · 호출 기록")
    msg(c, xs, y(8), 4, 3, "툴 결과", dashed=True)
    msg(c, xs, y(9), 3, 1, "이벤트 스트림", dashed=True)
    msg(c, xs, y(10), 1, 0, "정규화된 SSE", style="accent")
    msg(c, xs, y(11), 1, 2, "권한 기록 삭제 · 메시지 · 사용량 저장")
    return c


# --------------------------------------------------------------------------- 5. MCP Apps
def mcp_apps():
    items = [("브라우저", "호스트 화면", "User", "input"), ("server", "릴레이", "ECS", "step"),
             ("에이전트", "AgentCore", "AgentCoreRuntime", "step"), ("MCP 서버", "앱 제공", "api", "external"),
             ("샌드박스", "다른 출처", "desktop", "external")]
    S, y0 = 48, 152
    c = Canvas(940, y0 + 10 * S + 24, "mcp-apps-sequence", "MCP Apps 메시지 흐름",
               "앱 툴이 호출되면 server 가 앱의 HTML 을 읽어 오고, 브라우저가 별도 출처의 iframe 에 마운트한 뒤 앱과 메시지를 주고받는다", "ko")
    xs = actors(c, items, 118, 176, 156, c.h - 32)
    y = lambda n: y0 + n * S
    msg(c, xs, y(0), 0, 1, "POST …/runs/stream", style="link")
    msg(c, xs, y(1), 1, 2, "에이전트 호출")
    msg(c, xs, y(2), 2, 3, "tools/call · 앱 툴")
    msg(c, xs, y(3), 1, 0, "mcpApp 이벤트", style="accent")
    msg(c, xs, y(4), 1, 3, "resources/read")
    msg(c, xs, y(5), 3, 1, "HTML + _meta.ui", dashed=True)
    msg(c, xs, y(6), 0, 4, "iframe 마운트 · hostContext", style="accent")
    msg(c, xs, y(7), 4, 0, "ui/message", dashed=True)
    msg(c, xs, y(8), 0, 1, "사용자 메시지로 제출")
    msg(c, xs, y(9), 4, 0, "ui/update-model-context", dashed=True)
    return c


def build(lang):
    return [(c.slug, c) for c in (architecture(), execution_paths(), harness_compose(), chat_turn(), mcp_apps())]
