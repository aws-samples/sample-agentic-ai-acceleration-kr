#!/usr/bin/env python3
"""Throwaway lab: Android emulator and Gradle builds on AgentCore Runtime Instances with nested virtualization.

Everything it creates is recorded in .lab_data/state.json (LAB_DIR overrides the directory,
so two regions can run side by side) and removed by `cleanup`.

    python lab.py setup   --emulator-base <emu-docker image URI> --builder-base <builder image URI>
    python lab.py images
    python lab.py runtimes
    python lab.py scenario all      # kvm, boot, bench, screenshot, build-test
    python lab.py invoke emulator diag --session <id>
    python lab.py cleanup

Needs boto3 >= 1.44 (the first release with CreateCapacityProvider cpuOptions) and finch, or docker with
CONTAINER_CLI=docker. Costs while it runs: one NAT gateway, one EC2 instance per live session, ECR storage.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
import uuid

import boto3
from botocore.config import Config

HERE = pathlib.Path(__file__).resolve().parent
LAB = pathlib.Path(os.environ.get("LAB_DIR") or HERE / ".lab_data")  # one dir per lab
STATE = LAB / "state.json"
PY_URL = ("https://github.com/astral-sh/python-build-standalone/releases/download/20261026/"
          "cpython-3.12.16%2B20261026-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz")
PY_SHA256 = "ce4f6d0a6cfdb3bed6e44c2f9affd85943c76a42e25ad3a259002f31d6fb8a20"
CLI = os.environ.get("CONTAINER_CLI", "finch")
# Named so the managed operator policy's PassRole statement (AmazonBedrockAgentCoreCapacityProviderDefaultInstanceRole*)
# covers it; any other name needs an extra iam:PassRole grant on the operator role.
INSTANCE_ROLE_PREFIX = "AmazonBedrockAgentCoreCapacityProviderDefaultInstanceRole"


def load():
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save(st):
    LAB.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(st, indent=1))


def say(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def clients(st):
    s = boto3.Session(region_name=st["region"])
    return s, s.client("ec2"), s.client("iam"), s.client("bedrock-agentcore-control"), s.client("ecr")


def require_boto3():
    shape = boto3.client("bedrock-agentcore-control", region_name="us-east-1").meta.service_model.shape_for("LaunchParameters")
    if "cpuOptions" not in shape.members:
        sys.exit(f"boto3 {boto3.__version__} has no LaunchParameters.cpuOptions; install boto3>=1.44")


# ---------------------------------------------------------------- setup


def setup(a):
    require_boto3()
    st = load()
    if st.get("capacity_provider_id"):
        sys.exit(f"state exists ({STATE}); run cleanup first")
    st.update(region=a.region, name=a.name, instance_type=a.instance_type,
              emulator_base=a.emulator_base, builder_base=a.builder_base, emulator_alt_base=a.emulator_alt_base)
    save(st)
    s, ec2, iam, ctl, ecr = clients(st)
    acct = s.client("sts").get_caller_identity()["Account"]
    st["account"] = acct
    tags = [{"Key": "Name", "Value": a.name}, {"Key": "purpose", "Value": "runtime-instances-kvm-lab"}]
    ts = lambda rt: [{"ResourceType": rt, "Tags": tags}]  # noqa: E731

    azs = [z["Location"] for z in ec2.describe_instance_type_offerings(
        LocationType="availability-zone", Filters=[{"Name": "instance-type", "Values": [a.instance_type]}])["InstanceTypeOfferings"]]
    azs = sorted(set(azs))[:2]
    vpc = ec2.create_vpc(CidrBlock="10.92.0.0/16", TagSpecifications=ts("vpc"))["Vpc"]["VpcId"]
    st["vpc"] = vpc; save(st)
    ec2.modify_vpc_attribute(VpcId=vpc, EnableDnsHostnames={"Value": True})
    igw = ec2.create_internet_gateway(TagSpecifications=ts("internet-gateway"))["InternetGateway"]["InternetGatewayId"]
    st["igw"] = igw; save(st)
    ec2.attach_internet_gateway(VpcId=vpc, InternetGatewayId=igw)
    pub = ec2.create_subnet(VpcId=vpc, CidrBlock="10.92.0.0/24", AvailabilityZone=azs[0], TagSpecifications=ts("subnet"))["Subnet"]["SubnetId"]
    privs = [ec2.create_subnet(VpcId=vpc, CidrBlock=f"10.92.{10 + i}.0/24", AvailabilityZone=z, TagSpecifications=ts("subnet"))["Subnet"]["SubnetId"]
             for i, z in enumerate(azs)]
    st["subnets"] = [pub, *privs]; save(st)
    rt_pub = ec2.create_route_table(VpcId=vpc, TagSpecifications=ts("route-table"))["RouteTable"]["RouteTableId"]
    rt_priv = ec2.create_route_table(VpcId=vpc, TagSpecifications=ts("route-table"))["RouteTable"]["RouteTableId"]
    st["route_tables"] = [rt_pub, rt_priv]; save(st)
    ec2.create_route(RouteTableId=rt_pub, DestinationCidrBlock="0.0.0.0/0", GatewayId=igw)
    ec2.associate_route_table(RouteTableId=rt_pub, SubnetId=pub)
    for p in privs:
        ec2.associate_route_table(RouteTableId=rt_priv, SubnetId=p)
    eip = ec2.allocate_address(Domain="vpc", TagSpecifications=ts("elastic-ip"))["AllocationId"]
    st["eip"] = eip; save(st)
    nat = ec2.create_nat_gateway(SubnetId=pub, AllocationId=eip, TagSpecifications=ts("natgateway"))["NatGateway"]["NatGatewayId"]
    st["nat"] = nat; save(st)
    sg = ec2.create_security_group(VpcId=vpc, GroupName=a.name, Description="runtime instances kvm lab, egress only",
                                   TagSpecifications=ts("security-group"))["GroupId"]
    st["sg"] = sg; save(st)
    say("waiting for NAT gateway")
    ec2.get_waiter("nat_gateway_available").wait(NatGatewayIds=[nat])
    ec2.create_route(RouteTableId=rt_priv, DestinationCidrBlock="0.0.0.0/0", NatGatewayId=nat)

    trust_ac = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"Service": "bedrock-agentcore.amazonaws.com"},
                "Action": "sts:AssumeRole", "Condition": {"StringEquals": {"aws:SourceAccount": acct}}}]}
    trust_ec2 = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"}, "Action": "sts:AssumeRole"}]}
    sfx = uuid.uuid4().hex[:6]
    op, inst, ex = f"{a.name}-operator-{sfx}", f"{INSTANCE_ROLE_PREFIX}-{sfx}", f"{a.name}-exec-{sfx}"  # IAM: 64 chars max
    iam.create_role(RoleName=op, AssumeRolePolicyDocument=json.dumps(trust_ac)); st.setdefault("roles", []).append(op); save(st)
    iam.attach_role_policy(RoleName=op, PolicyArn="arn:aws:iam::aws:policy/BedrockAgentCoreRuntimeInstancesOperatorRolePolicy")
    iam.create_role(RoleName=inst, AssumeRolePolicyDocument=json.dumps(trust_ec2)); st["roles"].append(inst); save(st)
    iam.attach_role_policy(RoleName=inst, PolicyArn="arn:aws:iam::aws:policy/BedrockAgentCoreRuntimeInstancesInstanceRolePolicy")
    prof = iam.create_instance_profile(InstanceProfileName=inst)["InstanceProfile"]["Arn"]
    st["instance_profile"] = inst; save(st)
    iam.add_role_to_instance_profile(InstanceProfileName=inst, RoleName=inst)
    repo = ecr.create_repository(repositoryName=a.name, imageScanningConfiguration={"scanOnPush": True})["repository"]["repositoryUri"]
    st["repo"] = repo; save(st)
    iam.create_role(RoleName=ex, AssumeRolePolicyDocument=json.dumps(trust_ac)); st["roles"].append(ex); save(st)
    iam.put_role_policy(RoleName=ex, PolicyName="lab", PolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"], "Resource": f"arn:aws:ecr:{a.region}:{acct}:repository/{a.name}"},
        {"Effect": "Allow", "Action": "ecr:GetAuthorizationToken", "Resource": "*"},
        {"Effect": "Allow", "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams"],
         "Resource": f"arn:aws:logs:{a.region}:{acct}:log-group:/aws/bedrock-agentcore/*"}]}))
    st["exec_role_arn"] = f"arn:aws:iam::{acct}:role/{ex}"; save(st)
    time.sleep(10)  # IAM propagation

    cp = ctl.create_capacity_provider(
        name=a.name.replace("-", "_"),
        permissionsConfiguration={"capacityProviderOperatorRoleArn": f"arn:aws:iam::{acct}:role/{op}"},
        computeConfiguration={"ec2Configuration": {
            "launchTemplateSource": {"launchParameters": {
                "operatingSystem": "LINUX_X86_64",
                "instanceRequirements": {"allowedInstanceTypes": [a.instance_type]},
                "cpuOptions": {"nestedVirtualization": "ENABLED"},
                "instanceProfileArn": prof}},
            "vpcConfiguration": {"subnets": privs, "securityGroups": [sg]},
            "lifecycleConfiguration": {"idleInstanceTimeout": 900, "maxLifetime": 7200},
            "rootVolume": {"volumeType": "gp3", "freeSpaceGiB": 40},
            "volumes": [{"ebsConfiguration": {"name": "work", "sizeGiB": 50, "volumeType": "gp3"}}]}},
        tags={"purpose": "runtime-instances-kvm-lab"})
    st["capacity_provider_id"], st["capacity_provider_arn"] = cp["capacityProviderId"], cp["capacityProviderArn"]
    save(st)
    while True:
        g = ctl.get_capacity_provider(capacityProviderId=cp["capacityProviderId"])
        say("capacity provider", g["status"], g.get("statusReason", ""))
        if g["status"] == "READY":
            break
        if "FAILED" in g["status"]:
            sys.exit(1)
        time.sleep(10)


# ---------------------------------------------------------------- images and runtimes


def stage_python(ctx):
    cache = LAB / "python.tgz"
    if not cache.exists() or hashlib.sha256(cache.read_bytes()).hexdigest() != PY_SHA256:
        say("downloading standalone CPython")
        data = urllib.request.urlopen(PY_URL, timeout=300).read()
        if hashlib.sha256(data).hexdigest() != PY_SHA256:
            sys.exit("CPython tarball checksum mismatch")
        cache.write_bytes(data)
    with tarfile.open(cache) as t:
        # share/terminfo has entries that differ only in case and collide on a case-insensitive (macOS) disk; unused here
        t.extractall(ctx, members=[m for m in t.getmembers() if "/share/terminfo" not in m.name], filter="tar")


def images(a):
    st = load()
    s = boto3.Session(region_name=st["region"])
    registry = st["repo"].split("/")[0]
    tok = base64.b64decode(s.client("ecr").get_authorization_token()["authorizationData"][0]["authorizationToken"]).decode().split(":", 1)[1]
    for reg in {registry, *(st[k].split("/")[0] for k in ("emulator_base", "builder_base", "emulator_alt_base") if st.get(k))}:
        if reg.endswith(".amazonaws.com"):
            subprocess.run([CLI, "login", "-u", "AWS", "--password-stdin", reg], input=tok.encode(), check=True, capture_output=True)
    tag = time.strftime("%Y%m%d%H%M%S")
    kinds = ["emulator", "builder"] + (["emulator_alt"] if st.get("emulator_alt_base") else [])
    for kind in kinds:
        ctx = LAB / f"ctx-{kind}"
        shutil.rmtree(ctx, ignore_errors=True)
        ctx.mkdir(parents=True)
        shutil.copy(HERE / "agent.py", ctx)
        if kind.startswith("emulator"):
            stage_python(ctx)
        else:
            shutil.copytree(HERE / "android-sample", ctx / "android-sample",
                            ignore=shutil.ignore_patterns("build", ".gradle", "local.properties"))
        uri = f"{st['repo']}:{kind}-{tag}"
        say("building", uri)
        subprocess.run([CLI, "build", "--platform", "linux/amd64", "-f", str(HERE / f"Dockerfile.{kind.split('_')[0]}"),
                        "--build-arg", f"BASE={st[f'{kind}_base']}", "-t", uri, str(ctx)], check=True)
        subprocess.run([CLI, "push", "--platform", "linux/amd64", uri], check=True)
        st[f"{kind}_image"] = uri
        st.setdefault("built_images", []).append(uri)
        save(st)


def runtimes(a):
    st = load()
    _, _, _, ctl, _ = clients(st)
    specs = {"emulator": ("STANDARD", st["emulator_image"]), "builder": ("STANDARD", st["builder_image"])}
    if a.privileged:
        specs["emulator_priv"] = ("PRIVILEGED", st["emulator_image"])
    if a.second_emulator:
        specs["emulator2"] = ("STANDARD", st["emulator_image"])
    if st.get("emulator_alt_image"):
        specs["emulator_alt"] = ("STANDARD", st["emulator_alt_image"])
    st.setdefault("runtimes", {})
    for key, (mode, image) in specs.items():
        args = dict(roleArn=st["exec_role_arn"], agentRuntimeArtifact={"containerConfiguration": {"containerUri": image}},
                    capacityProviderConfiguration={"capacityProviderArn": st["capacity_provider_arn"],
                                                   "operatingSystemConfiguration": {"linux": {"privilegeMode": mode}}},
                    lifecycleConfiguration={"idleRuntimeSessionTimeout": 900, "maxLifetime": 3600},
                    filesystemConfigurations=[{"capacityProviderVolume": {"volumeName": "work", "mountPath": "/mnt/work"}}])
        if key in st["runtimes"]:
            ctl.update_agent_runtime(agentRuntimeId=st["runtimes"][key]["id"], **args)
        else:
            r = ctl.create_agent_runtime(agentRuntimeName=f"{st['name'].replace('-', '_')}_{key}", **args)
            st["runtimes"][key] = {"id": r["agentRuntimeId"], "arn": r["agentRuntimeArn"]}
            save(st)
    for key, rt in st["runtimes"].items():
        while (s := ctl.get_agent_runtime(agentRuntimeId=rt["id"])["status"]) not in ("READY", "CREATE_FAILED", "UPDATE_FAILED"):
            time.sleep(5)
        say(key, s)


# ---------------------------------------------------------------- invoke and scenarios


def invoke(st, runtime, action, session, **extra):
    c = boto3.client("bedrock-agentcore", region_name=st["region"],
                     config=Config(read_timeout=900, connect_timeout=30, retries={"max_attempts": 1}))
    st.setdefault("sessions", [])
    if session not in st["sessions"]:
        st["sessions"].append(session)
        save(st)
    t = time.monotonic()
    r = c.invoke_agent_runtime(agentRuntimeArn=st["runtimes"][runtime]["arn"], runtimeSessionId=session, qualifier="DEFAULT",
                               payload=json.dumps({"action": action, **extra}).encode())
    body = json.loads(r["response"].read(), strict=False)
    body["client_sec"] = round(time.monotonic() - t, 2)
    return body


def new_session(tag):
    return f"kvm-lab-{tag}-{uuid.uuid4().hex}"[:60]


def poll(st, runtime, session, action, done, every=5, limit=900, **extra):
    t = time.monotonic()
    while time.monotonic() - t < limit:
        r = invoke(st, runtime, action, session, **extra)["result"]
        if done(r):
            return r
        time.sleep(every)
    return {"timeout": True, **r}


def scenario(a):
    st = load()
    results = {"region": st["region"], "instance_type": st["instance_type"], "emulator_base": st["emulator_base"].split("/")[-1],
               "builder_base": st["builder_base"].split("/")[-1], "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    names = ["kvm", "emulator", "build-test"] if a.name == "all" else [a.name]
    rt = "emulator_priv" if a.privileged else ("emulator_alt" if a.alt else "emulator")
    session = a.session or new_session("s")
    results["session"] = "<generated>"
    if "kvm" in names or "emulator" in names or "build-test" in names:
        r = invoke(st, rt, "diag", session)
        results["cold_first_invoke_sec"] = r["client_sec"]
        results["diag"] = r["result"]
        say("diag", json.dumps(r["result"])[:400])
    if "kvm" in names:
        results["kvmtest"] = invoke(st, rt, "kvmtest", session)["result"]
        say("kvmtest", results["kvmtest"])
    if "emulator" in names or "build-test" in names:
        results["boot_request"] = invoke(st, rt, "boot", session, variant=a.variant, **({"nofile": a.nofile} if a.nofile else {}))["result"]
        s = poll(st, rt, session, "status", lambda r: r.get("boot_sec") or r.get("running") is False, limit=600)
        results["boot"] = s
        say("boot", s)
        if s.get("boot_sec"):
            results["bench"] = invoke(st, rt, "bench", session)["result"]
            say("bench", results["bench"])
            warm = [invoke(st, rt, "status", session)["client_sec"] for _ in range(5)]
            results["warm_invoke_sec"] = sorted(warm)
            shot = invoke(st, rt, "screenshot", session)
            results["screenshot_via_invoke"] = {"bytes": shot["result"]["bytes"], "client_sec": shot["client_sec"]}
            (LAB / "screenshot.png").write_bytes(base64.b64decode(shot["result"]["png_b64"]))
        else:
            results["emulator_log"] = invoke(st, rt, "log", session)["result"]
    if "build-test" in names and results.get("boot", {}).get("boot_sec"):
        b = invoke(st, "builder", "diag", session)
        results["builder_diag"] = b["result"]
        results["builder_first_invoke_sec"] = b["client_sec"]
        invoke(st, "builder", "build", session)
        j = poll(st, "builder", session, "job", lambda r: r.get("state") == "exited", every=15, limit=1800, job="build")
        results["build"] = {k: j.get(k) for k in ("rc", "sec")} | {"log_tail": j.get("log_tail", "")[-800:]}
        say("build", results["build"])
        if j.get("rc") == 0:
            results["install_test"] = invoke(st, rt, "install_test", session)["result"]
            say("install_test", json.dumps(results["install_test"])[:600])
    if "two-emulators" in names:
        # Two runtimes, one runtimeSessionId: both containers land on the same instance.
        for k in ("emulator", "emulator2"):
            r = invoke(st, k, "diag", session)
            results[f"{k}_first_invoke_sec"] = r["client_sec"]
            results[f"{k}_host"] = {x: r["result"].get(x) for x in ("hostname", "netns", "kernel")}
        for k in ("emulator", "emulator2"):
            invoke(st, k, "boot", session, variant="cores2")
        for k in ("emulator", "emulator2"):
            results[f"{k}_boot"] = poll(st, k, session, "status", lambda r: r.get("boot_sec") or r.get("running") is False, limit=600)
            say(k, results[f"{k}_boot"])
            if not results[f"{k}_boot"].get("boot_sec"):
                results[f"{k}_log"] = invoke(st, k, "log", session)["result"]
    out = LAB / f"result-{a.name}{'-alt' if a.alt else ''}{f'-nofile{a.nofile}' if a.nofile else ''}-{time.strftime('%Y%m%dT%H%M%S')}.json"
    out.write_text(json.dumps(results, indent=1))
    say("wrote", out)
    if not a.keep:
        end_session(st, session)


def end_session(st, session):
    c = boto3.client("bedrock-agentcore", region_name=st["region"])
    c.delete_capacity_provider_session(capacityProviderId=st["capacity_provider_id"], sessionId=session)
    say("session deleted")


def cmd_invoke(a):
    st = load()
    extra = {"variant": a.variant} if a.variant else {}
    if a.job:
        extra["job"] = a.job
    r = invoke(st, a.runtime, a.action, a.session, **extra)
    if "png_b64" in r.get("result", {}):
        r["result"]["png_b64"] = f"<{len(r['result']['png_b64'])} chars>"
    print(json.dumps(r, indent=1))


# ---------------------------------------------------------------- cleanup


def cleanup(a):
    st = load()
    if not st:
        return say("no state")
    s, ec2, iam, ctl, ecr = clients(st)
    dp = s.client("bedrock-agentcore")
    for sess in st.get("sessions", []):
        try:
            dp.delete_capacity_provider_session(capacityProviderId=st["capacity_provider_id"], sessionId=sess)
        except Exception as e:  # noqa: BLE001
            say("session", type(e).__name__)
    for key, rt in st.get("runtimes", {}).items():
        try:
            ctl.delete_agent_runtime(agentRuntimeId=rt["id"])
        except ctl.exceptions.ResourceNotFoundException:
            pass
    for rt in st.get("runtimes", {}).values():
        while True:
            try:
                ctl.get_agent_runtime(agentRuntimeId=rt["id"])
                time.sleep(5)
            except ctl.exceptions.ResourceNotFoundException:
                break
    if cp := st.get("capacity_provider_id"):
        for _ in range(30):  # the provider refuses deletion until its runtimes are fully gone
            try:
                ctl.delete_capacity_provider(capacityProviderId=cp)
                break
            except ctl.exceptions.ResourceNotFoundException:
                break
            except ctl.exceptions.ValidationException as e:
                say("capacity provider not yet deletable:", str(e)[:120])
                time.sleep(20)
        while True:
            try:
                say("capacity provider", ctl.get_capacity_provider(capacityProviderId=cp)["status"])
                time.sleep(15)
            except ctl.exceptions.ResourceNotFoundException:
                break
    if st.get("repo"):
        try:
            ecr.delete_repository(repositoryName=st["name"], force=True)
        except ecr.exceptions.RepositoryNotFoundException:
            pass
    logs = s.client("logs")
    for rt in st.get("runtimes", {}).values():
        try:
            logs.delete_log_group(logGroupName=f"/aws/bedrock-agentcore/runtimes/{rt['id']}-DEFAULT")
        except logs.exceptions.ResourceNotFoundException:
            pass
    if st.get("nat"):
        ec2.delete_nat_gateway(NatGatewayId=st["nat"])
        ec2.get_waiter("nat_gateway_deleted").wait(NatGatewayIds=[st["nat"]])
    if st.get("eip"):
        ec2.release_address(AllocationId=st["eip"])
    if st.get("igw"):
        ec2.detach_internet_gateway(InternetGatewayId=st["igw"], VpcId=st["vpc"])
        ec2.delete_internet_gateway(InternetGatewayId=st["igw"])
    for sn in st.get("subnets", []):
        ec2.delete_subnet(SubnetId=sn)
    for rtb in st.get("route_tables", []):
        ec2.delete_route_table(RouteTableId=rtb)
    if st.get("sg"):
        ec2.delete_security_group(GroupId=st["sg"])
    if st.get("vpc"):
        ec2.delete_vpc(VpcId=st["vpc"])
    if prof := st.get("instance_profile"):
        iam.remove_role_from_instance_profile(InstanceProfileName=prof, RoleName=prof)
        iam.delete_instance_profile(InstanceProfileName=prof)
    for role in st.get("roles", []):
        for p in iam.list_attached_role_policies(RoleName=role)["AttachedPolicies"]:
            iam.detach_role_policy(RoleName=role, PolicyArn=p["PolicyArn"])
        for p in iam.list_role_policies(RoleName=role)["PolicyNames"]:
            iam.delete_role_policy(RoleName=role, PolicyName=p)
        iam.delete_role(RoleName=role)
    if CLI and shutil.which(CLI):
        for uri in st.get("built_images", []):
            subprocess.run([CLI, "rmi", "-f", uri], capture_output=True)
    STATE.rename(STATE.with_suffix(f".deleted-{time.strftime('%Y%m%dT%H%M%S')}.json"))
    say("cleanup done")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup")
    s.add_argument("--region", default=os.environ.get("AWS_REGION", "us-east-1"))
    s.add_argument("--name", default="kvm-lab")
    s.add_argument("--instance-type", default="m8i.2xlarge")
    s.add_argument("--emulator-base", required=True, help="emu-docker image URI (API 30 is the verified one)")
    s.add_argument("--builder-base", required=True, help="Gradle builder image URI (built from builder/Dockerfile)")
    s.add_argument("--emulator-alt-base", help="optional second emu-docker image (for example API 34), runtime emulator_alt")
    sub.add_parser("images")
    r = sub.add_parser("runtimes")
    r.add_argument("--privileged", action="store_true", help="also create a PRIVILEGED emulator runtime")
    r.add_argument("--second-emulator", action="store_true", help="also create emulator2, for two emulators on one instance")
    sc = sub.add_parser("scenario")
    sc.add_argument("name", choices=["all", "kvm", "emulator", "build-test", "two-emulators"])
    sc.add_argument("--variant", default="default")
    sc.add_argument("--session")
    sc.add_argument("--privileged", action="store_true")
    sc.add_argument("--alt", action="store_true", help="use the emulator_alt runtime")
    sc.add_argument("--nofile", type=int, choices=[1024, 65536, 1048576], help="soft RLIMIT_NOFILE for the emulator (ulimit -Sn)")
    sc.add_argument("--keep", action="store_true", help="keep the session (instance) running afterwards")
    i = sub.add_parser("invoke")
    i.add_argument("runtime", choices=["emulator", "builder", "emulator_priv", "emulator2", "emulator_alt"])
    i.add_argument("action")
    i.add_argument("--session", required=True)
    i.add_argument("--variant")
    i.add_argument("--job")
    sub.add_parser("cleanup")
    a = p.parse_args()
    {"setup": setup, "images": images, "runtimes": runtimes, "scenario": scenario, "invoke": cmd_invoke, "cleanup": cleanup}[a.cmd](a)


if __name__ == "__main__":
    main()
