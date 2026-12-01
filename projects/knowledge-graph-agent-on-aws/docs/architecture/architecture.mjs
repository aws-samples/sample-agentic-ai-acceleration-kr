// Deployed architecture of knowledge-graph-agent-on-aws (as verified in the deploy test).
// Render (from the project root):
//   node <excalidraw-arch plugin>/bin/draw.mjs docs/architecture/architecture.mjs --out docs/architecture
//
// Main flow (blue, one centre line): caller -> AgentCore Runtime (Strands agent) -> runtime ENI
// in the VPC -> Amazon Neptune. Model calls leave the ENI through the bedrock-runtime interface
// endpoint. Secondary flows (grey dashed): image pull, logs, SSM, the Neptune bulk load from S3,
// and the bring-your-own-data path from the operator's laptop. The VPC has no internet gateway
// and no NAT: every AWS service is reached through a VPC endpoint.
export const options = { preset: "doc", locales: ["en", "ko"] };

export default function (d, { t, box }) {
  const ROW = 735; // main flow centre line
  const YS = 270; // regional services row (outside the VPC)
  const YE = 530; // interface endpoint row (inside the VPC)
  const YB = 910; // bastion / S3 gateway endpoint row
  const YD = 1100; // bring-your-own-data row (below the VPC)
  const COL = { bedrock: 1110, ecr: 1270, logs: 1430, ssm: 1590 };

  // ── frames ──────────────────────────────────────────────────────────────
  d.awsCloud(360, 140, 1450, 1050);
  d.region(380, 180, 1410, 990, { title: t("AWS Region (us-east-1)", "AWS 리전 (us-east-1)") });
  d.vpc(760, 370, 1030, 650);
  d.note(860, 386, t("no internet gateway · no NAT", "인터넷 게이트웨이 · NAT 없음"));
  d.privateSubnet(780, 415, 990, 585, { title: t("Private subnets · 2 AZs", "프라이빗 서브넷 · AZ 2개") });

  // ── regional services (reached only through VPC endpoints) ─────────────
  const bedrock = d.iconAt("Arch_Amazon-Bedrock_64", COL.bedrock, YS, { title: "Amazon Bedrock", sub: "Claude Opus 5.5" });
  const ecr = d.iconAt("Arch_Amazon-Elastic-Container-Registry_64", COL.ecr, YS, { title: "Amazon ECR", sub: t("agent image", "에이전트 이미지") });
  const cw = d.iconAt("Arch_Amazon-CloudWatch_64", COL.logs, YS, { title: ["Amazon", "CloudWatch"], sub: "Logs" });
  const ssm = d.iconAt("Arch_AWS-Systems-Manager_64", COL.ssm, YS, { title: ["AWS Systems", "Manager"] });

  // ── interface endpoints ──────────────────────────────────────────────────
  d.group(800, 450, 950, 180, {
    icon: "Arch_Amazon-Virtual-Private-Cloud_32",
    title: t("Interface VPC endpoints", "인터페이스 VPC 엔드포인트"),
  });
  const epBedrock = d.iconAt("Res_Amazon-VPC_Endpoints_48", COL.bedrock, YE, { title: "bedrock-runtime" });
  const epEcr = d.iconAt("Res_Amazon-VPC_Endpoints_48", COL.ecr, YE, { title: "ecr.api · ecr.dkr" });
  const epLogs = d.iconAt("Res_Amazon-VPC_Endpoints_48", COL.logs, YE, { title: "logs" });
  const epSsm = d.iconAt("Res_Amazon-VPC_Endpoints_48", COL.ssm, YE, { title: ["ssm · ssmmessages", "ec2messages"] });
  d.connect(epBedrock, bedrock);
  d.connect(ecr, epEcr, { secondary: true });
  d.note(COL.ecr + 10, 421, t("image pull", "이미지 pull"));
  d.connect(epLogs, cw, { secondary: true });
  d.note(COL.logs + 10, 421, t("logs", "로그"));
  d.connect(epSsm, ssm, { secondary: true });
  d.note(COL.ssm + 10, 421, t("bastion mgmt", "bastion 관리"));

  // ── caller -> AgentCore Runtime -> ENI -> Neptune (the main flow) ────────
  const caller = d.iconAt("Res_Client_48_Light", 160, ROW, { title: t("Caller", "호출자"), sub: t("app · CLI", "앱 · CLI") });
  const rt = d.group(410, 610, 300, 250, { icon: "Arch_Amazon-Bedrock-AgentCore_32", title: "AgentCore Runtime" });
  d.note(rt.x + 18, rt.y + 46, t("one microVM per session", "세션마다 microVM 하나"));
  const agent = d.rect(445, ROW - 34, 230, 68, { label: ["Strands agent", t("kgagent tools", "kgagent tool")] });
  d.chip(560, 815, 190, 30, t("graph.yaml spec", "graph.yaml spec"));
  d.connect(caller, agent);
  d.note(272, ROW - 52, ["InvokeAgentRuntime", "SigV4"], { align: "center" });

  d.securityGroup(960, 650, 300, 160, { title: t("Agent SG", "에이전트 SG") });
  const eni = d.iconAt("Res_Amazon-VPC_Elastic-Network-Interface_48", COL.bedrock, ROW, {
    title: t("Runtime ENI", "Runtime ENI"),
    sub: t("egress only", "아웃바운드 전용"),
  });
  d.connect(agent, eni);
  d.note(860, ROW - 30, t("VPC mode", "VPC 모드"), { align: "center" });
  d.connect(eni, box(COL.bedrock - 1, 450, 2, 180)); // into the endpoint group, under bedrock-runtime
  d.note(COL.bedrock + 12, 660, t("HTTPS 443", "HTTPS 443"));

  const neptune = d.iconAt("Arch_Amazon-Neptune_64", COL.logs, ROW, { title: "Amazon Neptune", sub: t("IAM auth", "IAM 인증") });
  d.connect(eni, neptune);
  d.note(1345, ROW - 52, ["openCypher", "SigV4 · 8182"], { align: "center" });

  // ── bulk load and operator access (secondary) ────────────────────────────
  const bastion = d.iconAt("Res_Amazon-EC2_Instance_48", COL.logs, YB, { title: "Bastion", sub: t("SSM only · no inbound", "SSM 전용 · 인바운드 없음") });
  d.connect(bastion, neptune, { secondary: true });
  d.note(COL.logs + 12, 840, t("/loader · 8182", "/loader · 8182"));

  const s3gw = d.iconAt("Res_Amazon-VPC_Endpoints_48", 1660, YB, { title: ["S3 gateway", t("endpoint", "엔드포인트")] });
  const bucket = d.iconAt("Res_Amazon-Simple-Storage-Service_Bucket_48", 1660, YD, { title: "Amazon S3", sub: t("bulk-load bucket", "벌크 로드 버킷") });
  d.connect(bucket, s3gw, { secondary: true });
  d.connect(s3gw, neptune, { secondary: true, via: "vh" });
  d.note(1560, ROW - 30, t("bulk load", "벌크 로드"), { align: "center" });

  const csv = d.iconAt("Res_Documents_48_Light", 60, YD, { title: t("Your CSVs", "보유 CSV"), sub: "+ graph.yaml" });
  const laptop = d.iconAt("Res_Client_48_Light", 200, YD, { title: t("Operator", "운영자"), sub: "kgagent ingest" });
  d.connect(csv, laptop, { secondary: true });
  d.connect(laptop, bucket, { secondary: true });
  d.note(980, YD - 30, t("aws s3 sync · Neptune bulk-load CSVs", "aws s3 sync · Neptune 벌크 로드 CSV"), { align: "center" });
  d.connect(laptop, bastion, { secondary: true, via: "vh" });
  d.note(570, YB - 30, t("SSM port-forward (validate · test)", "SSM 포트 포워딩 (검증 · 테스트)"), { align: "center" });

  d.legend(360, 1215, [
    { kind: "flow", text: t("A question: request, model call, graph query", "질문 처리: 요청 · 모델 호출 · 그래프 조회") },
    { kind: "secondary", text: t("Image pull · logs · data load · operator access", "이미지 pull · 로그 · 데이터 적재 · 운영자 접근") },
  ]);
}
