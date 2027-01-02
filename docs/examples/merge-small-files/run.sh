#!/usr/bin/env bash
set -euo pipefail
# The commands of the how-to "A table with many small files". The page shows the regions; the
# lines between regions are the checks. Run by scripts/run_docs_examples.sh, which starts the
# local instance and sets EXAMPLE_DIR and WORK.
cd "$WORK"
export COLUMNS=100

lakana table create silver.readings --column station:long --column value:double
for station in 1 2 3 4 5 6 7 8; do
  printf 'station,value\n%s,%s.5\n' "$station" "$station" > reading.csv
  lakana table append silver.readings reading.csv
done

files() {
  lakana --output json table show silver.readings |
    python3 -c 'import json, sys; print(json.load(sys.stdin)["file_count"])'
}
test "$(files)" = 8

# docs:start plan
lakana table compact silver.readings --dry-run
# docs:end plan

test "$(files)" = 8

# docs:start compact
lakana table compact silver.readings
# docs:end compact

test "$(files)" = 1
out=$(lakana --output json sql 'SELECT count(*) AS n, sum(value) AS total FROM silver.readings' | tr -d ' \n')
case "$out" in
  *8,40.0* | *'"n":8,"total":40.0'*) ;;
  *) echo "the rows changed: $out" >&2; exit 1 ;;
esac

# docs:start again
lakana table compact silver.readings
# docs:end again

out=$(lakana table health silver.readings)
case "$out" in
  *"Last compaction"*) ;;
  *) echo "no compaction in the health: $out" >&2; exit 1 ;;
esac
