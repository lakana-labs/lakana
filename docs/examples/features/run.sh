#!/usr/bin/env bash
set -euo pipefail
# The reference "Feature tables": an event-time feature table (each customer's revenue per day)
# and one that keeps history (each customer's segment), both read from the orders in silver; the
# generated checks over key and time; and a deploy that refuses a feature table whose time is in
# its key. The page shows the files and the regions; the lines between regions are the checks.
# Run by scripts/run_docs_examples.sh, which starts the local instance and sets EXAMPLE_DIR and
# WORK.
cd "$WORK"
export COLUMNS=120

git config --global user.name "Your Name"
git config --global user.email "you@example.com"

lakana init shop --no-sample >/dev/null
cd shop
cp -R "$EXAMPLE_DIR/project/." .
git init -q
git add -A
git commit -q -m "Two feature tables about customers"
lakana repo create shop --kind local --url "$PWD" >/dev/null
lakana deploy --env dev >/dev/null
lakana run --env dev >/dev/null
# The run's id, as `lakana runs list --env dev` shows it first.
RUN_ID=$(lakana --output json runs list --env dev --limit 1 | python3 -c 'import json,sys; print(json.load(sys.stdin)["items"][0]["id"])')

# One row per customer and day, with that day's revenue, known at the midnight after the day.
out=$(lakana --output json sql "SELECT customer_id, CAST(event_time AS VARCHAR) AS event_time, revenue FROM gold.customer_revenue ORDER BY ALL" --env dev)
python3 -c '
import json, sys
rows = [(r["customer_id"], r["event_time"], float(r["revenue"])) for r in json.loads(sys.argv[1])]
assert rows == [
    ("C-001", "2026-01-11 00:00:00", 40.0),
    ("C-001", "2026-01-13 00:00:00", 80.0),
    ("C-002", "2026-01-16 00:00:00", 30.0),
], rows
' "$out"

# The history feature table holds one open version per customer, valid from the earliest time.
out=$(lakana --output json sql "SELECT customer_id, segment, is_current, valid_to IS NULL AS open FROM gold.customer_segments ORDER BY customer_id" --env dev)
python3 -c '
import json, sys
rows = [(r["customer_id"], r["segment"], r["is_current"], r["open"]) for r in json.loads(sys.argv[1])]
assert rows == [("C-001", "large", True, True), ("C-002", "small", True, True)], rows
' "$out"

# The generated key checks run over the entity and the time together, and pass. The checks of
# one run are listed by name; without `--run` the newest come first, and two checks that finish
# in the same instant could be listed either way.
outcomes() {
  lakana --output json check list --env dev --run "$RUN_ID" --table "$1" \
    | python3 -c 'import json,sys; print(" ".join(sorted(c["check"] + "=" + c["outcome"] for c in json.load(sys.stdin)["items"] if c["check"].startswith("key_"))))'
}
test "$(outcomes gold.customer_revenue)" = "key_not_null=passed key_unique=passed"

# docs:start check-list
lakana check list --env dev --run "$RUN_ID" --table gold.customer_revenue
# docs:end check-list

# A feature table's key names the entity alone; its time in the key is refused.
cp "$EXAMPLE_DIR/refused/customer_revenue.sql" assets/gold/customer_revenue.sql
git commit -q -am "The time in the key"
# The deploy fails, so the command's exit status is not zero: the region shows the command as a
# reader types it, and the lines around it let the script go on and test the status.
trap - ERR
set +e
# docs:start refused
lakana deploy --env dev --dry-run
# docs:end refused
status=$?
set -e
trap 'echo "run.sh line ${LINENO}: ${BASH_COMMAND}" >&2' ERR
test "$status" -ne 0
out=$(lakana deploy --env dev --dry-run 2>&1 || true)
# The terminal wraps the message; join its lines before looking for it.
tr -s '\n ' ' ' <<<"$out" | grep -Fq '`time:` column `event_time` is also in `key:`; for a feature table `key:` names the entity alone (such as `customer_id`) and `time:` the moment. Remove `event_time` from `key:`.'
