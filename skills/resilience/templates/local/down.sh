#!/usr/bin/env bash
# Tears down the test environment and deletes its data. Only touches this compose's containers and volumes.
set -euo pipefail
cd "$(dirname "$0")"
docker compose -f docker-compose.chaos.yaml -f docker-compose.app.yaml --profile two down -v --remove-orphans
