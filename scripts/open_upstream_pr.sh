#!/usr/bin/env bash
set -euo pipefail

exec python3 -E -s "$(dirname "$0")/submit_upstream.py" \
  leejongyoung/egovframe-docs eGovFramework/egovframe-docs "$@"
