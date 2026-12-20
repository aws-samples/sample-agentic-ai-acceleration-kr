#!/usr/bin/env python3
"""docker compose backend integration tests on Amazon Bedrock AgentCore Runtime Instances.

A PRIVILEGED container agent runs its own dockerd and starts Kafka, Redis and AWS Emulator with docker compose, then
runs the Java service's JUnit tests against them. Everything this script creates is recorded in
.lab_data/<region>/state.json (LAB_DIR overrides the directory) and removed by `cleanup`.

    python lab.py --region ap-northeast-2 setup        # VPC with NAT (or --subnets/--security-group), IAM, ECR, capacity provider
    python lab.py images                                # agent, AWS Emulator, test runner (amd64 + arm64)
    python lab.py runtimes                              # compose (PRIVILEGED), standard (STANDARD)
    python lab.py scenario compose                      # one session: engine, compose up (emulator built in session), tests x2
    python lab.py scenario scale --sessions 5 --prebuilt
    python lab.py capacity --instance-type m8g.xlarge   # another capacity provider + runtime (Graviton, faster volume, ...)
    python lab.py cleanup

Needs boto3 >= 1.44 and docker with buildx. Costs while it exists: one NAT gateway (unless --subnets), ECR storage,
one EC2 instance per running session, and the EBS volume of every session until it is deleted (stopped sessions too).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import pathlib
import re
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import boto3
import botocore.exceptions
from botocore.config import Config

HERE = pathlib.Path(__file__).resolve().parent
# The managed operator policy allows iam:PassRole only for instance roles with this prefix.
INSTANCE_ROLE_PREFIX = "AmazonBedrockAgentCoreCapacityProviderDefaultInstanceRole"
OPERATOR_POLICY = "arn:aws:iam::aws:policy/BedrockAgentCoreRuntimeInstancesOperatorRolePolicy"
INSTANCE_POLICY = "arn:aws:iam::aws:policy/BedrockAgentCoreRuntimeInstancesInstanceRolePolicy"
TAG = {"purpose": "agentcore-backend-compose"}
LOCK = threading.RLock()

LAB = STATE = None  # set in main() from --region


def load():
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save(st):
    with LOCK:
        LAB.mkdir(parents=True, exist_ok=True)
        tmp = STATE.with_suffix(".json.tmp")  # written whole, then renamed: an interrupted save never leaves half a file
        tmp.write_text(json.dumps(st, indent=1))
        os.replace(tmp, STATE)


def say(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def session_for(st):
    return boto3.Session(region_name=st["region"])


def client(st, name, **kw):
    """boto3.client() creates clients from the shared default session, which is not safe to do from several threads at
    once (scale runs one thread per session). Created clients are thread-safe."""
    with LOCK:
        return boto3.client(name, region_name=st["region"], **kw)


def require_boto3():
    shape = boto3.client("bedrock-agentcore-control", region_name="us-east-1").meta.service_model.shape_for("LaunchParameters")
    if "operatingSystem" not in shape.members:
        sys.exit(f"boto3 {boto3.__version__} is too old for Runtime Instances; install boto3>=1.44")


def cp_name(st, key):
    return f"{st['name'].replace('-', '_')}_{key}"[:48]


def arch_of(instance_type):
    """Graviton families (m8g, c7g, r8gd, ...) run LINUX_ARM64."""
    return "LINUX_ARM64" if re.match(r"^[a-z]+\d+g[a-z]*\.", instance_type) else "LINUX_X86_64"


# ---------------------------------------------------------------- setup


def create_network(st, ec2):
    tags = [{"Key": "Name", "Value": st["name"]}, *({"Key": k, "Value": v} for k, v in TAG.items())]
    ts = lambda rt: [{"ResourceType": rt, "Tags": tags}]  # noqa: E731
    net = st.setdefault("network", {"owned": True})
    azs = sorted({z["Location"] for z in ec2.describe_instance_type_offerings(
        LocationType="availability-zone", Filters=[{"Name": "instance-type", "Values": [st["instance_type"]]}])["InstanceTypeOfferings"]})[:2]
    net["vpc"] = ec2.create_vpc(CidrBlock="10.93.0.0/16", TagSpecifications=ts("vpc"))["Vpc"]["VpcId"]; save(st)
    ec2.modify_vpc_attribute(VpcId=net["vpc"], EnableDnsHostnames={"Value": True})
    net["igw"] = ec2.create_internet_gateway(TagSpecifications=ts("internet-gateway"))["InternetGateway"]["InternetGatewayId"]; save(st)
    ec2.attach_internet_gateway(VpcId=net["vpc"], InternetGatewayId=net["igw"])
    # Every resource is recorded as soon as it exists, so cleanup finds it whatever step fails next.
    net["public_subnet"] = ec2.create_subnet(VpcId=net["vpc"], CidrBlock="10.93.0.0/24", AvailabilityZone=azs[0],
                                             TagSpecifications=ts("subnet"))["Subnet"]["SubnetId"]; save(st)
    net["subnets"] = []
    for i, z in enumerate(azs):
        net["subnets"].append(ec2.create_subnet(VpcId=net["vpc"], CidrBlock=f"10.93.{10 + i}.0/24", AvailabilityZone=z,
                                                TagSpecifications=ts("subnet"))["Subnet"]["SubnetId"]); save(st)
    net["route_tables"] = []
    for _ in range(2):
        net["route_tables"].append(ec2.create_route_table(VpcId=net["vpc"], TagSpecifications=ts("route-table"))["RouteTable"]["RouteTableId"]); save(st)
    rt_pub, rt_priv = net["route_tables"]
    pub, privs = net["public_subnet"], net["subnets"]
    ec2.create_route(RouteTableId=rt_pub, DestinationCidrBlock="0.0.0.0/0", GatewayId=net["igw"])
    ec2.associate_route_table(RouteTableId=rt_pub, SubnetId=pub)
    for p in privs:
        ec2.associate_route_table(RouteTableId=rt_priv, SubnetId=p)
    net["eip"] = ec2.allocate_address(Domain="vpc", TagSpecifications=ts("elastic-ip"))["AllocationId"]; save(st)
    net["nat"] = ec2.create_nat_gateway(SubnetId=pub, AllocationId=net["eip"], TagSpecifications=ts("natgateway"))["NatGateway"]["NatGatewayId"]; save(st)
    net["sg"] = ec2.create_security_group(VpcId=net["vpc"], GroupName=st["name"], Description="agentcore backend compose lab, egress only",
                                          TagSpecifications=ts("security-group"))["GroupId"]; save(st)
    say("waiting for NAT gateway")
    ec2.get_waiter("nat_gateway_available").wait(NatGatewayIds=[net["nat"]])
    ec2.create_route(RouteTableId=rt_priv, DestinationCidrBlock="0.0.0.0/0", NatGatewayId=net["nat"])


def use_network(st, ec2, subnets, sg):
    """Existing private subnets with outbound internet access and a security group without ingress rules. Never deleted."""
    subs = ec2.describe_subnets(SubnetIds=subnets)["Subnets"]
    vpcs = {s["VpcId"] for s in subs}
    if len(vpcs) != 1:
        sys.exit("--subnets must be in one VPC")
    group = ec2.describe_security_groups(GroupIds=[sg])["SecurityGroups"][0]
    if group["VpcId"] not in vpcs:
        sys.exit("--security-group must be in the subnets' VPC")
    if group["IpPermissions"]:
        sys.exit(f"security group {sg} has ingress rules; use one without")
    st["network"] = {"owned": False, "vpc": vpcs.pop(), "subnets": subnets, "sg": sg}
    save(st)


def create_roles(st, iam):
    acct = st["account"]
    trust_ac = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"Service": "bedrock-agentcore.amazonaws.com"},
                "Action": "sts:AssumeRole", "Condition": {"StringEquals": {"aws:SourceAccount": acct}}}]}
    trust_ec2 = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"}, "Action": "sts:AssumeRole"}]}
    sfx = st["suffix"]
    op, inst, ex, pull = f"{st['name']}-operator-{sfx}", f"{INSTANCE_ROLE_PREFIX}-{sfx}", f"{st['name']}-exec-{sfx}", f"{st['name']}-pull-{sfx}"
    st.setdefault("roles", [])
    iam.create_role(RoleName=op, AssumeRolePolicyDocument=json.dumps(trust_ac)); st["roles"].append(op); save(st)
    iam.attach_role_policy(RoleName=op, PolicyArn=OPERATOR_POLICY)
    iam.create_role(RoleName=inst, AssumeRolePolicyDocument=json.dumps(trust_ec2)); st["roles"].append(inst); save(st)
    iam.attach_role_policy(RoleName=inst, PolicyArn=INSTANCE_POLICY)
    st["instance_profile_arn"] = iam.create_instance_profile(InstanceProfileName=inst)["InstanceProfile"]["Arn"]
    st["instance_profile"] = inst; save(st)
    iam.add_role_to_instance_profile(InstanceProfileName=inst, RoleName=inst)
    repo_arn = f"arn:aws:ecr:{st['region']}:{acct}:repository/{st['name']}"
    iam.create_role(RoleName=ex, AssumeRolePolicyDocument=json.dumps(trust_ac)); st["roles"].append(ex); save(st)
    iam.put_role_policy(RoleName=ex, PolicyName="runtime", PolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"], "Resource": repo_arn},
        {"Effect": "Allow", "Action": "ecr:GetAuthorizationToken", "Resource": "*"},
        {"Effect": "Allow", "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"],
         "Resource": f"arn:aws:logs:{st['region']}:{acct}:log-group:/aws/bedrock-agentcore/*"}]}))
    st["exec_role_arn"] = f"arn:aws:iam::{acct}:role/{ex}"; save(st)
    # Pull-only role, assumable by whoever runs this script: the agent gets an ECR token minted from it, never the
    # caller's own credentials.
    me = session_for(st).client("sts").get_caller_identity()["Arn"]
    # An assumed-role ARN drops the role's path (SSO roles live under /aws-reserved/sso.amazonaws.com/...): look up the
    # role's real ARN, or the trust policy names a principal that does not exist.
    principal = me if ":assumed-role/" not in me else iam.get_role(RoleName=me.split(":assumed-role/")[1].split("/")[0])["Role"]["Arn"]
    iam.create_role(RoleName=pull, MaxSessionDuration=3600, AssumeRolePolicyDocument=json.dumps(
        {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"AWS": principal}, "Action": "sts:AssumeRole"}]}))
    st["roles"].append(pull); save(st)
    iam.put_role_policy(RoleName=pull, PolicyName="pull-only", PolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "ecr:BatchCheckLayerAvailability"], "Resource": repo_arn},
        {"Effect": "Allow", "Action": "ecr:GetAuthorizationToken", "Resource": "*"}]}))
    st["pull_role_arn"] = f"arn:aws:iam::{acct}:role/{pull}"; save(st)
    st["operator_role_arn"] = f"arn:aws:iam::{acct}:role/{op}"; save(st)


def create_capacity_provider(st, ctl, key, instance_type, throughput=None, iops=None):
    """Instance type, architecture and volume settings are fixed per capacity provider, so each variant is its own provider."""
    vol = {"name": "work", "sizeGiB": 50, "volumeType": "gp3", **({"throughput": throughput, "iops": iops} if throughput else {})}
    cps = st.setdefault("capacity_providers", {})
    if key not in cps:
        cp = ctl.create_capacity_provider(
            name=cp_name(st, key),
            permissionsConfiguration={"capacityProviderOperatorRoleArn": st["operator_role_arn"]},
            computeConfiguration={"ec2Configuration": {
                "launchTemplateSource": {"launchParameters": {
                    "operatingSystem": arch_of(instance_type),
                    "instanceRequirements": {"allowedInstanceTypes": [instance_type]},
                    "instanceProfileArn": st["instance_profile_arn"]}},
                "vpcConfiguration": {"subnets": st["network"]["subnets"], "securityGroups": [st["network"]["sg"]]},
                "lifecycleConfiguration": {"idleInstanceTimeout": 900, "maxLifetime": 7200},
                "rootVolume": {"volumeType": "gp3", "freeSpaceGiB": 40},
                "volumes": [{"ebsConfiguration": vol}]}},
            tags=TAG)
        cps[key] = {"id": cp["capacityProviderId"], "arn": cp["capacityProviderArn"], "instance_type": instance_type,
                    "os": arch_of(instance_type), "volume": vol}
        save(st)
    deadline = time.monotonic() + 1800
    while (g := ctl.get_capacity_provider(capacityProviderId=cps[key]["id"]))["status"] != "READY":
        if "FAILED" in g["status"]:
            sys.exit(f"capacity provider {key}: {g['status']} {g.get('statusReason', '')}")
        if time.monotonic() > deadline:
            sys.exit(f"capacity provider {key}: still {g['status']} after 30 minutes")
        time.sleep(10)
    say("capacity provider", key, "READY", instance_type, arch_of(instance_type), vol)


def setup(a):
    require_boto3()
    if STATE.exists():  # even a setup that failed early recorded resources that only cleanup knows about
        sys.exit(f"state exists ({STATE}); run cleanup first")
    if bool(a.subnets) != bool(a.security_group):
        sys.exit("--subnets and --security-group go together")
    st = {"region": a.region, "name": a.name, "instance_type": a.instance_type, "suffix": uuid.uuid4().hex[:6]}
    save(st)
    s = session_for(st)
    ec2, iam, ctl, ecr = (s.client(n) for n in ("ec2", "iam", "bedrock-agentcore-control", "ecr"))
    st["account"] = s.client("sts").get_caller_identity()["Account"]
    if a.subnets:
        use_network(st, ec2, a.subnets.split(","), a.security_group)
    else:
        create_network(st, ec2)
    st["repo"] = ecr.create_repository(repositoryName=a.name, imageScanningConfiguration={"scanOnPush": True}, tags=[
        {"Key": k, "Value": v} for k, v in TAG.items()])["repository"]["repositoryUri"]
    save(st)
    create_roles(st, iam)
    time.sleep(10)  # IAM propagation
    create_capacity_provider(st, ctl, "main", a.instance_type)


# ---------------------------------------------------------------- images and runtimes

IMAGES = {  # kind: (Dockerfile, build context)
    "agent": ("agent/Dockerfile", "."),
    "aws_emulator": ("compose/aws-emulator/Dockerfile", "compose/aws-emulator"),
    "test_runner": ("compose/test-runner/Dockerfile", "."),
}


def ecr_login(st):
    tok = base64.b64decode(session_for(st).client("ecr").get_authorization_token()["authorizationData"][0]["authorizationToken"]).decode()
    subprocess.run(["docker", "login", "-u", "AWS", "--password-stdin", st["repo"].split("/")[0]], input=tok.split(":", 1)[1].encode(),
                   check=True, capture_output=True)


def images(a):
    """Builds and pushes multi-architecture images with docker buildx (QEMU emulation covers the foreign architecture)."""
    st = load()
    ecr_login(st)
    tag = time.strftime("%Y%m%d%H%M%S")
    for kind in a.only or IMAGES:
        dockerfile, ctx = IMAGES[kind]
        uri = f"{st['repo']}:{kind.replace('_', '-')}-{tag}"
        say("building", uri, a.platforms)
        subprocess.run(["docker", "buildx", "build", "--platform", a.platforms, "--provenance=false", "-f", str(HERE / dockerfile),
                        "-t", uri, "--push", str(HERE / ctx)], check=True)
        st.setdefault("images", {})[kind] = uri
        save(st)


def runtime_args(st, image, cp_key, mode):
    return dict(roleArn=st["exec_role_arn"], agentRuntimeArtifact={"containerConfiguration": {"containerUri": image}},
                capacityProviderConfiguration={"capacityProviderArn": st["capacity_providers"][cp_key]["arn"],
                                               # UpdateAgentRuntime replaces this block: always send privilegeMode.
                                               "operatingSystemConfiguration": {"linux": {"privilegeMode": mode}}},
                lifecycleConfiguration={"idleRuntimeSessionTimeout": 900, "maxLifetime": 3600},
                filesystemConfigurations=[{"capacityProviderVolume": {"volumeName": "work", "mountPath": "/mnt/work"}}],
                # The only repository the agent accepts prebuilt images (and registry_login) for.
                environmentVariables={"LAB_IMAGE_REPO": st["repo"]})


def put_runtime(st, ctl, key, image, cp_key, mode):
    rts = st.setdefault("runtimes", {})
    args = runtime_args(st, image, cp_key, mode)
    if key in rts:
        r = ctl.update_agent_runtime(agentRuntimeId=rts[key]["id"], **args)
    else:
        r = ctl.create_agent_runtime(agentRuntimeName=f"{st['name'].replace('-', '_')}_{key}"[:48], **args)
        rts[key] = {"id": r["agentRuntimeId"], "arn": r["agentRuntimeArn"], "capacity_provider": cp_key, "mode": mode}
        save(st)
    # Wait for the version this call produced: right after an update, the runtime can still report the previous READY.
    want, deadline = r.get("agentRuntimeVersion"), time.monotonic() + 900
    while True:
        g = ctl.get_agent_runtime(agentRuntimeId=rts[key]["id"])
        current = want is None or g.get("agentRuntimeVersion") == want
        if g["status"].endswith("_FAILED") and current:  # not a failure the previous version left behind
            sys.exit(f"runtime {key}: {g['status']} {g.get('failureReason', '')}")
        if g["status"] == "READY" and current:
            break
        if time.monotonic() > deadline:
            sys.exit(f"runtime {key}: still {g['status']} (version {g.get('agentRuntimeVersion')}, want {want}) after 15 minutes")
        time.sleep(5)
    say("runtime", key, g["status"], f"v{g.get('agentRuntimeVersion')}", mode, st["capacity_providers"][cp_key]["instance_type"])


def runtimes(_a):
    st = load()
    ctl = session_for(st).client("bedrock-agentcore-control")
    imgs = st.get("images", {})
    if "agent" not in imgs:
        sys.exit("no agent image: run images first")
    put_runtime(st, ctl, "compose", imgs["agent"], "main", "PRIVILEGED")
    put_runtime(st, ctl, "standard", imgs["agent"], "main", "STANDARD")


def capacity(a):
    st = load()
    ctl = session_for(st).client("bedrock-agentcore-control")
    if "agent" not in st.get("images", {}):
        sys.exit("no agent image: run images first")
    key = a.instance_type.replace(".", "_") + (f"_t{a.throughput}" if a.throughput else "")
    create_capacity_provider(st, ctl, key, a.instance_type, a.throughput, a.iops if a.throughput else None)
    put_runtime(st, ctl, f"compose_{key}", st["images"]["agent"], key, "PRIVILEGED")


# ---------------------------------------------------------------- invoking agents


def new_session(tag):
    return f"bkc-{tag}-{uuid.uuid4().hex}"[:60]


def call(st, rt, action, session, **extra):
    """InvokeAgentRuntime with a 120 s read timeout and one retry. Long work (up, test, down) runs as a job and answers
    at once; engine can take up to about 90 s while dockerd starts, registry_login up to 60 s."""
    c = client(st, "bedrock-agentcore", config=Config(read_timeout=120, connect_timeout=30, retries={"max_attempts": 1}))
    with LOCK:
        sessions = st.setdefault("sessions", {})
        if session not in sessions:
            sessions[session] = st["runtimes"][rt]["capacity_provider"]
            save(st)
    for attempt in (1, 2):
        t = time.monotonic()
        try:
            r = c.invoke_agent_runtime(agentRuntimeArn=st["runtimes"][rt]["arn"], runtimeSessionId=session, qualifier="DEFAULT",
                                       payload=json.dumps({"action": action, **extra}).encode())
            body = json.loads(r["response"].read(), strict=False)
            body["client_sec"] = round(time.monotonic() - t, 2)
            return body
        except (botocore.exceptions.ReadTimeoutError, botocore.exceptions.ConnectionClosedError, botocore.exceptions.EndpointConnectionError) as e:
            say(f"{action}: {type(e).__name__} after {time.monotonic() - t:.0f} s (attempt {attempt})")
            if attempt == 2:
                raise
    raise AssertionError("unreachable")


def wait_job(st, rt, session, name, every, limit=1800):
    t, last = time.monotonic(), 0.0
    while time.monotonic() - t < limit:
        r = call(st, rt, "job", session, job=name)["result"]
        if r.get("state") != "running":
            return r
        if time.monotonic() - last > 60:
            say(name, "running", r.get("elapsed"), [x["step"] for x in r.get("steps", [])])
            last = time.monotonic()
        time.sleep(every)
    return {"timeout": True, **r}


def run_job(st, rt, session, name, every, **extra):
    started = call(st, rt, name, session, **extra)["result"]
    if "started" not in started:
        return {"rc": -1, "error": started}
    return wait_job(st, rt, session, name, every)


def steps(job):
    return [{k: s.get(k) for k in ("step", "rc", "sec")} | ({"tail": s["tail"][-800:]} if s.get("rc") else {}) for s in job.get("steps", [])]


def end_session(st, session):
    """Deletes the session, its instance and its volume (a stopped session keeps its volume, and its charges, until
    then). Sessions belong to the capacity provider of the runtime that started them."""
    cp_key = st.get("sessions", {}).get(session, "main")
    cp = st.get("capacity_providers", {}).get(cp_key)
    if cp:  # a deleted capacity provider took its sessions with it
        dp = client(st, "bedrock-agentcore")
        delete(f"session {session}", dp.delete_capacity_provider_session, limit=300, capacityProviderId=cp["id"], sessionId=session)
        say("session ended")
    with LOCK:
        st.get("sessions", {}).pop(session, None)
        save(st)


def exec_command(st, rt, session, command, timeout=120):
    """InvokeAgentRuntimeCommand: one shell command in the session, with the agent's privileges."""
    c = client(st, "bedrock-agentcore", config=Config(read_timeout=timeout + 60, retries={"max_attempts": 1}))
    t = time.monotonic()
    r = c.invoke_agent_runtime_command(agentRuntimeArn=st["runtimes"][rt]["arn"], runtimeSessionId=session, qualifier="DEFAULT",
                                       body={"command": command, "timeout": timeout})
    out, err, code = [], [], None
    for ev in r["stream"]:
        ch = ev.get("chunk") or {}
        if "contentDelta" in ch:
            out.append(ch["contentDelta"].get("stdout", ""))
            err.append(ch["contentDelta"].get("stderr", ""))
        if "contentStop" in ch:
            code = ch["contentStop"].get("exitCode")
        for k in ev:
            if k != "chunk":
                return {"error": k, "detail": ev[k], "sec": round(time.monotonic() - t, 2)}
    return {"exit_code": code, "stdout": "".join(out)[-3000:], "stderr": "".join(err)[-1500:], "sec": round(time.monotonic() - t, 2)}


def pull_token(st):
    """(registry host, password) for docker login, minted from the pull-only role."""
    sts = client(st, "sts")
    for attempt in range(6):  # a new role takes a few seconds to become assumable
        try:
            c = sts.assume_role(RoleArn=st["pull_role_arn"], RoleSessionName="lab-pull", DurationSeconds=900)["Credentials"]
            break
        except botocore.exceptions.ClientError:
            if attempt == 5:
                raise
            time.sleep(5)
    ecr = client(st, "ecr", aws_access_key_id=c["AccessKeyId"], aws_secret_access_key=c["SecretAccessKey"],
                 aws_session_token=c["SessionToken"])
    d = ecr.get_authorization_token()["authorizationData"][0]
    return d["proxyEndpoint"].removeprefix("https://"), base64.b64decode(d["authorizationToken"]).decode().split(":", 1)[1]


# ---------------------------------------------------------------- scenarios


def flow(st, rt, session, *, prebuilt=False, test_runs=1, every=1, t0=None, keep=False):
    """One PRIVILEGED session from the first invocation to `down`. Times in `at_*` are offsets from t0."""
    t0 = t0 or time.monotonic()
    at = lambda: round(time.monotonic() - t0, 1)  # noqa: E731
    p = {"runtime": rt, "start": at()}
    try:
        d = call(st, rt, "diag", session)
        p["first_invoke_sec"], p["host"], p["diag"] = d["client_sec"], d["result"].get("hostname"), d["result"]
        e = call(st, rt, "engine", session)["result"]
        p["engine"] = {k: e.get(k) for k in ("ready", "wait_sec", "Driver", "isolation", "listeners", "log_tail")}
        if not e.get("ready"):
            return p
        if not (e.get("isolation") or {}).get("ok"):
            p["error"] = f"isolation rules not in place: {e.get('isolation')}"
            say(rt, p["error"])
            return p
        extra = {}
        if prebuilt:
            reg, token = pull_token(st)
            p["registry_login"] = call(st, rt, "registry_login", session, registry=reg, token=token)["result"]
            extra = {"prebuilt": {"emulator": st["images"]["aws_emulator"], "runner": st["images"]["test_runner"]}}
        up = run_job(st, rt, session, "up", every, **extra)
        p["up"] = {"rc": up.get("rc"), "sec": up.get("sec"), "steps": steps(up), "at": at(), **({"error": up["error"]} if "error" in up else {})}
        say(rt, "up", p["up"]["rc"], p["up"]["sec"], [(x["step"], x["sec"]) for x in p["up"]["steps"]])
        if up.get("rc") == 0:
            for i in range(1, test_runs + 1):
                t = run_job(st, rt, session, "test", every)
                rep = call(st, rt, "report", session)["result"]
                p[f"test{i}"] = {"rc": t.get("rc"), "sec": t.get("sec"), "totals": rep.get("totals"), "stdout": rep.get("stdout"),
                                 "failed": [x for x in rep.get("tests", []) if x["result"] != "passed"], "at": at()}
                say(rt, f"test {i}", t.get("rc"), t.get("sec"), rep.get("totals"))
            p["ps"] = call(st, rt, "ps", session)["result"]
        else:
            p["logs"] = {svc: call(st, rt, "logs", session, service=svc)["result"] for svc in ("kafka", "redis", "aws-emulator")}
        run_job(st, rt, session, "down", every)
    except Exception as ex:  # noqa: BLE001
        p["error"] = f"{type(ex).__name__}: {str(ex)[:400]}"
    finally:
        if not keep:
            try:
                end_session(st, session)
            except (Exception, SystemExit) as ex:  # noqa: BLE001  keep this run's results; cleanup deletes it later
                p["end_session_error"] = str(ex)[:400]
        p["end"] = at()
    return p


def scenario(a):
    st = load()
    res = {"scenario": a.name, "region": st["region"], "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "images": {k: v.split(":")[-1] for k, v in st.get("images", {}).items()}}
    if a.name == "standard":  # expected: dockerd cannot start without privileges
        s = new_session("std")
        d = call(st, "standard", "diag", s)
        res["standard"] = {"first_invoke_sec": d["client_sec"], "diag": d["result"], "engine": call(st, "standard", "engine", s)["result"]}
        say("standard engine ready:", res["standard"]["engine"].get("ready"))
        end_session(st, s)
    elif a.name == "compose":
        rt = a.runtime or "compose"
        s = a.session or new_session(a.name)
        res["run"] = flow(st, rt, s, prebuilt=a.prebuilt, test_runs=2, every=a.poll, keep=True)
        try:  # documented: a STANDARD agent cannot join a privileged session
            call(st, "standard", "diag", s)
            res["standard_joins_privileged_session"] = "accepted (unexpected)"
        except botocore.exceptions.ClientError as e:
            res["standard_joins_privileged_session"] = str(e)[:300]
        if not a.keep:
            end_session(st, s)
    elif a.name == "scale":
        rt = a.runtime or "compose"
        t0 = time.monotonic()
        with ThreadPoolExecutor(a.sessions) as pool:
            res["runs"] = list(pool.map(lambda i: flow(st, rt, new_session(f"scale{i}"), prebuilt=a.prebuilt, every=a.poll, t0=t0), range(a.sessions)))
        res["wall_sec"] = round(time.monotonic() - t0, 1)
        for i, p in enumerate(res["runs"]):
            say(f"session {i}", "first", p.get("first_invoke_sec"), "up", (p.get("up") or {}).get("sec"), "test",
                (p.get("test1") or {}).get("sec"), (p.get("test1") or {}).get("totals"), "total", round(p["end"] - p["start"], 1), p.get("error", ""))
    out = LAB / "results" / f"{a.name}-{time.strftime('%Y%m%dT%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, indent=1, default=str))
    say("wrote", out)


def cmd_invoke(a):
    st = load()
    extra = json.loads(a.args) if a.args else {}
    print(json.dumps(call(st, a.runtime, a.action, a.session, **extra), indent=1))


# ---------------------------------------------------------------- cleanup


# Error codes meaning "already deleted": cleanup can be run again after it stopped halfway.
GONE = {"ResourceNotFoundException", "NoSuchEntity", "RepositoryNotFoundException", "InvalidAllocationID.NotFound",
        "InvalidInternetGatewayID.NotFound", "Gateway.NotAttached", "InvalidSubnetID.NotFound", "InvalidRouteTableID.NotFound",
        "InvalidGroup.NotFound", "InvalidVpcID.NotFound", "NatGatewayNotFound", "InvalidNatGatewayID.NotFound"}
RETRY = {"DependencyViolation", "InvalidIPAddress.InUse", "ConflictException", "RetryableConflictException", "DeleteConflict",
         "ThrottlingException", "Throttling", "RequestLimitExceeded"}  # ENIs and runtimes take a while to go; a dependent resource is still there


def delete(what, fn, limit=900, retry=RETRY, **kw):
    """Calls a delete API until it succeeds or reports the resource gone, retrying `retry` codes for up to `limit` seconds."""
    deadline = time.monotonic() + limit
    while True:
        try:
            fn(**kw)
            return
        except botocore.exceptions.ClientError as e:
            code = e.response["Error"]["Code"]
            if code in GONE:
                return
            if code not in retry or time.monotonic() > deadline:
                sys.exit(f"cleanup stopped at {what}: {code}: {e.response['Error'].get('Message', '')}\n"
                         f"state kept in {STATE}; fix the cause and run cleanup again")
            time.sleep(10)


def wait_gone(what, get, failed_reason, limit=1200):
    """Polls `get` until it raises a GONE error. A *_FAILED status or the time limit stops cleanup with the reason."""
    deadline = time.monotonic() + limit
    while True:
        try:
            r = get()
        except botocore.exceptions.ClientError as e:
            if e.response["Error"]["Code"] in GONE:
                return
            raise
        if r.get("status") == "DELETE_FAILED":  # a leftover CREATE_FAILED or UPDATE_FAILED is still deleting
            sys.exit(f"cleanup stopped: {what} is {r['status']}: {failed_reason(r)}\nstate kept in {STATE}; run cleanup again later")
        if time.monotonic() > deadline:
            sys.exit(f"cleanup stopped: {what} still {r.get('status')} after {limit} s\nstate kept in {STATE}; run cleanup again later")
        time.sleep(10)


def forget(st, d, key):
    """Drops a deleted resource from the state, so a cleanup run that stops later does not try it again."""
    d.pop(key, None)
    save(st)


def cleanup(_a):
    st = load()
    if not st:
        return say("no state")
    s = session_for(st)
    ec2, iam, ctl, ecr, logs = (s.client(n) for n in ("ec2", "iam", "bedrock-agentcore-control", "ecr", "logs"))
    for sess in list(st.get("sessions", {})):
        end_session(st, sess)
    rts = st.get("runtimes", {})
    for key, rt in list(rts.items()):
        delete(f"runtime {key}", ctl.delete_agent_runtime, agentRuntimeId=rt["id"])
    for key, rt in list(rts.items()):
        wait_gone(f"runtime {key}", lambda: ctl.get_agent_runtime(agentRuntimeId=rt["id"]), lambda r: r.get("failureReason", ""))
        delete(f"log group of {key}", logs.delete_log_group, logGroupName=f"/aws/bedrock-agentcore/runtimes/{rt['id']}-DEFAULT")
        forget(st, rts, key)
        say("runtime deleted", key)
    cps = st.get("capacity_providers", {})
    for key, cp in list(cps.items()):
        # Refused (ValidationException/Conflict) until its runtimes are fully gone; deleting it also deletes its sessions.
        delete(f"capacity provider {key}", ctl.delete_capacity_provider, limit=1200, retry=RETRY | {"ValidationException"},
               capacityProviderId=cp["id"])
        wait_gone(f"capacity provider {key}", lambda: ctl.get_capacity_provider(capacityProviderId=cp["id"]), lambda r: r.get("statusReason", ""))
        forget(st, cps, key)
        say("capacity provider deleted", key)
    if st.get("repo"):
        delete("ECR repository", ecr.delete_repository, repositoryName=st["name"], force=True)
        forget(st, st, "repo")
    net = st.get("network", {})
    if net.get("owned"):
        if net.get("nat"):
            delete("NAT gateway", ec2.delete_nat_gateway, NatGatewayId=net["nat"])
            ec2.get_waiter("nat_gateway_deleted").wait(NatGatewayIds=[net["nat"]])
            forget(st, net, "nat")
        if net.get("eip"):
            delete("Elastic IP", ec2.release_address, AllocationId=net["eip"])  # retried while the NAT gateway lets go of it
            forget(st, net, "eip")
        if net.get("igw"):
            delete("internet gateway attachment", ec2.detach_internet_gateway, InternetGatewayId=net["igw"], VpcId=net["vpc"])
            delete("internet gateway", ec2.delete_internet_gateway, InternetGatewayId=net["igw"])
            forget(st, net, "igw")
        for k in ("public_subnet",):
            if net.get(k):
                delete(f"subnet {net[k]}", ec2.delete_subnet, SubnetId=net[k])
                forget(st, net, k)
        while net.get("subnets"):
            delete(f"subnet {net['subnets'][0]}", ec2.delete_subnet, SubnetId=net["subnets"][0])
            net["subnets"].pop(0)
            save(st)
        while net.get("route_tables"):
            delete(f"route table {net['route_tables'][0]}", ec2.delete_route_table, RouteTableId=net["route_tables"][0])
            net["route_tables"].pop(0)
            save(st)
        if net.get("sg"):
            delete("security group", ec2.delete_security_group, GroupId=net["sg"])
            forget(st, net, "sg")
        if net.get("vpc"):
            delete("VPC", ec2.delete_vpc, VpcId=net["vpc"])
            forget(st, net, "vpc")
    if prof := st.get("instance_profile"):
        delete("instance profile role", iam.remove_role_from_instance_profile, InstanceProfileName=prof, RoleName=prof)
        delete("instance profile", iam.delete_instance_profile, InstanceProfileName=prof)
        forget(st, st, "instance_profile")
    while st.get("roles"):
        role = st["roles"][0]
        try:
            for p in iam.list_attached_role_policies(RoleName=role)["AttachedPolicies"]:
                delete(f"policy on {role}", iam.detach_role_policy, RoleName=role, PolicyArn=p["PolicyArn"])
            for p in iam.list_role_policies(RoleName=role)["PolicyNames"]:
                delete(f"policy on {role}", iam.delete_role_policy, RoleName=role, PolicyName=p)
        except botocore.exceptions.ClientError as e:
            if e.response["Error"]["Code"] not in GONE:
                raise
        delete(f"role {role}", iam.delete_role, RoleName=role)
        st["roles"].pop(0)
        save(st)
    STATE.rename(STATE.with_suffix(f".deleted-{time.strftime('%Y%m%dT%H%M%S')}.json"))
    say("cleanup done")


def main():
    global LAB, STATE
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--region", default=os.environ.get("AWS_REGION", "ap-northeast-2"))
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup")
    s.add_argument("--name", default="bkcompose", help="prefix for every resource; also the ECR repository name")
    s.add_argument("--instance-type", default="m8i.xlarge")
    s.add_argument("--subnets", help="comma-separated private subnets with outbound internet access (skips creating a VPC)")
    s.add_argument("--security-group", help="security group without ingress rules, in the same VPC as --subnets")
    im = sub.add_parser("images")
    im.add_argument("--only", nargs="+", choices=sorted(IMAGES))
    im.add_argument("--platforms", default="linux/amd64,linux/arm64")
    sub.add_parser("runtimes")
    c = sub.add_parser("capacity", help="another capacity provider (instance type, volume throughput) with a compose runtime")
    c.add_argument("--instance-type", required=True)
    c.add_argument("--throughput", type=int, help="gp3 throughput of the work volume in MiB/s (default 125)")
    c.add_argument("--iops", type=int, default=6000, help="gp3 IOPS when --throughput is set")
    sc = sub.add_parser("scenario")
    sc.add_argument("name", choices=["standard", "compose", "scale"])
    sc.add_argument("--runtime", help="runtime key from state.json (default: compose)")
    sc.add_argument("--prebuilt", action="store_true", help="pull the prebuilt AWS Emulator and test-runner images instead of building")
    sc.add_argument("--sessions", type=int, default=5, help="scale: simultaneous sessions")
    sc.add_argument("--poll", type=float, default=1.0, help="seconds between job status checks")
    sc.add_argument("--session", help="compose: reuse this session id (a stopped, not deleted, session brings back its volume)")
    sc.add_argument("--keep", action="store_true", help="compose: do not end the session")
    i = sub.add_parser("invoke")
    i.add_argument("runtime")
    i.add_argument("action")
    i.add_argument("--session", required=True)
    i.add_argument("--args", help='extra payload fields as JSON, for example \'{"job": "up"}\'')
    sub.add_parser("cleanup")
    a = p.parse_args()
    LAB = pathlib.Path(os.environ.get("LAB_DIR") or HERE / ".lab_data" / a.region)
    STATE = LAB / "state.json"
    {"setup": setup, "images": images, "runtimes": runtimes, "capacity": capacity, "scenario": scenario,
     "invoke": cmd_invoke, "cleanup": cleanup}[a.cmd](a)


if __name__ == "__main__":
    main()
