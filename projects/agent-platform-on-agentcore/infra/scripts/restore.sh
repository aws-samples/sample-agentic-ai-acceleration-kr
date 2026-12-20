#!/usr/bin/env bash
# Restore agent-platform from backup.sh output.
#
#   ./restore.sh <backup_dir> rehearsal [components]   Restore to temp names, verify, clean up
#   ./restore.sh <backup_dir> live      [components]   Restore to actual resources
#
#   components: comma-separated, default all = ddb,s3,cognito
#   environment: KEEP=1  skip cleanup after rehearsal
#               FORCE=1 skip non-empty target check for live
#               BUCKET_SUFFIX  the stack's bucket_suffix tfvar, if it set one
#
# Supported backup components: DynamoDB, S3, Cognito users
# Not supported: AgentCore Memory events (no official import)
set -uo pipefail
script_dir=$(cd -- "$(dirname -- "$0")" && pwd)

export AWS_REGION="${AWS_REGION:-ap-northeast-1}"
AWS_PAGER=""; export AWS_PAGER

project="${PROJECT:-bap}"
bdir="${1:?backup_dir}"; mode="${2:?rehearsal|live}"; comps="${3:-all}"
[[ "$mode" == rehearsal || "$mode" == live ]] || { echo "mode must be rehearsal|live"; exit 2; }
[[ "$comps" == all ]] && comps="ddb,s3,cognito"
has() { [[ ",$comps," == *",$1,"* ]]; }

[[ -d "$bdir" && ! -e "$bdir/IN_PROGRESS" ]] || { echo "Incomplete or missing backup"; exit 1; }
acct=$(aws sts get-caller-identity --query Account --output text) || exit 1
stamp=$(python3 -c 'import secrets; print(secrets.token_hex(5))') || exit 1
sfx="rt$stamp"
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT

declare -a RESULTS=() TEMP_TABLES=() TEMP_BUCKETS=()
failed=0
snapshots_ready=0
log()  { printf '\033[0;34m[%s]\033[0m %s\n' "$(date +%H:%M:%S)" "$*"; }
pass() { RESULTS+=("PASS  $1"); printf '\033[0;32m[PASS]\033[0m %s\n' "$1"; }
fail() { failed=1; RESULTS+=("FAIL  $1"); printf '\033[0;31m[FAIL]\033[0m %s\n' "$1"; }
py()   { python3 "$@"; }

ddb_target() { [[ $mode == live ]] && echo "$1" || echo "$1-$sfx"; }

ddb_create_like() {
  py - "$1" "$2" > "$work/ct.json" <<'PY' || return 1
import json,sys
t=json.load(open(sys.argv[1]))["Table"]
o={"TableName":sys.argv[2],"KeySchema":t["KeySchema"],"AttributeDefinitions":t["AttributeDefinitions"],"BillingMode":"PAY_PER_REQUEST"}
g=[{"IndexName":x["IndexName"],"KeySchema":x["KeySchema"],"Projection":x["Projection"]} for x in t.get("GlobalSecondaryIndexes",[])]
if g: o["GlobalSecondaryIndexes"]=g
print(json.dumps(o))
PY
  aws dynamodb create-table --cli-input-json "file://$work/ct.json" --query TableDescription.TableStatus --output text || return 1
  TEMP_TABLES+=("$2")
  aws dynamodb wait table-exists --table-name "$2"
}

ddb_batch_write() {
  py - "$1" "$2" "$work" <<'PY' || return 1
import json,sys
items=json.load(open(sys.argv[1]))["Items"]; tbl=sys.argv[2]; w=sys.argv[3]; n=0
for i in range(0,len(items),25):
    json.dump({tbl:[{"PutRequest":{"Item":x}} for x in items[i:i+25]]},open(f"{w}/bw-{n:04d}.json","w")); n+=1
print(n)
PY
  for bwf in "$work"/bw-*.json; do
    [[ -f "$bwf" ]] || continue
    local req="$bwf" un
    for _ in 1 2 3 4 5; do
      aws dynamodb batch-write-item --request-items "file://$req" --output json > "$work/write-result.json" || return 1
      # An entirely empty successful response has no UnprocessedItems field.
      un=$(py -c 'import json,sys; raw=open(sys.argv[1]).read(); print(json.dumps((json.loads(raw) if raw.strip() else {}).get("UnprocessedItems", {})))' "$work/write-result.json") || return 1
      [[ "$un" == "{}" ]] && break
      echo "$un" > "$work/unproc.json"; req="$work/unproc.json"; sleep 2
    done
    [[ "$un" == "{}" ]] || return 1
    rm -f "$bwf"
  done
}

ddb_compare() {
  aws dynamodb scan --consistent-read --table-name "$2" --output json > "$work/after.json" || return 1
  py - "$1" "$work/after.json" <<'PY'
import json,sys
a=sorted(json.dumps(x,sort_keys=True) for x in json.load(open(sys.argv[1]))["Items"])
b=sorted(json.dumps(x,sort_keys=True) for x in json.load(open(sys.argv[2]))["Items"])
print(f"backup={len(a)} restored={len(b)} identical={a==b}"); sys.exit(0 if a==b else 1)
PY
}

do_ddb() {
  has ddb || return
  for f in "$bdir"/dynamodb/*.json; do
    [[ "$f" == *.describe.json ]] && continue
    local tbl; tbl=$(basename "$f" .json); local tgt; tgt=$(ddb_target "$tbl")
    [[ -f "$f" ]] || { fail "No DynamoDB backup found"; return; }
    local input="$f" bucket
    if [[ "$tbl" == *-threads ]]; then
      bucket="$project-artifacts-$AWS_REGION${BUCKET_SUFFIX:-}"
      [[ "$mode" == live ]] || bucket="$project-artifacts-$sfx-$acct"
      if has s3; then
        [[ "$snapshots_ready" == 1 && -f "$work/$tbl.rebound" ]] || { fail "ddb $tbl: corresponding artifacts restore did not complete"; continue; }
      else
        py "$script_dir/thread_snapshots.py" existing "$bucket" "$acct" "$f" "$bdir/thread-snapshots" "$work/$tbl.rebound" || { fail "ddb $tbl: target snapshots unavailable; include s3"; continue; }
      fi
      input="$work/$tbl.rebound"
    fi
    local n; n=$(py -c 'import json,sys;print(len(json.load(open(sys.argv[1]))["Items"]))' "$input") || { fail "Unreadable scan for $tbl"; continue; }
    if [[ $mode == rehearsal ]]; then
      log "ddb $tbl: create temp table $tgt"; ddb_create_like "${f%.json}.describe.json" "$tgt" >/dev/null || { fail "Could not create $tgt from table description"; continue; }
    else
      local cur; cur=$(aws dynamodb scan --table-name "$tgt" --select COUNT --query Count --output text) || { fail "Could not inspect $tgt"; continue; }
      if [[ "$cur" != 0 && "${FORCE:-0}" != 1 ]]; then fail "ddb $tbl: target not empty (items=$cur), use FORCE=1"; continue; fi
    fi
    log "ddb $tbl: batch-write $n items → $tgt"; ddb_batch_write "$input" "$tgt" >/dev/null || { fail "ddb $tbl: incomplete batch write"; return; }
    local r; r=$(ddb_compare "$input" "$tgt") || { fail "ddb $tbl ($r)"; continue; }
    if [[ "$tbl" == *-threads ]]; then
      py "$script_dir/thread_snapshots.py" verify "$bucket" "$acct" "$work/after.json" "$bdir/thread-snapshots" || { fail "ddb $tbl: stored threads failed to reopen"; continue; }
    fi
    pass "ddb $tbl ($r)"
  done
}

do_s3() {
  has s3 || return
  for d in "$bdir"/s3/*/; do
    [[ -d "$d" ]] || continue
    local b; b=$(basename "$d"); local tgt
    if [[ $mode == live ]]; then tgt="$project-$b-$AWS_REGION${BUCKET_SUFFIX:-}"
    else tgt="$project-$b-$sfx-$acct"
      log "s3 $b: create temp bucket $tgt"
      # A failed create used to be ignored and the sync below ran anyway, into
      # whatever bucket held the name. us-east-1 takes no LocationConstraint.
      local loc=(); [[ "$AWS_REGION" != us-east-1 ]] && loc=(--create-bucket-configuration LocationConstraint="$AWS_REGION")
      if ! aws s3api create-bucket --bucket "$tgt" "${loc[@]}" >/dev/null 2>&1; then
        fail "s3 $b: could not create temp bucket $tgt"; continue
      fi
      TEMP_BUCKETS+=("$tgt")
      if [[ "$b" == artifacts ]]; then
        aws s3api put-bucket-versioning --bucket "$tgt" --expected-bucket-owner "$acct" --versioning-configuration Status=Enabled || { fail "Could not enable versioning on $tgt"; continue; }
      fi
    fi
    # `aws s3 sync` cannot check the owner, and HeadBucket alone answers 200 for
    # any bucket we may read. The live names carry no account id, so another
    # account can hold one and open it to us; backups must not be written there.
    if ! aws s3api head-bucket --bucket "$tgt" --expected-bucket-owner "$acct" >/dev/null 2>&1; then
      fail "s3 $b: $tgt not found, or not owned by account $acct — not restored"; continue
    fi
    if [[ $mode == live && "${FORCE:-0}" != 1 ]]; then
      local cur; cur=$(aws s3 ls "s3://$tgt" --recursive | wc -l) || { fail "Could not inspect $tgt"; continue; }
      if [[ "$cur" != 0 ]]; then fail "s3 $b: target not empty ($cur objects), use FORCE=1"; continue; fi
    fi
    local opts=() verify_opts=()
    if [[ "$b" == artifacts ]]; then
      opts=(--exclude 'thread-state/*')
      verify_opts=(--exclude-snapshots)
    fi
    log "s3 $b: sync and verify files in $tgt"
    aws s3 sync "$d" "s3://$tgt" --quiet "${opts[@]}" || { fail "Could not sync $tgt"; continue; }
    local n; n=$(py "$script_dir/thread_snapshots.py" files "$tgt" "$acct" "$d" "${verify_opts[@]}") || { fail "s3 $b: file verification failed"; continue; }
    if [[ "$b" == artifacts ]]; then
      local scans=("$bdir"/dynamodb/*-threads.json)
      [[ "${#scans[@]}" == 1 && -f "${scans[0]}" ]] || { fail "Missing or ambiguous thread scan"; continue; }
      local tbl; tbl=$(basename "${scans[0]}" .json)
      py "$script_dir/thread_snapshots.py" restore "$tgt" "$acct" "${scans[0]}" "$bdir/thread-snapshots" "$work/$tbl.rebound" || { fail "Snapshot restore or content verification failed"; continue; }
      snapshots_ready=1
    fi
    pass "s3 $b (files=$n)"
  done
}

do_cognito() {
  has cognito || return
  [[ -f "$bdir/cognito/pool-id.txt" ]] || { log "cognito: backup not found"; return; }
  local pool; pool=$(cat "$bdir/cognito/pool-id.txt" 2>/dev/null)
  [[ -z "$pool" ]] && { fail "cognito: no pool-id"; return; }
  log "cognito: restoring users from pool $pool"
  if [[ $mode == rehearsal ]]; then
    log "cognito: rehearsal restore not implemented"; fail "cognito: not supported in rehearsal mode"
  else
    log "cognito: users must be manually recreated (passwords not exported); see $bdir/cognito/users.json"
    pass "cognito (manual restore required)"
  fi
}

log "Restore from $bdir (project=$project, mode=$mode, components=$comps)"

do_s3
do_ddb
do_cognito

echo ""
echo "=== Results ==="
for r in "${RESULTS[@]}"; do echo "$r"; done

if [[ "$mode" == rehearsal && "${KEEP:-0}" != 1 ]]; then
  log "Cleaning up rehearsal resources..."
  for tbl in "${TEMP_TABLES[@]}"; do
    aws dynamodb delete-table --table-name "$tbl" >/dev/null || fail "Could not clean $tbl"
  done
  for bkt in "${TEMP_BUCKETS[@]}"; do
    py "$script_dir/thread_snapshots.py" clean "$bkt" "$acct" || fail "Could not clean $bkt"
  done
fi

exit "$failed"
