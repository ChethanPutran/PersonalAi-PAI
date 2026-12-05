#!/usr/bin/env bash
# Usage: scripts/run_backend_docker.sh [dev|prod]   (default: dev)
set -euo pipefail
cd "$(dirname "$0")/.."
case "${1:-dev}" in
  dev)  docker compose -f compose.dev.yaml up --build ;;
  prod) docker compose up -d --build ;;
  *) echo "usage: $0 [dev|prod]" >&2; exit 1 ;;
esac
