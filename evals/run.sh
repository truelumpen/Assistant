#!/usr/bin/env bash
# Runs the evals inside the app container and saves the table to evals/results.md.
# Usage: ./evals/run.sh [group ...]   groups: length facts tools plugins prompt tasks computer
set -euo pipefail
cd "$(dirname "$0")/.."
# A throwaway database inside the container, removed afterwards.
docker compose exec -T -e DATA_DIR=/tmp/evals -e SCHEDULER=false app python -m evals.run "$@" </dev/null > evals/results.md
docker compose exec -T app rm -rf /tmp/evals </dev/null
# The purchase eval signs up a fresh eval-* user on Buysen each run: remove them and their purchases.
docker exec -i buysen python - <<'PY' || echo "Buysen eval users not removed" >&2
import sqlite3
db = sqlite3.connect("/app/data/buysen.db")
ids = [r[0] for r in db.execute("SELECT id FROM users WHERE name_ LIKE 'eval-%'")]
marks = ",".join("?" * len(ids))
for table in ("events", "reviews"):
    db.execute(f"DELETE FROM {table} WHERE user_id IN ({marks})", ids)
db.execute(f"DELETE FROM users WHERE id IN ({marks})", ids)
db.commit()
PY
cat evals/results.md
