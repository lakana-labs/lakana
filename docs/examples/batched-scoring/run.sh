#!/usr/bin/env bash
set -euo pipefail
# The how-to "Score a large table in batches": customers in silver, a small model trained on them
# one batch at a time, and a scoring asset that reads them in batches and yields one result per
# batch, which Lakana writes as one new version of the table. The data is small, as every
# example's is (2,500 rows in batches of 1,000, the smallest batch); a real table is larger. The page
# shows the files and the regions; the lines between regions are the checks. Run by
# scripts/run_docs_examples.sh, which starts the local instance and sets EXAMPLE_DIR and WORK.
#
# As in "Build a training set", the project gets the checkout's lakana wheel from a folder
# `wheelhouse`; everything else comes from the public index, so the example needs a network
# connection:
#   uv build --package lakana --wheel --out-dir DIR && export LAKANA_TEST_WHEELHOUSE=DIR
: "${LAKANA_TEST_WHEELHOUSE:?set LAKANA_TEST_WHEELHOUSE to a folder that holds the lakana wheel (uv build --package lakana --wheel --out-dir DIR)}"
cd "$WORK"
export COLUMNS=120

git config --global user.name "Your Name"
git config --global user.email "you@example.com"

lakana init shop --no-sample >/dev/null
cd shop
cp -R "$EXAMPLE_DIR/project/." .

mkdir wheelhouse
cp "$LAKANA_TEST_WHEELHOUSE"/lakana-[0-9]*.whl wheelhouse/
test "$(find wheelhouse -type f | wc -l)" -eq 1
python3 - <<'PY'
import glob
version = glob.glob("wheelhouse/lakana-[0-9]*.whl")[0].split("/")[-1].split("-")[1]
text = open("pyproject.toml").read()
assert "==<version>" in text
text = text.replace("==<version>", "==" + version)
text += """
[[tool.uv.index]]
name = "lakana"
url = "wheelhouse"
format = "flat"
explicit = true

[tool.uv.sources]
lakana = { index = "lakana" }
"""
open("pyproject.toml", "w").write(text)
PY
export UV_NO_PROGRESS=1 UV_PYTHON="$(command -v python3)"
uv lock >/dev/null 2>&1
test -f uv.lock

git init -q
git add -A
git commit -q -m "Churn scores in batches"

# docs:start deploy
lakana repo create shop --kind local --url "$PWD"
lakana deploy --env dev
# docs:end deploy

# docs:start run
lakana run --env dev
# docs:end run
out=$(lakana --output json runs list --env dev --limit 1)
run_id=$(python3 -c '
import json, sys
(run,) = json.loads(sys.argv[1])["items"]
assert run["status"] == "succeeded", run
print(run["id"])
' "$out")

# The scoring asset got three batches, one at a time: 1,000, 1,000 and 500 customers.
log=$(lakana runs logs "$run_id" --env dev --task gold.churn_scores)
test "$(grep -c 'scoring 1000 customers' <<<"$log")" -eq 2
test "$(grep -c 'scoring 500 customers' <<<"$log")" -eq 1

# The model's averages are sums over batches that arrive in any order, so their last digits vary
# from run to run; the scores are rounded to three places, which the page shows.
# docs:start query
lakana sql "SELECT * FROM gold.churn_scores ORDER BY customer_id LIMIT 3" --env dev
# docs:end query
out=$(lakana --output json sql "SELECT count(*) AS n, min(churn_risk) AS low, max(churn_risk) AS high FROM gold.churn_scores" --env dev)
python3 -c '
import json, sys
(row,) = json.loads(sys.argv[1])
assert row["n"] == 2_500, row
assert row["low"] == 0.0 and row["high"] == 1.0, row
' "$out"
out=$(lakana --output json sql "SELECT customer_id, round(churn_risk, 4) AS risk FROM gold.churn_scores WHERE customer_id < 3 ORDER BY customer_id" --env dev)
python3 -c '
import json, sys
rows = [(r["customer_id"], r["risk"]) for r in json.loads(sys.argv[1])]
assert rows == [(0, 1.0), (1, 0.926), (2, 0.852)], rows
' "$out"

# A second run writes every row again, as one new version of the table.
out=$(lakana --output json table show gold.churn_scores --env dev)
first=$(python3 -c 'import json, sys; print(json.loads(sys.argv[1])["snapshot_id"])' "$out")
lakana run --env dev --select gold.churn_scores >/dev/null
out=$(lakana --output json table show gold.churn_scores --env dev)
python3 -c '
import json, sys
table = json.loads(sys.argv[1])
assert str(table["snapshot_id"]) != sys.argv[2], table
' "$out" "$first"

# A function that yields writes by replace or append only: the deploy refuses a merge in words.
python3 - <<'PY'
path = "assets/gold/churn_scores.py"
text = open(path).read()
old = '''        "model": "gold.churn_model",
    }
)'''
assert old in text
open(path, "w").write(text.replace(old, '''        "model": "gold.churn_model",
    },
    write="merge",
    key=["customer_id"],
)'''))
PY
git commit -q -am "Scores by merge"
status=0
out=$(lakana deploy --env dev --dry-run 2>&1) || status=$?
echo "the refused dry run exited with status $status"
test "$status" -ne 0
tr -s '\n ' ' ' <<<"$out" | grep -Fq 'a function that yields batches writes with write="replace" or write="append"; write="merge" needs every row at once: return one DataFrame instead'
