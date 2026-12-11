#!/usr/bin/env bash
set -euo pipefail
# The how-to "Train a model and score with its features": a churn model trained on a training set
# and stored as a model version in each safe format (skops for a scikit-learn pipeline with a
# transformer of the project's own, LightGBM's text, XGBoost's JSON), each scored once by an asset
# that names the model as an input and reads lakana.scoring_set. Then a challenger: a version
# trained on its own, pointers in lakana.yaml, a shadow-scoring asset over a labelled holdout, a
# comparison table from lakana.compare checked against scikit-learn, and a promotion by deploy.
# Last, drift: a shift injected into a feature raises an alert against the version's training
# data. The page shows the files and the regions; the lines between regions are the checks. Run by scripts/run_docs_examples.sh, which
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
assert sorted(v["metrics"]) == sorted(
    ["auc", "log_loss", "brier", "accuracy", "precision", "recall", "f1", "positive_rate"]
), v
assert 0.5 < v["metrics"]["auc"] <= 1.0 and 0.5 < v["metrics"]["accuracy"] <= 1.0, v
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

# A challenger: the same asset with stronger regularisation, trained on its own, never in the run
# that scores, so a scoring run always reads a pointer.
sed -i 's/^C = 1.0$/C = 0.1/' assets/gold/churn_model.py
grep -qx 'C = 0.1' assets/gold/churn_model.py
capture_start
# docs:start challenger
git commit -qam "Train a challenger with stronger regularisation"
lakana deploy --env dev
lakana run --env dev --select gold.churn_model
# docs:end challenger
capture_end
grep -Eq '^Run [0-9a-f-]{36} succeeded$' "$captured"
out=$(lakana --output json model version show gold.churn_model --env dev)
python3 -c 'import json,sys; v=json.loads(sys.argv[1]); assert (v["artifact"]["version"], v["params"]["C"]) == (3, 0.1), v' "$out"

capture_start
# docs:start metrics
lakana sql "SELECT name, round(max(value) FILTER (WHERE version = 2), 3) AS version_2, round(max(value) FILTER (WHERE version = 3), 3) AS version_3 FROM gold.churn_model__metrics GROUP BY name ORDER BY name"
# docs:end metrics
capture_end
out=$(lakana --output json sql "SELECT version, count(*) AS n FROM gold.churn_model__metrics GROUP BY version ORDER BY version")
python3 -c 'import json,sys; assert json.loads(sys.argv[1]) == [{"version": v, "n": 8} for v in (1, 2, 3)], sys.argv[1]' "$out"

# The pointers go under the environment in lakana.yaml; the page shows the whole section.
python3 - "$EXAMPLE_DIR/challenger/pointers.yaml" <<'PY'
import sys
text = open("lakana.yaml").read()
old = "environments:\n  prod:\n    secrets_scan: block\n"
assert text.count(old) == 1, text
open("lakana.yaml", "w").write(text.replace(old, open(sys.argv[1]).read()))
PY
cp "$EXAMPLE_DIR"/challenger/assets/gold/*.* assets/gold/
# The plain scoring asset now scores with the champion, in the same commit.
sed -i 's/"model": "gold.churn_model",/"model": "gold.churn_model@champion",/' assets/gold/churn_scores.py
grep -Fq '"model": "gold.churn_model@champion",' assets/gold/churn_scores.py
capture_start
# docs:start pointers
git add -A
git commit -qm "Score the challenger in shadow and compare it with the champion"
lakana deploy --env dev
# docs:end pointers
capture_end
grep -Fq "gold.churn_model champion: set to 2" "$captured"
grep -Fq "gold.churn_model challenger: set to 3" "$captured"
if grep -Fq "warning:" "$captured"; then echo "the pointers deploy warned" >&2; exit 1; fi

capture_start
# docs:start compare
lakana run --env dev --select 'gold.churn_holdout*' --select gold.churn_comparison
# docs:end compare
capture_end
grep -Eq '^Run [0-9a-f-]{36} succeeded$' "$captured"

capture_start
# docs:start shadow-rows
lakana sql "SELECT model_version, model_pointer, act, count(*) AS customers FROM gold.churn_holdout_scores GROUP BY ALL ORDER BY model_version"
# docs:end shadow-rows
capture_end
out=$(lakana --output json sql "SELECT model_version, model_pointer, act, count(*) AS n FROM gold.churn_holdout_scores GROUP BY ALL ORDER BY model_version")
python3 -c '
import json, sys
assert json.loads(sys.argv[1]) == [
    {"model_version": 2, "model_pointer": "champion", "act": True, "n": 200},
    {"model_version": 3, "model_pointer": "challenger", "act": False, "n": 200},
], sys.argv[1]
' "$out"

# gold.churn_scores reads the champion, version 2.
lakana run --env dev --select gold.churn_scores >/dev/null
out=$(lakana --output json sql "SELECT DISTINCT model_version FROM gold.churn_scores")
python3 -c 'import json,sys; assert json.loads(sys.argv[1]) == [{"model_version": 2}], sys.argv[1]' "$out"

capture_start
# docs:start comparison
lakana sql "SELECT metric, round(max(value) FILTER (WHERE model_pointer = 'champion'), 3) AS champion, round(max(value) FILTER (WHERE model_pointer = 'challenger'), 3) AS challenger FROM gold.churn_comparison GROUP BY metric ORDER BY metric"
# docs:end comparison
capture_end

# Every metric of the comparison table equals scikit-learn's on the same rows, within 1e-9.
lakana --output json sql "SELECT model_version, churned, churn_score FROM gold.churn_holdout_scores" > ~/holdout_scores.json
lakana --output json sql "SELECT * FROM gold.churn_comparison" > ~/comparison.json
uv run --no-project --with 'scikit-learn>=1.5,<2' python - ~/holdout_scores.json ~/comparison.json <<'PY'
import json
import sys

from sklearn import metrics

scores, comparison = (json.load(open(path)) for path in sys.argv[1:])
assert len(comparison) == 16, comparison
for version in (2, 3):
    rows = [r for r in scores if r["model_version"] == version]
    y = [int(r["churned"]) for r in rows]
    p = [r["churn_score"] for r in rows]
    called = [int(s >= 0.5) for s in p]
    expected = {
        "auc": metrics.roc_auc_score(y, p),
        "log_loss": metrics.log_loss(y, p),
        "brier": metrics.brier_score_loss(y, p),
        "accuracy": metrics.accuracy_score(y, called),
        "precision": metrics.precision_score(y, called),
        "recall": metrics.recall_score(y, called),
        "f1": metrics.f1_score(y, called),
        "positive_rate": sum(called) / len(called),
    }
    got = {r["metric"]: r for r in comparison if r["model_version"] == version}
    assert sorted(got) == sorted(expected), got
    for name, value in expected.items():
        assert abs(got[name]["value"] - value) <= 1e-9, (version, name, got[name], value)
        assert got[name]["rows"] == 200 and got[name]["prediction"] == "churn_score", got[name]
PY

# The promotion: champion moves to 3, and challenger is no longer set.
sed -i 's/gold.churn_model: {champion: 2, challenger: 3}/gold.churn_model: {champion: 3}/' lakana.yaml
grep -Fqx '        gold.churn_model: {champion: 3}' lakana.yaml
capture_start
# docs:start promote
git commit -qam "Promote version 3 of the churn model to champion"
lakana deploy --env dev
# docs:end promote
capture_end
grep -Fq "gold.churn_model champion: 2 → 3" "$captured"
test "$(grep -c "warning:" "$captured")" -eq 1
promoted=$(git rev-parse HEAD)

capture_start
# docs:start history
lakana model pointer history gold.churn_model champion --env dev
# docs:end history
capture_end
out=$(lakana --output json model pointer history gold.churn_model champion --env dev)
python3 -c '
import json, sys
page = json.loads(sys.argv[1])
moves = [(m["change"], m["from"], m["to"], m["commit_sha"]) for m in page["items"]]
assert moves[0] == ("moved", 2, 3, sys.argv[2]) and moves[1][:3] == ("set", None, 2), moves
' "$out" "$promoted"

# The next run acts on version 3; the unset challenger is left out.
lakana run --env dev --select gold.churn_holdout_scores --select gold.churn_scores >/dev/null
out=$(lakana --output json sql "SELECT DISTINCT model_version FROM gold.churn_scores")
python3 -c 'import json,sys; assert json.loads(sys.argv[1]) == [{"model_version": 3}], sys.argv[1]' "$out"
capture_start
# docs:start acted-rows
lakana sql "SELECT model_version, model_pointer, act, count(*) AS customers FROM gold.churn_holdout_scores GROUP BY ALL ORDER BY model_version"
# docs:end acted-rows
capture_end
out=$(lakana --output json sql "SELECT model_version, model_pointer, act, count(*) AS n FROM gold.churn_holdout_scores GROUP BY ALL")
python3 -c '
import json, sys
assert json.loads(sys.argv[1]) == [{"model_version": 3, "model_pointer": "champion", "act": True, "n": 200}], sys.argv[1]
' "$out"

# Drift. The first runs of the holdout scores judged every feature against the training data of
# the version that scored, and kept each version's first predictions as their usual values.
out=$(lakana --output json model drift list gold.churn_model --env dev --version 3)
python3 -c '
import json, sys
page = json.loads(sys.argv[1])
assert page["items"], page
assert {r["state"] for r in page["items"] if r["kind"] == "feature"} == {"ok"}, page
assert {(r["kind"], r["column"]) for r in page["items"]} >= {
    ("feature", "tenure_days"), ("feature", "orders_90d"), ("feature", "plan_price"),
    ("prediction", "churn_score"),
}, page
' "$out"

capture_start
# docs:start profile
lakana model profile show gold.churn_model --env dev
# docs:end profile
capture_end
grep -Eq "^Version 3, profiled " "$captured"
grep -Fq "Training set train: " "$captured"
out=$(lakana --output json model profile show gold.churn_model --env dev)
python3 -c '
import json, sys
profile = json.loads(sys.argv[1])
assert (profile["version"], profile["state"]) == (3, "ready"), profile
(train,) = profile["training_sets"]
assert [c["name"] for c in train["columns"]] == ["tenure_days", "orders_90d", "plan_price"], train
assert all(len(c["quantiles"]) == 101 and not c["counts_only"] for c in train["columns"]), train
' "$out"

# The shift: the source starts sending tenure in tenths of a day, ten times the values the model
# was trained on.
sed -i 's/CAST(n \* 37 % 700 AS DOUBLE) AS tenure_days/CAST(n * 37 % 700 * 10 AS DOUBLE) AS tenure_days/' assets/gold/customer_features.sql
grep -Fq 'CAST(n * 37 % 700 * 10 AS DOUBLE) AS tenure_days' assets/gold/customer_features.sql
capture_start
# docs:start shift
git commit -qam "Tenure in tenths of a day"
lakana deploy --env dev
lakana run --env dev --select gold.customer_features --select gold.churn_holdout_scores
# docs:end shift
capture_end
grep -Eq '^Run [0-9a-f-]{36} succeeded$' "$captured"
shifted=$(grep -Eo '^Run [0-9a-f-]{36} succeeded$' "$captured" | cut -d' ' -f2)

# `lakana run` returned only once the worker had judged the drift the scoring task queued (the
# run itself can end first, #1069), so the default period lists the result at once, without a wait.
# At 136 columns the run id and the time ("11 Dec 09:55 UTC") of the alert each stay on one
# line, where the page's check can mask them.
export COLUMNS=136
capture_start
# docs:start drift
lakana model drift list gold.churn_model --env dev --state fired --kind feature
# docs:end drift
capture_end
export COLUMNS=120
out=$(lakana --output json model drift list gold.churn_model --env dev --state fired --run "$shifted")
python3 -c '
import json, sys
page = json.loads(sys.argv[1])
features = {r["column"]: r for r in page["items"] if r["kind"] == "feature"}
tenure = features["tenure_days"]
assert (tenure["version"], tenure["pointer"], tenure["measure"]) == (3, "champion", "psi"), tenure
assert tenure["alert"].startswith(
    "gold.churn_model version 3 (champion): feature tenure_days drifted from its training data: "
), tenure
assert tenure["run_id"] == sys.argv[2] and tenure["observed"]["psi"] >= 0.2, tenure
assert tenure["snapshots"]["gold.customer_features"], tenure
assert "orders_90d" not in features and "plan_price" not in features, features
predictions = [r for r in page["items"] if r["kind"] == "prediction"]
assert [(r["column"], r["version"], r["measure"]) for r in predictions] == [
    ("churn_score", 3, "psi")
], predictions
assert predictions[0]["alert"].startswith(
    "gold.churn_model version 3 (champion): predictions in churn_score drifted from its first run: "
), predictions
' "$out" "$shifted"
out=$(lakana --output json model version show gold.churn_model --env dev)
python3 -c '
import json, sys
drift = json.loads(sys.argv[1])["drift"]
assert (drift["state"], drift["run_id"]) == ("fired", sys.argv[2]) and drift["fired"] >= 1, drift
' "$out" "$shifted"
