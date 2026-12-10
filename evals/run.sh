#!/usr/bin/env bash
# Runs the evals inside the app container and saves the table to evals/results.md.
# Usage: ./evals/run.sh [group ...]   groups: length facts tools plugins prompt tasks computer
set -euo pipefail
cd "$(dirname "$0")/.."

# A throwaway database in a folder of this run's own: two runs at once, or one
# that died, can't share or delete each other's.
dir=$(docker compose exec -T app mktemp -d /tmp/evals.XXXXXX </dev/null | tr -d '\r')
results=$(mktemp)

# Runs however the script ends, a failed or interrupted run included.
cleanup() {
  # The purchase eval signs up new Buysen accounts and writes their names down.
  # Those accounts, by exact name, are removed with their purchases; no pattern
  # that a real customer's name could also match.
  names=$(docker compose exec -T app cat "$dir/buysen-users.txt" </dev/null 2>/dev/null | tr -d '\r' || true)
  docker compose exec -T app rm -rf "$dir" </dev/null || echo "Eval folder $dir not removed" >&2
  rm -f "$results"
  [ -n "$names" ] || return 0
  # shellcheck disable=SC2086  # one argument per name
  docker exec -i buysen python - $names <<'PY' || echo "Buysen eval accounts not removed: $names" >&2
import re, sqlite3, sys
names = [n for n in sys.argv[1:] if re.fullmatch(r"eval-[0-9a-f]{6}", n)]
db = sqlite3.connect("/app/data/buysen.db")
marks = ",".join("?" * len(names))
ids = [r[0] for r in db.execute(f"SELECT id FROM users WHERE name_ IN ({marks})", names)]
marks = ",".join("?" * len(ids))
for table in ("events", "reviews"):
    db.execute(f"DELETE FROM {table} WHERE user_id IN ({marks})", ids)
db.execute(f"DELETE FROM users WHERE id IN ({marks})", ids)
db.commit()
PY
}
trap cleanup EXIT

docker compose exec -T -e DATA_DIR="$dir" -e SCHEDULER=false app python -m evals.run "$@" </dev/null > "$results"
cp "$results" evals/results.md   # only a finished run replaces the last results
cat evals/results.md
