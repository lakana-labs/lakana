#!/usr/bin/env bash
set -euo pipefail
# The how-to "Train a model and score with its features": a churn model trained on a training set
# and stored as a model version in each safe format (skops for a scikit-learn pipeline with a
# transformer of the project's own, LightGBM's text, XGBoost's JSON), each scored once by an asset
# that names the model as an input and reads lakana.scoring_set. Then a challenger: a version
# trained on its own, pointers in lakana.yaml, a shadow-scoring asset over a labelled holdout, a
# comparison table from lakana.compare checked against scikit-learn, and a promotion by deploy.
# Then drift: a shift injected into a feature raises an alert against the version's training
# data. Last, an A/B test of a new challenger on 10 % of the customers, started and ended by a
# deploy, with seeded outcomes joined by lakana.outcome_set and compared by lakana.compare_groups.
# The page shows the files and the regions; the lines between regions are the checks. Run by scripts/run_docs_examples.sh, which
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

lakana repo create churn --kind local --url "$PWD" >/dev/null
lakana deploy --env dev >/dev/null

# Without models.skops_trusted the pipeline's own transformer is refused when the version would be
# stored: nothing of it is kept. The page quotes the message from the reference.
status=0
lakana run --env dev --select gold.churn_model --upstream > ~/untrusted.txt 2>&1 || status=$?
test "$status" -eq 13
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

# The two versions side by side, and the comparison table found downstream of the model.
capture_start
# docs:start model-compare
lakana model compare gold.churn_model --env dev
# docs:end model-compare
capture_end
grep -Fq "version 2 (champion)" "$captured"
grep -Fq "version 3 (challenger)" "$captured"
grep -Fqx "  gold.churn_comparison  metrics by model_version, model_pointer" "$captured"
grep -Fqx "    lakana table preview gold.churn_comparison --env dev" "$captured"
# Its JSON holds each version as model version show prints it.
lakana --output json model compare gold.churn_model --env dev > ~/compare.json
lakana --output json model version show gold.churn_model 2 --env dev > ~/version_2.json
lakana --output json model version show gold.churn_model 3 --env dev > ~/version_3.json
python3 - ~/compare.json ~/version_2.json ~/version_3.json <<'PY'
import json
import sys

compared, *shown = (json.load(open(path)) for path in sys.argv[1:])
assert [v["artifact"]["version"] for v in compared["versions"]] == [2, 3], compared
assert [v["metrics"] for v in compared["versions"]] == [v["metrics"] for v in shown], compared
tables = [(c["table"], c["kind"]) for c in compared["comparisons"]]
assert tables == [("gold.churn_comparison", "metrics")], tables
assert compared["comparisons_truncated"] is False, compared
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
grep -Fxq 'warning: gold.churn_holdout_scores: input `model` shadows pointer `challenger` of `gold.churn_model`, which dev does not set; its runs score without it until it is set.' "$captured"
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

# An A/B test. A new challenger, version 4, trained on its own as before.
sed -i 's/^C = 0.1$/C = 0.3/' assets/gold/churn_model.py
grep -qx 'C = 0.3' assets/gold/churn_model.py
git commit -qam "Train a new challenger"
lakana deploy --env dev >/dev/null
lakana run --env dev --select gold.churn_model >/dev/null
out=$(lakana --output json model version show gold.churn_model --env dev)
python3 -c 'import json,sys; v=json.loads(sys.argv[1]); assert (v["artifact"]["version"], v["params"]["C"]) == (4, 0.3), v' "$out"

# The test goes beside the pointers; the page shows the environment's models section. The
# outcomes arrive through bronze and silver, and the offer's scores and the result are new assets.
python3 - "$EXAMPLE_DIR/ab/models.yaml" <<'PY'
import sys
text = open("lakana.yaml").read()
old = "    models:\n      pointers:\n        gold.churn_model: {champion: 3}\n"
assert text.count(old) == 1, text
open("lakana.yaml", "w").write(text.replace(old, open(sys.argv[1]).read()))
PY
cp -R "$EXAMPLE_DIR/ab/assets/." assets/
capture_start
# docs:start ab-start
git add -A
git commit -qm "Start A/B test retention_jan: the challenger acts for 10% of customers"
lakana deploy --env dev
# docs:end ab-start
capture_end
grep -Fq "gold.churn_model challenger: set to 4" "$captured"
grep -Fxq '  A/B test `retention_jan` of `gold.churn_model` starts: challenger 10%; about 10% of entities move from the act pointer to challenger.' "$captured"
# gold.churn_scores and gold.churn_holdout_scores act on the champion without split=: they score
# as before, and the deploy says so, once for each.
test "$(grep -c "warning:" "$captured")" -eq 2
for asset in gold.churn_holdout_scores gold.churn_scores; do
  grep -Fxq "warning: $asset: input \`model\` acts on \`champion\` of \`gold.churn_model\`, where dev runs A/B test \`retention_jan\`; add split=[<key columns>] to take part." "$captured"
done

capture_start
# docs:start ab-run
lakana run --env dev --select gold.offer_customers --select gold.churn_offer_scores --select '*subscription_events' --select gold.fact_churn_outcome --select gold.churn_ab_result
# docs:end ab-run
capture_end
grep -Eq '^Run [0-9a-f-]{36} succeeded$' "$captured"

capture_start
# docs:start ab-rows
lakana sql "SELECT ab_group, model_pointer, act, count(*) AS customers FROM gold.churn_offer_scores GROUP BY ALL ORDER BY ALL"
# docs:end ab-rows
capture_end
out=$(lakana --output json sql "SELECT ab_test, ab_group, model_pointer, model_version, act, count(*) AS n FROM gold.churn_offer_scores GROUP BY ALL ORDER BY ALL")
python3 -c '
import json, sys
rows = json.loads(sys.argv[1])
assert {r["ab_test"] for r in rows} == {"retention_jan"}, rows
versions = {r["model_pointer"]: r["model_version"] for r in rows}
assert versions == {"champion": 3, "challenger": 4}, rows
acted = {r["ab_group"]: r["n"] for r in rows if r["act"]}
assert sum(acted.values()) == 2000, rows
assert 140 <= acted["challenger"] <= 260, acted
for r in rows:
    assert r["act"] == (r["ab_group"] == r["model_pointer"]), r
' "$out"

capture_start
# docs:start ab-show
lakana model ab-test show gold.churn_model retention_jan --env dev
# docs:end ab-show
capture_end
out=$(lakana --output json model ab-test show gold.churn_model retention_jan --env dev)
python3 -c '
import json, sys
test = json.loads(sys.argv[1])
assert (test["name"], test["status"], test["arms"]) == ("retention_jan", "running", {"challenger": 1000}), test
sizes = {a["arm"]: a for a in test["sizes"]["arms"]}
assert sorted(sizes) == ["challenger", "champion"], test
assert {a["table"] for a in sizes.values()} == {"gold.churn_offer_scores"}, test
assert sizes["challenger"]["entities"] + sizes["champion"]["entities"] == 2000, test
assert 140 <= sizes["challenger"]["entities"] <= 260, test
' "$out"

capture_start
# docs:start ab-result
lakana sql "SELECT ab_group, rows, open, round(value, 3) AS churn_rate, round(difference, 3) AS difference, round(lower, 3) AS lower, round(upper, 3) AS upper, state FROM gold.churn_ab_result"
# docs:end ab-result
capture_end
# The outcome table records only cancellations (455) and pauses (137): the other 1,408 customers
# have no row, and count as "did not churn" in the result below, not as missing.
out=$(lakana --output json sql "SELECT churned, count(*) AS n FROM gold.fact_churn_outcome GROUP BY ALL ORDER BY ALL")
python3 -c 'import json,sys; assert json.loads(sys.argv[1]) == [{"churned": False, "n": 137}, {"churned": True, "n": 455}], sys.argv[1]' "$out"
out=$(lakana --output json sql "SELECT * FROM gold.churn_ab_result")
python3 -c '
import json, sys
rows = json.loads(sys.argv[1])
assert [r["ab_group"] for r in rows] == ["champion", "challenger"], rows
assert [r["state"] for r in rows] == ["ok", "ok"], rows
assert sum(r["rows"] for r in rows) == 2000 and all(r["open"] == 0 and r["missing"] == 0 for r in rows), rows
champion, challenger = rows
assert champion["difference"] is None and challenger["difference"] is not None, rows
assert challenger["lower"] < challenger["difference"] < challenger["upper"], rows
# The page says the interval holds zero: the seeded outcomes do not depend on the group.
assert challenger["lower"] < 0 < challenger["upper"], rows
assert abs(challenger["difference"] - (challenger["value"] - champion["value"])) < 1e-12, rows
' "$out"

# The documented DuckDB expression gives every customer the group the run gave it.
capture_start
# docs:start ab-sql
lakana sql "SELECT customer_id, ab_group, ('0x' || substr(sha256('lakana-ab-1' || chr(31) || 'gold.churn_model' || chr(31) || 'retention_jan' || chr(31) || CAST(customer_id AS VARCHAR)), 1, 16))::UBIGINT % 10000 AS bucket FROM gold.churn_offer_scores WHERE act ORDER BY customer_id LIMIT 5"
# docs:end ab-sql
capture_end
out=$(lakana --output json sql "SELECT count(*) AS n, count(*) FILTER (WHERE (('0x' || substr(sha256('lakana-ab-1' || chr(31) || 'gold.churn_model' || chr(31) || 'retention_jan' || chr(31) || CAST(customer_id AS VARCHAR)), 1, 16))::UBIGINT % 10000 < 1000) = (ab_group = 'challenger')) AS agree FROM gold.churn_offer_scores WHERE act")
python3 -c 'import json,sys; assert json.loads(sys.argv[1]) == [{"n": 2000, "agree": 2000}], sys.argv[1]' "$out"

# Ending the test: remove it from lakana.yaml and deploy. The rows stay; the next run has no group.
python3 - <<'PY'
text = open("lakana.yaml").read()
old = "      ab_tests:\n        gold.churn_model: {name: retention_jan, split: {challenger: 10%}}\n"
assert text.count(old) == 1, text
open("lakana.yaml", "w").write(text.replace(old, ""))
PY
capture_start
# docs:start ab-end
git commit -qam "End A/B test retention_jan"
lakana deploy --env dev
lakana model ab-test list gold.churn_model --env dev --status ended
# docs:end ab-end
capture_end
grep -Fxq '  A/B test `retention_jan` of `gold.churn_model` ends: challenger 10%; about 10% of entities move from challenger back to the act pointer.' "$captured"
out=$(lakana --output json model ab-test list gold.churn_model --env dev --status ended)
python3 -c '
import json, sys
page = json.loads(sys.argv[1])
assert [(t["name"], t["status"]) for t in page["items"]] == [("retention_jan", "ended")], page
' "$out"
lakana run --env dev --select gold.churn_offer_scores >/dev/null
out=$(lakana --output json sql "SELECT ab_test, ab_group, act, count(*) AS n FROM gold.churn_offer_scores GROUP BY ALL ORDER BY ALL")
python3 -c '
import json, sys
rows = json.loads(sys.argv[1])
ended = [r for r in rows if r["ab_test"] is None]
assert [(r["ab_group"], r["act"], r["n"]) for r in ended] == [(None, False, 2000), (None, True, 2000)], rows
kept = [r for r in rows if r["ab_test"] == "retention_jan"]
assert sum(r["n"] for r in kept) == 4000 and sum(r["n"] for r in kept if r["act"]) == 2000, rows
' "$out"
