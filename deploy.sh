#!/usr/bin/env bash
# Update the server to the latest commit and restart what changed.
set -euo pipefail
cd "$(dirname "$0")"
git pull --ff-only
docker compose --profile build build   # includes the computer image
docker compose up -d --remove-orphans
docker image prune -f > /dev/null      # old layers would slowly fill the disk
curl -fsS --retry 5 --retry-connrefused localhost:8100/health && echo " deployed"
