#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$SCRIPT_DIR/.."
cd "$PROJECT_ROOT"

# .env 로드
if [ -f .env ]; then
  set -a; source .env; set +a
fi

# 기본은 loopback 바인드. 외부 노출이 필요하면 인증 프록시 뒤에서 HOST를 명시적으로 지정할 것.
exec uvicorn api.server:app --host "${HOST:-127.0.0.1}" --port "${PORT:-8000}" --reload
