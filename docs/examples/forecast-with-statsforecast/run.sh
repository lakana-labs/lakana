#!/usr/bin/env bash
set -euo pipefail
# The how-to "Forecast with statsforecast": the monthly sales of 20 shops, a statsforecast model
# trained on them and stored without pickle, and a table with the next six months of every shop; then
# an sktime model of all shops together, stored and loaded the same way.
# The page shows the files and the regions; the lines between regions are the checks. Run by
# scripts/run_docs_examples.sh, which starts the local instance and sets EXAMPLE_DIR and WORK.
#
# As in "Score a large table in batches", the project gets the checkout's lakana wheel from a
# folder `wheelhouse`; everything else comes from the public index, so the example needs a network
# connection:
#   uv build --package lakana --wheel --out-dir DIR && export LAKANA_TEST_WHEELHOUSE=DIR
: "${LAKANA_TEST_WHEELHOUSE:?set LAKANA_TEST_WHEELHOUSE to a folder that holds the lakana wheel (uv build --package lakana --wheel --out-dir DIR)}"
cd "$WORK"
export COLUMNS=120

git config --global user.name "Your Name"
git config --global user.email "you@example.com"

lakana init sales --no-sample >/dev/null
cd sales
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

# docs:start trust
cat >> lakana.yaml <<'YAML'
models:
  skops_trusted: [statsforecast.models.AutoETS]
YAML
# docs:end trust

git init -q
# docs:start deploy
uv lock
git add -A
git commit -qm "Forecast each shop's sales"
lakana repo create sales --kind local --url "$PWD"
lakana deploy --env dev
# docs:end deploy

# docs:start run
lakana run --env dev
# docs:end run

# docs:start forecast
lakana sql "SELECT * FROM gold.sales_forecast WHERE shop_id = 'S-01' ORDER BY month LIMIT 3" --env dev
# docs:end forecast
# Six months for each of the 20 shops, from the month after the last one the model learned from.
out=$(lakana --output json sql "SELECT count(*) AS n, count(DISTINCT shop_id) AS shops, CAST(min(month) AS VARCHAR) AS first, CAST(max(month) AS VARCHAR) AS last, bool_and(low < sales AND sales < high) AS inside FROM gold.sales_forecast" --env dev)
python3 -c '
import json, sys
(row,) = json.loads(sys.argv[1])
assert row == {"n": 120, "shops": 20, "first": "2026-04-01", "last": "2026-09-01", "inside": True}, row
' "$out"

# docs:start version
lakana model version show gold.sales_forecaster --env dev
# docs:end version
out=$(lakana --output json model version show gold.sales_forecaster --env dev)
python3 -c '
import json, sys
v = json.loads(sys.argv[1])
assert (v["format"], v["runs_code"], v["library"]) == ("skops-arrow", False, "statsforecast"), v
' "$out"

# The second library: one more package, the types of its model, and two assets.
# docs:start sktime-add
uv add --no-sync "sktime>=1.3,<1.4"
# docs:end sktime-add
python3 - "$EXAMPLE_DIR/sktime/models.yaml" <<'PY'
import sys
text = open("lakana.yaml").read()
old = "models:\n  skops_trusted: [statsforecast.models.AutoETS]\n"
assert old in text
open("lakana.yaml", "w").write(text.replace(old, open(sys.argv[1]).read()))
PY
cp -R "$EXAMPLE_DIR/sktime/assets/." assets/

# docs:start sktime-run
git add -A
git commit -qm "Forecast all shops together"
lakana deploy --env dev
lakana run --env dev --select gold.total_forecast --upstream
# docs:end sktime-run
# docs:start sktime-forecast
lakana sql "SELECT * FROM gold.total_forecast ORDER BY month LIMIT 3" --env dev
# docs:end sktime-forecast
# The model repeats the last year it learned from: April to September.
out=$(lakana --output json sql "SELECT count(*) AS n, bool_and(f.sales = s.sales) AS same FROM gold.total_forecast AS f JOIN (SELECT month, sum(sales) AS sales FROM silver.monthly_sales GROUP BY month) AS s ON f.month = s.month + INTERVAL 1 YEAR" --env dev)
python3 -c '
import json, sys
(row,) = json.loads(sys.argv[1])
assert row == {"n": 6, "same": True}, row
' "$out"
out=$(lakana --output json model version show gold.total_forecaster --env dev)
python3 -c '
import json, sys
v = json.loads(sys.argv[1])
assert (v["format"], v["runs_code"], v["library"]) == ("skops-arrow", False, "sktime"), v
' "$out"
