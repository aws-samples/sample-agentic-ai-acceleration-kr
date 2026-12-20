#!/usr/bin/env bash
# Read the bearer header from stdin so the token stays out of curl's argv.
set +x
set -euo pipefail

export -n API_TOKEN
if [[ -z "${API_TOKEN:-}" ]]; then
    exec curl --disable --silent --show-error "$@"
fi
if [[ "$API_TOKEN" == *$'\r'* || "$API_TOKEN" == *$'\n'* ]]; then
    echo 'API_TOKEN must be a single line' >&2
    exit 1
fi

exec curl --disable --silent --show-error --header @- "$@" <<<"Authorization: Bearer $API_TOKEN"
