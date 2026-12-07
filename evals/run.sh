#!/usr/bin/env bash
# Runs the evals inside the app container and saves the table to evals/results.md.
# Usage: ./evals/run.sh [group ...]   groups: length tools plugins computer
set -euo pipefail
cd "$(dirname "$0")/.."
# A throwaway database inside the container, removed afterwards.
docker compose exec -T -e DATA_DIR=/tmp/evals app python -m evals.run "$@" </dev/null > evals/results.md
docker compose exec -T app rm -rf /tmp/evals </dev/null
cat evals/results.md
