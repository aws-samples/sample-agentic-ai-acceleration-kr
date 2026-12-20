#!/usr/bin/env bash
# Backup agent-platform state before full destruction.
#
#   ./backup.sh [output-dir]     Default: ~/ap-backup-<timestamp>
#
# Backups: DynamoDB tables, S3 buckets, Terraform state, Cognito users,
# AgentCore metadata (runtimes, memories, gateways).
#
# Not included: password resets (Cognito passwords cannot be exported),
# AgentCore Memory events (no official import), registry records (recreated
# with new IDs after registry destroy).
#
#   environment: PROJECT (default bap), BUCKET_SUFFIX (the stack's bucket_suffix
#                tfvar, if it set one)
set -euo pipefail
umask 077
script_dir=$(cd -- "$(dirname -- "$0")" && pwd)

export AWS_REGION="${AWS_REGION:-ap-northeast-1}"
AWS_PAGER=""; export AWS_PAGER

project="${PROJECT:-bap}"
acct=$(aws sts get-caller-identity --query Account --output text)
stamp=$(date -u +%Y%m%dT%H%M%SZ)
out="${1:-$HOME/ap-backup-$stamp}"
if [[ -d "$out" && -n "$(ls -A -- "$out")" ]]; then
  echo "Use an empty backup directory" >&2
  exit 1
fi
mkdir -p -- "$out"
chmod 700 -- "$out"
mkdir -p -- "$out"/{dynamodb,s3,terraform,cognito,agentcore}
touch "$out/IN_PROGRESS"

log() { printf '\033[0;34m[%s]\033[0m %s\n' "$(date +%H:%M:%S)" "$*"; }
# The names are predictable and the S3 ones carry no account id, so a bucket under
# that name may belong to another account and still be readable. Read only ours.
owned() { aws s3api head-bucket --bucket "$1" --expected-bucket-owner "$acct" >/dev/null 2>&1; }

log "Output: $out (account $acct, region $AWS_REGION, project $project)"

# DynamoDB
for t in threads users usage artifacts knowledge-bases prefs; do
  tbl="$project-$t"
  log "DynamoDB $tbl: backup + scan"
  aws dynamodb create-backup --table-name "$tbl" --backup-name "$tbl-$stamp" \
    --query 'BackupDetails.BackupArn' --output text >> "$out/dynamodb/backup-arns.txt"
  aws dynamodb describe-table --table-name "$tbl" --output json > "$out/dynamodb/$tbl.describe.json"
  aws dynamodb scan --consistent-read --table-name "$tbl" --output json > "$out/dynamodb/$tbl.json"
done

# S3
for b in artifacts knowledge skills; do
  bkt="$project-$b-$AWS_REGION${BUCKET_SUFFIX:-}"
  log "S3 $bkt → $out/s3/$b"
  owned "$bkt" || { log "Missing or inaccessible bucket $bkt"; exit 1; }
  mkdir -p "$out/s3/$b"
  opts=()
  if [[ "$b" == artifacts ]]; then
    python3 "$script_dir/thread_snapshots.py" capture "$bkt" "$acct" "$out/dynamodb/$project-threads.json" "$out/thread-snapshots"
    opts=(--exclude 'thread-state/*')
  fi
  aws s3 sync "s3://$bkt" "$out/s3/$b" --quiet "${opts[@]}"
done

# Terraform state
log "Terraform state"
tf_state_bucket="$project-tfstate-$acct"
owned "$tf_state_bucket" || log "  ($tf_state_bucket not found, or not owned by account $acct — skipped)"
owned "$tf_state_bucket" && aws s3 sync "s3://$tf_state_bucket/" "$out/terraform/tfstate/" --quiet 2>/dev/null || true

# Cognito
log "Cognito users"
pool=$(aws cognito-idp list-user-pools --max-results 20 \
  --query "UserPools[?Name=='$project-user-pool'].Id" --output text 2>/dev/null || true)
if [[ -n "$pool" ]]; then
  echo "$pool" > "$out/cognito/pool-id.txt"
  aws cognito-idp list-users --user-pool-id "$pool" --output json > "$out/cognito/users.json" 2>/dev/null || true
fi

# AgentCore
log "AgentCore metadata"
aws bedrock-agentcore-control list-agent-runtimes --output json > "$out/agentcore/runtimes.json" 2>/dev/null || true
aws bedrock-agentcore-control list-memories --output json > "$out/agentcore/memories.json" 2>/dev/null || true
aws bedrock-agentcore-control list-gateways --output json > "$out/agentcore/gateways.json" 2>/dev/null || true

mv "$out/IN_PROGRESS" "$out/COMPLETE"
log "Done."
du -sh "$out"/* 2>/dev/null | sed 's/^/   /'
