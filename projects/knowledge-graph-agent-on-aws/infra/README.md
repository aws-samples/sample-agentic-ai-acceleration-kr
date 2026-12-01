# Infrastructure

| File | Purpose |
|---|---|
| `neptune.yaml` | CloudFormation: private VPC (no internet gateway/NAT), Neptune cluster with IAM auth, S3 gateway endpoint for bulk load, SSM-only bastion, and — with `EnableAgentCoreAccess=true` — the agent security group, the VPC endpoints AgentCore Runtime needs (ECR, Logs, Bedrock runtime) and a least-privilege execution role. |
| `load_neptune.sh` | Starts and polls a Neptune bulk load using only `curl --aws-sigv4` and IMDSv2, so it runs on the bastion with no internet access and no pip. |

Step-by-step deployment, data load, SSM tunnel and AgentCore Runtime setup:
[../docs/deploy.md](../docs/deploy.md).

Nothing here is reachable from the internet: Neptune has no public endpoint,
the bastion has no inbound rules, key pair or public IP, and the agent runtime
is invoked with IAM-signed requests. Neptune deletion protection is on; turn it
off explicitly before deleting the stack.
