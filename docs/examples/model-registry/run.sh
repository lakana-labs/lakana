#!/usr/bin/env bash
set -euo pipefail
# The how-to "Train a model and score with its features": a churn model trained on a training set
# and stored as a model version in each safe format (skops for a scikit-learn pipeline with a
# transformer of the project's own, LightGBM's text, XGBoost's JSON), each scored once by an asset
# that names the model as an input and reads lakana.scoring_set. The page shows the files and the
# regions; the lines between regions are the checks. Run by scripts/run_docs_examples.sh, which
# starts the local instance and sets EXAMPLE_DIR and WORK.
#
# As in "Build a training set", the project gets the checkout's lakana wheel from a folder
# `wheelhouse`; scikit-learn, skops, LightGBM and XGBoost come from the public index, so the
# example needs a network connection:
#   uv build --package lakana --wheel --out-dir DIR && export LAKANA_TEST_WHEELHOUSE=DIR
: "${LAKANA_TEST_WHEELHOUSE:?set LAKANA_TEST_WHEELHOUSE to a folder that holds the lakana wheel (uv build --package lakana --wheel --out-dir DIR)}"
cd "$WORK"
export COLUMNS=120

git config --global user.name "Your Name"
git config --global user.email "you@example.com"

lakana init churn --no-sample >/dev/null
cd churn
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
git init -q
git add -A
git commit -qm "A churn model in three formats, and its scores"

# A captured region's output goes to a file, is printed again, and is checked.
captured=""
capturing=""
capture_start() {
  rm -f "$captured"
  captured=$(mktemp)
  capturing=yes
  exec 3>&1 4>&2 >"$captured" 2>&1
}
capture_end() {
  exec >&3 2>&4 3>&- 4>&-
  capturing=""
  cat "$captured"
}
trap '[ -z "$capturing" ] || { exec >&3 2>&4; cat "$captured"; }; rm -f "$captured"' EXIT

lakana repo add churn --kind local --url "$PWD" >/dev/null
lakana deploy --env dev >/dev/null

# Without models.skops_trusted the pipeline's own transformer is refused when the version would be
# stored: nothing of it is kept. The page quotes the message from the reference.
status=0
lakana run --env dev --select gold.churn_model --upstream > ~/untrusted.txt 2>&1 || status=$?
test "$status" -eq 1
run_id=$(grep -Eo 'Run [0-9a-f-]{36}' ~/untrusted.txt | head -1 | cut -d' ' -f2)
lakana --output json runs show "$run_id" --env dev | grep -Fq "the model holds types that skops loads only when trusted: churn.clip.Clip."
test "$(lakana --output json model list --env dev | python3 -c 'import json,sys; print(len(json.load(sys.stdin)["items"]))')" = 0

# docs:start trust
cat >> lakana.yaml <<'EOF'
models:
  skops_trusted: [churn.clip.Clip]
EOF
git commit -qam "Trust the churn pipeline's own transformer"
lakana deploy --env dev
# docs:end trust

capture_start
# docs:start run
lakana run --env dev
# docs:end run
capture_end
grep -Eq '^Run [0-9a-f-]{36} succeeded$' "$captured"
for asset in churn_model churn_scores churn_model_gbm churn_scores_gbm churn_model_xgb churn_scores_xgb; do
  grep -Eq "^│ gold\\.$asset +│ succeeded +│" "$captured"
done

capture_start
# docs:start scores
lakana sql "SELECT model_version, count(*) AS customers, round(avg(churn_score), 2) AS average FROM gold.churn_scores GROUP BY model_version"
# docs:end scores
capture_end
out=$(lakana --output json sql "SELECT model_version, count(*) AS customers FROM gold.churn_scores GROUP BY model_version")
python3 -c 'import json,sys; rows=json.loads(sys.argv[1]); assert rows == [{"model_version": 1, "customers": 2000}], rows' "$out"
for table in churn_scores_gbm churn_scores_xgb; do
  out=$(lakana --output json sql "SELECT count(*) AS n, min(churn_score) AS low, max(churn_score) AS high FROM gold.$table")
  python3 -c 'import json,sys; (r,)=json.loads(sys.argv[1]); assert r["n"] == 2000 and 0 <= r["low"] <= r["high"] <= 1, r' "$out"
done

capture_start
# docs:start list
lakana model list --env dev
# docs:end list
capture_end
out=$(lakana --output json model list --env dev)
python3 -c '
import json, sys
page = json.loads(sys.argv[1])
assert page["next_cursor"] is None, page
models = {m["name"]: m for m in page["items"]}
assert {name: m["latest_format"] for name, m in models.items()} == {
    "churn_model": "skops",
    "churn_model_gbm": "lightgbm",
    "churn_model_xgb": "xgboost",
}, models
assert all(m["runs_code_versions"] == 0 and m["current_version"] == 1 for m in models.values())
' "$out"

capture_start
# docs:start version
lakana model version show gold.churn_model --env dev
# docs:end version
capture_end
out=$(lakana --output json model version show gold.churn_model --env dev)
python3 -c '
import json, sys
v = json.loads(sys.argv[1])
assert [f["name"] for f in v["features"]] == ["tenure_days", "orders_90d", "plan_price"], v
assert (v["format"], v["runs_code"], v["library"]) == ("skops", False, "scikit-learn"), v
assert v["params"] == {"C": 1.0, "clip": 500.0}, v
assert 0.5 < v["metrics"]["train_accuracy"] <= 1.0, v
(train,) = v["training_sets"]
assert (train["spine"], [t["table"] for t in train["tables"]]) == ("gold.churn_spine", ["gold.customer_features"]), v
' "$out"

# The second run stores version 2 of each model and scores with it: a scoring asset loads the
# version its own run stored.
lakana run --env dev >/dev/null
out=$(lakana --output json sql "SELECT DISTINCT model_version FROM gold.churn_scores")
python3 -c 'import json,sys; assert json.loads(sys.argv[1]) == [{"model_version": 2}]' "$out"

# The XGBoost scorer loaded its own class (predict_proba works); the LightGBM scorer a Booster.
out=$(lakana --output json model version show gold.churn_model_xgb --env dev)
python3 -c 'import json,sys; v=json.loads(sys.argv[1]); assert v["model_class"] == "xgboost.XGBClassifier", v' "$out"
out=$(lakana --output json model version show gold.churn_model_gbm --env dev)
python3 -c 'import json,sys; v=json.loads(sys.argv[1]); assert v["model_class"] == "lightgbm.Booster", v' "$out"
