# Deploying to AWS: Amazon Neptune + Amazon Bedrock AgentCore Runtime

The local quick start (Neo4j) needs nothing in AWS but Bedrock model access.
This guide moves the same agent to production: the graph on Amazon Neptune,
the agent on AgentCore Runtime inside the same VPC. No code changes — only
environment variables.

![Deployed architecture](architecture/architecture.en.png)

*Diagram source: [`architecture/architecture.mjs`](architecture/architecture.mjs) (Excalidraw; the `.excalidraw` files open at excalidraw.com).*

Nothing is publicly reachable: Neptune has no public endpoint, the bastion has
no inbound rules or public IP, and the runtime is invoked with IAM-signed
requests.

> **Verified 2026-11-30** in us-east-1, following exactly the steps below with
> the sample dataset: stack create (`db.t4g.medium` writer), bulk load,
> `kgagent validate --graph` and `pytest -m integration` against Neptune
> through an SSM tunnel (all pass, with the same results as Neo4j), the full
> eval with the graph on Neptune, and an AgentCore Runtime in VPC mode answering
> single-turn, follow-up and Korean questions from Neptune. The VPC has no
> internet route; image pull, model calls and logs all used the VPC endpoints.
>
> **Instance size.** The test used a `db.t4g.medium` writer. With 4 eval workers
> querying at once it intermittently returned `MemoryLimitExceededException`
> ("Operation terminated (out of memory)") on queries that are trivial for this
> data; its `FreeableMemory` sat at about 0.5–0.7 GB. The backend now retries
> Neptune's documented transient errors with backoff, but size the writer for
> your concurrency: keep t4g for single-user trials, and use r6g/r7g for
> anything shared.

## 1. Network, Neptune and roles

```bash
REGION=us-east-1
aws ec2 describe-availability-zones --region $REGION \
  --query 'AvailabilityZones[].[ZoneName,ZoneId]' --output table   # pick 2 AgentCore-supported AZ IDs

aws cloudformation deploy \
  --template-file infra/neptune.yaml \
  --stack-name kg-agent \
  --region $REGION \
  --capabilities CAPABILITY_IAM \
  --parameter-overrides \
      DataBucket=<your-bulk-load-bucket> \
      AvailabilityZoneA=us-east-1a AvailabilityZoneB=us-east-1b
      # Default writer: db.r6g.large. db.t4g.medium (4 GB) is fine for a single-user trial,
      # but under concurrency it returns MemoryLimitExceededException even on tiny graphs.

aws cloudformation describe-stacks --stack-name kg-agent --region $REGION \
  --query 'Stacks[0].Outputs' --output table
```

The stack creates a private VPC, a single-writer Neptune cluster (IAM auth,
encryption, deletion protection), an SSM-managed bastion, and — with
`EnableAgentCoreAccess=true` (default) — the agent security group, the VPC
endpoints AgentCore needs without NAT, and a least-privilege execution role
(read-only `neptune-db:ReadDataViaQuery`, Bedrock invoke for one inference
profile, ECR pull, logs).

AgentCore places ENIs only in supported AZ **IDs** (for example `use1-az1`,
`use1-az2`, `use1-az4` in us-east-1; `apne2-az1..3` in ap-northeast-2). AZ
*names* map to different IDs per account, so check the table above.

## 2. Load your data

```bash
kgagent validate --spec graph.yaml --data                 # check the CSVs first
kgagent ingest --spec graph.yaml --target neptune-bulk --out build/bulk
aws s3 sync build/bulk/ s3://<your-bulk-load-bucket>/kg/ --region $REGION
```

The bulk files put each node's identity in both `:ID` and an `_id` property —
the tools look nodes up by the property. The `/loader` API is reachable only
inside the VPC, so run `infra/load_neptune.sh` on the bastion with SSM Run
Command (the bastion has `curl` but no internet, which is all the script needs):

```bash
out() { aws cloudformation describe-stacks --stack-name kg-agent --region $REGION \
  --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text; }
INSTANCE=$(out BastionInstanceId); ENDPOINT=$(out NeptuneEndpoint); ROLE=$(out BulkLoadRoleArn)

SCRIPT=$(base64 < infra/load_neptune.sh | tr -d '\n')
CMD_ID=$(aws ssm send-command --region $REGION --instance-ids $INSTANCE \
  --document-name AWS-RunShellScript --query Command.CommandId --output text \
  --parameters "{\"commands\":[\"echo $SCRIPT | base64 -d > /tmp/load_neptune.sh\",
    \"bash /tmp/load_neptune.sh $ENDPOINT s3://<your-bulk-load-bucket>/kg/ $ROLE $REGION\"],
    \"executionTimeout\":[\"3600\"]}")

aws ssm get-command-invocation --region $REGION --command-id $CMD_ID --instance-id $INSTANCE \
  --query "[Status,StandardOutputContent]" --output text     # repeat until Success: LOAD_COMPLETED
```

## 3. Validate from your laptop through an SSM tunnel

```bash
aws ssm start-session --target $INSTANCE --region $REGION \
  --document-name AWS-StartPortForwardingSessionToRemoteHost \
  --parameters "{\"host\":[\"$ENDPOINT\"],\"portNumber\":[\"8182\"],\"localPortNumber\":[\"8182\"]}"
# keep this running in its own terminal
```

SigV4 signs the `Host` header and the TLS certificate names the real endpoint,
so keep `NEPTUNE_ENDPOINT` set to the real name and point `NEPTUNE_TUNNEL` at
the tunnel. The backend then connects to the tunnel but keeps the real name
for TLS and signing, so there's no `/etc/hosts` edit:

```bash
export NEPTUNE_ENDPOINT=$ENDPOINT NEPTUNE_TUNNEL=127.0.0.1:8182 NEPTUNE_USE_IAM_AUTH=true AWS_REGION=$REGION
kgagent validate --spec graph.yaml --graph     # spec vs live graph, examples and query tools run
pytest -m integration                          # only for the sample dataset
pytest evals/test_output.py -s                 # agent on your laptop, graph on Neptune
kgagent ask --spec graph.yaml --trace "…"
```

Your IAM identity needs `neptune-db:ReadDataViaQuery` on the cluster.

## 4. Deploy the agent on AgentCore Runtime

Build the arm64 image with your spec baked in and push it to ECR (repository
name must start with the stack's `ProjectName` for the execution role to pull
it):

```bash
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
REPO=$ACCOUNT.dkr.ecr.$REGION.amazonaws.com/kg-agent
aws ecr create-repository --repository-name kg-agent --region $REGION
aws ecr get-login-password --region $REGION | docker login --username AWS --password-stdin ${REPO%/*}
docker buildx build --platform linux/arm64 --build-arg SPEC=path/to/graph.yaml -t $REPO:latest --push .
```

Create the runtime in VPC mode with the stack outputs:

```bash
SUBNETS=$(aws cloudformation describe-stacks --stack-name kg-agent --region $REGION \
  --query "Stacks[0].Outputs[?OutputKey=='PrivateSubnetIds'].OutputValue" --output text)
SG=$(aws cloudformation describe-stacks --stack-name kg-agent --region $REGION \
  --query "Stacks[0].Outputs[?OutputKey=='AgentSecurityGroupId'].OutputValue" --output text)
EXEC_ROLE=$(aws cloudformation describe-stacks --stack-name kg-agent --region $REGION \
  --query "Stacks[0].Outputs[?OutputKey=='AgentRuntimeRoleArn'].OutputValue" --output text)

aws bedrock-agentcore-control create-agent-runtime --region $REGION \
  --agent-runtime-name kg_agent \
  --role-arn "$EXEC_ROLE" \
  --agent-runtime-artifact "{\"containerConfiguration\":{\"containerUri\":\"$REPO:latest\"}}" \
  --network-configuration "{\"networkMode\":\"VPC\",\"networkModeConfig\":{\"subnets\":[\"${SUBNETS/,/\",\"}\"],\"securityGroups\":[\"$SG\"]}}" \
  --environment-variables "{\"NEPTUNE_ENDPOINT\":\"$ENDPOINT\",\"NEPTUNE_USE_IAM_AUTH\":\"true\",\"AWS_REGION\":\"$REGION\",\"LLM_MODEL_ID\":\"global.anthropic.claude-opus-5-5\"}"
```

Wait until `aws bedrock-agentcore-control get-agent-runtime --agent-runtime-id <id>`
reports `READY` (about a minute), then invoke it with IAM credentials (no
public URL is created). The session id must be at least 33 characters; reuse it
for follow-up questions in the same conversation:

```bash
aws bedrock-agentcore invoke-agent-runtime --region $REGION \
  --agent-runtime-arn <runtime-arn> \
  --runtime-session-id "$(uuidgen)-session" \
  --content-type application/json \
  --payload '{"prompt": "Which tier-1 services have no runbook?"}' \
  --cli-binary-format raw-in-base64-out out.json && cat out.json
```

The entrypoint (`kgagent/app.py`) loads the spec at container start and fails
fast on a bad spec; the agent and its Neptune connection pool are created on
the first request and reused.

### Seoul (ap-northeast-2)

Everything above works in ap-northeast-2: use `global.anthropic.claude-opus-5-5`
(global cross-region inference profile) and AgentCore-supported AZ IDs
`apne2-az1..3`.

## Tear down

Neptune has deletion protection on. Delete the AgentCore runtime first, then:

```bash
aws neptune modify-db-cluster --db-cluster-identifier kg-agent-cluster \
  --no-deletion-protection --apply-immediately --region $REGION
aws cloudformation delete-stack --stack-name kg-agent --region $REGION
```

AgentCore ENIs can linger for up to 8 hours after a runtime is deleted, which
can delay deleting the subnets.
