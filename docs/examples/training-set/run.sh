#!/usr/bin/env bash
set -euo pipefail
# The how-to "Build a training set": orders in silver, a feature table (each customer's revenue
# per day), a spine (the customers and moments a churn model learns from, with the label) and a
# Python asset that declares a training set over them and writes the frame it gets. The page
# shows the files and the regions; the lines between regions are the checks. Run by
# scripts/run_docs_examples.sh, which starts the local instance and sets EXAMPLE_DIR and WORK.
#
# A Python asset's packages are installed by the worker with uv. This runner runs the checkout,
# whose version of lakana is on no index, so the project gets the checkout's wheel in a folder
# `wheelhouse` and a uv index that only lakana may use (as in the tutorial "Train a model and
# score with it"); everything else comes from the public index, so the example needs a network
# connection. The runner is given a folder that holds the wheel:
#   uv build --package lakana --wheel --out-dir DIR && export LAKANA_TEST_WHEELHOUSE=DIR
: "${LAKANA_TEST_WHEELHOUSE:?set LAKANA_TEST_WHEELHOUSE to a folder that holds the lakana wheel (uv build --package lakana --wheel --out-dir DIR)}"
cd "$WORK"
export COLUMNS=120

git config --global user.name "Your Name"
git config --global user.email "you@example.com"

lakana init shop --no-sample >/dev/null
cd shop
cp -R "$EXAMPLE_DIR/project/." .

# The project's pyproject.toml takes lakana at the version of the wheel, from the wheel's folder.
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
git commit -q -m "A churn model's training set"

# docs:start deploy
lakana repo create shop --kind local --url "$PWD"
lakana deploy --env dev
# docs:end deploy

# docs:start run
lakana run --env dev
# docs:end run
out=$(lakana --output json runs list --env dev --limit 1)
python3 -c '
import json, sys
(run,) = json.loads(sys.argv[1])["items"]
assert run["status"] == "succeeded", run
' "$out"

# The frame: every spine row, its label, and the revenue known at its time. A day's revenue is
# known at the midnight after it. C-1's revenue of 01-09, known at 01-10 00:00, is seen at 01-10
# (a value known at exactly the spine's time is seen) and still at 02-10; the revenue of 02-10,
# known at 02-11 00:00, is not seen at 02-10. C-2 has no revenue and keeps its row.
# docs:start query
lakana sql "SELECT * FROM gold.churn_training_frame ORDER BY ALL" --env dev
# docs:end query
out=$(lakana --output json sql "SELECT customer_id, CAST(as_of AS VARCHAR) AS as_of, churned, revenue FROM gold.churn_training_frame ORDER BY ALL" --env dev)
python3 -c '
import json, sys
rows = [(r["customer_id"], r["as_of"], r["churned"], r["revenue"]) for r in json.loads(sys.argv[1])]
assert rows == [
    ("C-1", "2026-01-10", False, 20.0),
    ("C-1", "2026-02-10", False, 20.0),
    ("C-2", "2026-01-10", True, None),
], rows
' "$out"

# Lineage names the spine and the feature table as the frame's sources.
out=$(lakana --output json table lineage gold.churn_training_frame --env dev)
python3 -c '
import json, sys
d = json.loads(sys.argv[1])
names = {n["id"]: n["name"] for n in d["nodes"]}
sources = {names[e["source_id"]] for e in d["edges"] if e["target_id"] == d["root_id"]}
assert sources == {"gold.churn_spine", "gold.customer_revenue"}, sources
' "$out"

# A training set may not read the asset's own table: the deploy refuses it in words.
sed -i 's/features=\["gold.customer_revenue"\]/features=["gold.customer_revenue", "gold.churn_training_frame"]/' \
  assets/gold/churn_training_frame.py
grep -Fq '"gold.churn_training_frame"]' assets/gold/churn_training_frame.py
git commit -q -am "The frame as its own feature"
# The refused dry run exits with a status other than zero; it is recorded, not left to `set -e`.
status=0
out=$(lakana deploy --env dev --dry-run 2>&1) || status=$?
echo "the refused dry run exited with status $status"
test "$status" -ne 0
# The terminal wraps the message; join its lines before looking for it.
tr -s '\n ' ' ' <<<"$out" | grep -Fq 'Training set `train` reads `gold.churn_training_frame`, the table this asset writes; an asset'"'"'s own output can be neither its spine nor its feature: remove `gold.churn_training_frame` from the training set.'
