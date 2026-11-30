#!/usr/bin/env bash
#
# Bulk-load openCypher CSVs (from `kgagent ingest --target neptune-bulk`) into
# Amazon Neptune, SigV4-signed with curl.
#
# Runs ON THE BASTION, which has no internet route (SSM + S3 endpoints only),
# so it uses ONLY preinstalled tools: curl (>= 7.75, for --aws-sigv4) and the
# instance metadata service (IMDSv2) for credentials. No pip / boto3 required.
#
# Usage: load_neptune.sh <neptune-endpoint> <s3-uri> <iam-role-arn> <region> [parallelism]
#
# Parallelism: loading is memory-bound on the writer, and failOnError=TRUE means
# one out-of-memory error cancels the whole job. A 4 GB db.t4g.medium can run out
# of memory on an edge file with a few hundred thousand rows even at LOW; MEDIUM
# is safe on the db.r6g.large (16 GB) writer infra/neptune.yaml provisions.
set -euo pipefail

ENDPOINT="${1:?neptune endpoint host required}"
S3_URI="${2:?s3 uri required, e.g. s3://bucket/prefix}"
ROLE_ARN="${3:?neptune bulk load role arn required}"
REGION="${4:-us-east-1}"
PARALLELISM="${5:-MEDIUM}"

# ── Pull temporary credentials from IMDSv2 ─────────────────────────────
TOKEN=$(curl -sS -X PUT "http://169.254.169.254/latest/api/token" \
  -H "X-aws-ec2-metadata-token-ttl-seconds: 300")
IMDS() { curl -sS -H "X-aws-ec2-metadata-token: $TOKEN" "http://169.254.169.254/latest/$1"; }
ROLE=$(IMDS "meta-data/iam/security-credentials/")
CREDS=$(IMDS "meta-data/iam/security-credentials/$ROLE")
# Minimal JSON field extraction (no jq on the box).
field() { echo "$CREDS" | grep -o "\"$1\" : \"[^\"]*\"" | head -1 | sed 's/.*: "//;s/"//'; }
export AWS_ACCESS_KEY_ID=$(field AccessKeyId)
export AWS_SECRET_ACCESS_KEY=$(field SecretAccessKey)
export AWS_SESSION_TOKEN=$(field Token)

SIGV4=(--aws-sigv4 "aws:amz:${REGION}:neptune-db"
       --user "${AWS_ACCESS_KEY_ID}:${AWS_SECRET_ACCESS_KEY}"
       -H "x-amz-security-token: ${AWS_SESSION_TOKEN}")

# ── Submit the load ────────────────────────────────────────────────────
echo "==> Submitting bulk load"
echo "    endpoint:    ${ENDPOINT}"
echo "    source:      ${S3_URI}"
echo "    parallelism: ${PARALLELISM}"
# userProvidedEdgeIds=TRUE: the edge CSVs written by kgagent carry a :ID column.
# With FALSE, Neptune rejects them ("Invalid header, id field is not allowed").
BODY=$(cat <<JSON
{"source":"${S3_URI}","format":"opencypher","iamRoleArn":"${ROLE_ARN}","region":"${REGION}","failOnError":"TRUE","parallelism":"${PARALLELISM}","queueRequest":"TRUE","userProvidedEdgeIds":"TRUE"}
JSON
)
RESP=$(curl -sS "${SIGV4[@]}" -X POST "https://${ENDPOINT}:8182/loader" \
  -H 'Content-Type: application/json' -d "${BODY}")
echo "${RESP}"
LOAD_ID=$(echo "${RESP}" | grep -o '"loadId" : "[^"]*"' | sed 's/.*: "//;s/"//')
if [ -z "${LOAD_ID}" ]; then echo "==> could not parse loadId; aborting"; exit 1; fi
echo "==> loadId: ${LOAD_ID}"

# ── Poll until terminal ────────────────────────────────────────────────
echo "==> Polling status"
while true; do
  # Refresh creds each loop in case the job runs long (IMDS creds are short-lived).
  CREDS=$(IMDS "meta-data/iam/security-credentials/$ROLE")
  export AWS_ACCESS_KEY_ID=$(field AccessKeyId)
  export AWS_SECRET_ACCESS_KEY=$(field SecretAccessKey)
  export AWS_SESSION_TOKEN=$(field Token)
  SIGV4=(--aws-sigv4 "aws:amz:${REGION}:neptune-db"
         --user "${AWS_ACCESS_KEY_ID}:${AWS_SECRET_ACCESS_KEY}"
         -H "x-amz-security-token: ${AWS_SESSION_TOKEN}")

  # details=false: the feedCount block repeats per-file LOAD_* values that are
  # easy to mistake for the job status. Ask only for the summary and read the
  # LOAD_* that follows "overallStatus".
  S=$(curl -sS "${SIGV4[@]}" "https://${ENDPOINT}:8182/loader/${LOAD_ID}")
  STATUS=$(echo "$S" | tr -d '\n' | sed 's/.*"overallStatus"//' | grep -o 'LOAD_[A-Z_]*' | head -1)
  RECS=$(echo "$S" | grep -o '"totalRecords" : [0-9]*' | head -1 | grep -o '[0-9]*')
  echo "    ${STATUS} — ${RECS:-0} records"
  case "${STATUS}" in
    LOAD_COMPLETED) echo "==> LOAD COMPLETED"; echo "$S"; exit 0 ;;
    LOAD_IN_QUEUE|LOAD_NOT_STARTED|LOAD_IN_PROGRESS) sleep 15 ;;
    *) echo "==> LOAD ENDED: ${STATUS}"; echo "$S"; exit 1 ;;
  esac
done
