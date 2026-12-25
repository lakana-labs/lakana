#!/usr/bin/env bash
set -euo pipefail
# The commands of the ML tutorial, in order. Part 1, "Train a model and score with it": feature
# tables built from a fact and a history dimension in gold, a training set, a model trained by
# hand and stored in a safe format, a champion pointer, a job that scores every customer into gold
# on a schedule, an analyst who reads the scores and not the model, and the lineage from the
# scores back to the training data. Part 2, "Compare, test and watch a model", from the paused job
# on: a challenger scored in shadow, compared and promoted; a shift injected into the orders that
# raises a drift alert; an A/B test whose outcomes arrive through bronze and silver; and the
# answers the Models area reads. The page shows the files and the regions; the lines between
# regions are the checks. Each check that proves one of the machine-learning exit criteria says so in a comment
# `# exit criterion N: ...` (scripts/tests/test_docs_examples.py reads them). Run by
# scripts/run_docs_examples.sh, which starts the local instance and sets EXAMPLE_DIR and WORK.
#
# As in the example train-and-predict, the project gets the checkout's lakana wheel from a folder
# `wheelhouse`; scikit-learn and skops come from the public index, so the example needs a network
# connection:
#   uv build --package lakana --wheel --out-dir DIR && export LAKANA_TEST_WHEELHOUSE=DIR
: "${LAKANA_TEST_WHEELHOUSE:?set LAKANA_TEST_WHEELHOUSE to a folder that holds the lakana wheel (uv build --package lakana --wheel --out-dir DIR)}"
cd "$WORK"
export COLUMNS=120

# The page quotes the output of most commands. A region is run as it is shown; its output is
# written to a file between capture_start and capture_end, printed again afterwards, and checked
# for the lines that do not change from one machine to the next.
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

# One SQL answer as JSON, for the checks.
sql_json() { lakana --output json sql "$1"; }

capture_start
# docs:start init
cd ~
lakana init churn --no-sample
cd churn
# docs:end init
capture_end
grep -Eq '^Created a Lakana project in .*churn\.$' "$captured"

# The page shows each file by its own path; here they are copied in, a stage at a time.
cp -R "$EXAMPLE_DIR/project/." .

# The page tells the reader to edit pyproject.toml. Here the file is the project's own, with the
# version of lakana taken from the wheel the runner was given, and the wheel's folder as the only
# source of lakana (the deviation this runner needs, see the top).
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
capture_start
# docs:start lock
uv lock
# docs:end lock
capture_end
grep -Eq '^Resolved [0-9]+ packages in ' "$captured"
grep -q '^name = "skops"$' uv.lock
grep -q '^name = "scikit-learn"$' uv.lock

# docs:start git-identity
git config --global user.name "Your Name"
git config --global user.email "you@example.com"
# docs:end git-identity

capture_start
# docs:start commit
git init
git add -A
git commit -m "Orders and customers, a fact and a dimension, and two feature tables"
# docs:end commit
capture_end

capture_start
# docs:start deploy
lakana repo create churn --kind local --url "$PWD"
lakana deploy --env dev
# docs:end deploy
capture_end
grep -Eq '^Deployed churn in dev at [0-9a-f]{40}$' "$captured"
for table in silver.customers silver.orders gold.fact_orders gold.dim_customer gold.customer_activity gold.customer_plan; do
  grep -Eq "^│ added +│ ${table//./\\.} +│$" "$captured"
done

capture_start
# docs:start run
lakana run --env dev
# docs:end run
capture_end
grep -Eq '^Run [0-9a-f-]{36} succeeded$' "$captured"
grep -Eq '^│ silver\.customers +│ succeeded +│ 1/3 +│ [0-9.]+s +│ 2000 +│' "$captured"
grep -Eq '^│ silver\.orders +│ succeeded +│ 1/3 +│ [0-9.]+s +│ 7143 +│' "$captured"
grep -Eq '^│ gold\.fact_orders +│ succeeded +│ 1/3 +│ [0-9.]+s +│ 7143 +│' "$captured"
grep -Eq '^│ gold\.dim_customer +│ succeeded +│ 1/3 +│ [0-9.]+s +│ 2000 +│' "$captured"
grep -Eq '^│ gold\.customer_activity +│ succeeded +│ 1/3 +│ [0-9.]+s +│ 8000 +│' "$captured"
grep -Eq '^│ gold\.customer_plan +│ succeeded +│ 1/3 +│ [0-9.]+s +│ 2000 +│' "$captured"

capture_start
# docs:start orders
lakana sql "SELECT order_id, ordered_at, amount FROM gold.fact_orders WHERE customer_id = 'C-0007' ORDER BY ordered_at"
# docs:end orders
capture_end
out=$(sql_json "SELECT order_id, CAST(ordered_at AS VARCHAR) AS day, CAST(amount AS DOUBLE) AS amount FROM gold.fact_orders WHERE customer_id = 'C-0007' ORDER BY ordered_at")
python3 -c '
import json, sys
rows = [(r["order_id"], r["day"], r["amount"]) for r in json.loads(sys.argv[1])]
assert rows == [(72, "2025-11-16", 45.0), (73, "2025-12-15", 52.0), (70, "2026-02-17", 31.0), (71, "2026-03-18", 38.0)], rows
' "$out"

capture_start
# docs:start activity
lakana sql "SELECT known_at, orders_90d, revenue_90d FROM gold.customer_activity WHERE customer_id = 'C-0007' ORDER BY known_at"
# docs:end activity
capture_end
out=$(sql_json "SELECT CAST(known_at AS VARCHAR) AS day, orders_90d, revenue_90d FROM gold.customer_activity WHERE customer_id = 'C-0007' ORDER BY known_at")
python3 -c '
import json, sys
rows = [(r["day"], r["orders_90d"], r["revenue_90d"]) for r in json.loads(sys.argv[1])]
assert rows == [("2026-01-01", 2.0, 97.0), ("2026-02-01", 2.0, 97.0), ("2026-03-01", 2.0, 83.0), ("2026-04-01", 2.0, 69.0)], rows
' "$out"

capture_start
# docs:start features
lakana graph lineage gold.customer_activity --direction upstream --env dev
lakana graph lineage gold.customer_plan --direction upstream --env dev
# docs:end features
capture_end
# exit criterion 1: feature tables from silver and gold facts and dimensions. Both feature tables
# are feature tables in the catalog, keyed by customer; the activity is built from the gold fact
# and the plan from the gold history dimension, and those two from silver. Nothing reads bronze.
FEATURE_SOURCES='
import json, sys
graph = json.loads(sys.argv[1])
names = {n["id"]: n for n in graph["nodes"]}
reads = {(names[e["source"]]["name"], names[e["target"]]["name"]) for e in graph["edges"] if e["kind"] == "reads"}
assert reads == {tuple(pair) for pair in json.loads(sys.argv[2])}, reads
kinds = {n["name"]: n["model_kind"] for n in graph["nodes"] if n["kind"] == "table"}
assert kinds == json.loads(sys.argv[3]), kinds
assert not [n for n in graph["nodes"] if n["name"].startswith("bronze.")], graph
'
out=$(lakana --output json graph lineage gold.customer_activity --direction upstream --env dev)
python3 -c "$FEATURE_SOURCES" "$out" \
  '[["gold.customer_activity", "gold.fact_orders"], ["gold.fact_orders", "silver.orders"]]' \
  '{"gold.customer_activity": "feature", "gold.fact_orders": "fact", "silver.orders": null}'
out=$(lakana --output json graph lineage gold.customer_plan --direction upstream --env dev)
python3 -c "$FEATURE_SOURCES" "$out" \
  '[["gold.customer_plan", "gold.dim_customer"], ["gold.dim_customer", "silver.customers"]]' \
  '{"gold.customer_plan": "feature", "gold.dim_customer": "dimension", "silver.customers": "dimension"}'
for table in gold.customer_activity gold.customer_plan; do
  out=$(lakana --output json table show "$table" --env dev)
  python3 -c '
import json, sys
model = json.loads(sys.argv[1])["model"]
assert (model["kind"], model["key"]) == ("feature", ["customer_id"]), model
assert {c["check"]: c["outcome"] for c in model["checks"]}["key_unique"] == "passed", model
' "$out"
done

# A customer changes plan: the CRM's export now says that every customer whose number ends in 7
# moved to the pro plan on 15 February 2026. The page shows the new file whole.
cp "$EXAMPLE_DIR/february/assets/silver/customers.sql" assets/silver/customers.sql
capture_start
# docs:start plan-change
git commit -am "Customers ending in 7 moved to the pro plan on 15 February"
lakana deploy --env dev
lakana run --env dev
# docs:end plan-change
capture_end
grep -Eq '^Run [0-9a-f-]{36} succeeded$' "$captured"

capture_start
# docs:start plan-history
lakana sql "SELECT customer_id, plan_price, strftime(timezone('UTC', valid_from), '%Y-%m-%d') AS valid_from, strftime(timezone('UTC', valid_to), '%Y-%m-%d') AS valid_to FROM gold.customer_plan WHERE customer_id = 'C-0007' ORDER BY valid_from"
# docs:end plan-history
capture_end
# The first version reaches back to the earliest time; the second starts on the day the CRM gave.
out=$(sql_json "SELECT plan_price, strftime(timezone('UTC', valid_from), '%Y-%m-%d %H:%M') AS valid_from, strftime(timezone('UTC', valid_to), '%Y-%m-%d %H:%M') AS valid_to FROM gold.customer_plan WHERE customer_id = 'C-0007' ORDER BY valid_from")
python3 -c '
import json, sys
rows = [(r["plan_price"], r["valid_from"], r["valid_to"]) for r in json.loads(sys.argv[1])]
assert rows == [(20.0, "0001-01-01 00:00", "2026-02-15 00:00"), (40.0, "2026-02-15 00:00", None)], rows
' "$out"
# 200 customers end in 7; 67 of them were already on the pro plan, so 133 have a second version.
out=$(sql_json "SELECT count(*) AS n FROM gold.customer_plan WHERE NOT is_current")
python3 -c 'import json,sys; assert json.loads(sys.argv[1]) == [{"n": 133}], sys.argv[1]' "$out"

# The spine and a table that shows the training set.
cp -R "$EXAMPLE_DIR/training/." .
capture_start
# docs:start training-rows
git add -A
git commit -m "The churn spine and the rows a model learns from"
lakana deploy --env dev
lakana run --env dev --select gold.churn_spine --select gold.churn_training_rows
# docs:end training-rows
capture_end
grep -Eq '^Run [0-9a-f-]{36} succeeded$' "$captured"
grep -Eq '^│ gold\.churn_spine +│ succeeded +│ 1/3 +│ [0-9.]+s +│ 4000 +│' "$captured"
grep -Eq '^│ gold\.churn_training_rows +│ succeeded +│ 1/3 +│ [0-9.]+s +│ 4000 +│' "$captured"

capture_start
# docs:start training-c0007
lakana sql "SELECT as_of, revenue_90d, orders_90d, plan_price, churned FROM gold.churn_training_rows WHERE customer_id = 'C-0007' ORDER BY as_of"
# docs:end training-c0007
capture_end
# exit criterion 2: point-in-time correct. On 1 February C-0007's revenue holds the orders of
# November and December (97), not the one of 17 February, and the plan is the plus plan (20) it
# had then; on 1 March the revenue holds December and February (83), and the plan is pro (40).
out=$(sql_json "SELECT CAST(as_of AS VARCHAR) AS as_of, revenue_90d, orders_90d, plan_price, churned FROM gold.churn_training_rows WHERE customer_id = 'C-0007' ORDER BY as_of")
python3 -c '
import json, sys
rows = [(r["as_of"], r["revenue_90d"], r["orders_90d"], r["plan_price"], r["churned"]) for r in json.loads(sys.argv[1])]
assert rows == [("2026-02-01", 97.0, 2.0, 20.0, False), ("2026-03-01", 83.0, 2.0, 40.0, False)], rows
' "$out"
# Every spine row stays, and every one finds a value in both feature tables.
out=$(sql_json "SELECT count(*) AS n, count(revenue_90d) AS revenue, count(plan_price) AS plan FROM gold.churn_training_rows")
python3 -c 'import json,sys; assert json.loads(sys.argv[1]) == [{"n": 4000, "revenue": 4000, "plan": 4000}], sys.argv[1]' "$out"

# The model, trained by hand: never in the job that scores.
cp -R "$EXAMPLE_DIR/model/." .
capture_start
# docs:start train
git add -A
git commit -m "A churn model"
lakana deploy --env dev
lakana run --env dev --select gold.churn_model
# docs:end train
capture_end
grep -Eq '^Run [0-9a-f-]{36} succeeded$' "$captured"
grep -Eq '^│ gold\.churn_model +│ succeeded +│ 1/3 +│' "$captured"

capture_start
# docs:start model-list
lakana model list --env dev
# docs:end model-list
capture_end
out=$(lakana --output json model list --env dev)
python3 -c '
import json, sys
page = json.loads(sys.argv[1])
assert [(m["namespace"], m["name"], m["current_version"], m["latest_format"], m["runs_code_versions"]) for m in page["items"]] == [
    ("gold", "churn_model", 1, "skops", 0)
], page
' "$out"

capture_start
# docs:start version-show
lakana model version show gold.churn_model --env dev
# docs:end version-show
capture_end
# exit criterion 2: trained, logged and registered. Version 1 is stored in skops, a format whose
# loading runs no code, with its params and the metrics it logged on the held-out customers, and
# with its training set: the spine and both feature tables, each at the snapshot the run read.
out=$(lakana --output json model version show gold.churn_model --env dev)
python3 -c '
import json, sys
v = json.loads(sys.argv[1])
assert (v["artifact"]["version"], v["format"], v["runs_code"], v["library"]) == (1, "skops", False, "scikit-learn"), v
assert [f["name"] for f in v["features"]] == ["revenue_90d", "orders_90d", "plan_price"], v
assert v["params"] == {"class_weight": "balanced"}, v
assert 0.6 < v["metrics"]["auc"] < 0.8, v["metrics"]
(train,) = v["training_sets"]
assert (train["spine"], train["time"]) == ("gold.churn_spine", "as_of"), train
tables = {t["table"]: (t["key"], t["time"]) for t in train["tables"]}
assert tables == {"gold.customer_activity": (["customer_id"], "known_at"), "gold.customer_plan": (["customer_id"], None)}, tables
(read,) = v["inputs"]
assert sorted(read["snapshots"]) == ["gold.churn_spine", "gold.customer_activity", "gold.customer_plan"], read
assert all(s.isdecimal() for s in read["snapshots"].values()), read
' "$out"
metrics=$(python3 -c 'import json,sys; print(len(json.loads(sys.argv[1])["metrics"]))' "$out")

capture_start
# docs:start metrics
lakana sql "SELECT name, round(value, 3) AS value FROM gold.churn_model__metrics WHERE version = 1 ORDER BY name"
# docs:end metrics
capture_end
out=$(sql_json "SELECT count(*) AS n FROM gold.churn_model__metrics WHERE version = 1")
python3 -c 'import json,sys; assert json.loads(sys.argv[1]) == [{"n": int(sys.argv[2])}], sys.argv[1]' "$out" "$metrics"

# The champion: the pointer goes under the environment in lakana.yaml; the page shows the whole
# section.
python3 - "$EXAMPLE_DIR/pointers.yaml" <<'PY'
import sys
text = open("lakana.yaml").read()
old = "environments:\n  prod:\n    secrets_scan: block\n"
assert text.count(old) == 1, text
open("lakana.yaml", "w").write(text.replace(old, open(sys.argv[1]).read()))
PY
capture_start
# docs:start pointers
git commit -am "Version 1 of the churn model is the champion in dev"
lakana deploy --env dev
# docs:end pointers
capture_end
grep -Fxq "  gold.churn_model champion: set to 1" "$captured"
if grep -Fq "warning:" "$captured"; then echo "the pointer's deploy warned" >&2; exit 1; fi

# The scoring asset and the job that runs it every minute.
cp -R "$EXAMPLE_DIR/scores/." .
cat "$EXAMPLE_DIR/jobs.yaml" >> lakana.yaml
capture_start
# docs:start schedule-deploy
git add -A
git commit -m "Score every customer every minute with the champion"
lakana deploy --env dev
# docs:end schedule-deploy
capture_end
grep -Eq '^Deployed churn in dev at [0-9a-f]{40}$' "$captured"
grep -Eq '^│ added +│ gold\.churn_scores +│$' "$captured"
grep -Fxq '  added score_churn' "$captured"
grep -Fxq 'warning: job `score_churn` has a schedule but no run principal is bound in `dev`; it does not run until an admin binds one with `lakana deployment set-run-as`' "$captured"
test "$(grep -c "warning:" "$captured")" -eq 1

capture_start
# docs:start schedule-bind
lakana principal create etl-dev --type SERVICE_ACCOUNT
lakana grant create --principal etl-dev --role DATA_ENGINEER --kind ENVIRONMENT --env dev
lakana deployment set-run-as churn --env dev --principal etl-dev
# docs:end schedule-bind
capture_end
grep -Fxq 'Created service account etl-dev' "$captured"
grep -Eq '^Created grant [0-9a-f-]{36} \(DATA_ENGINEER on environment dev\) to etl-dev$' "$captured"
grep -Eq '^│ run_as +│ etl-dev +│$' "$captured"

# Wait for the schedule: the next minute starts within 60 s, and the run takes a few seconds.
# Nobody runs anything by hand from here on, so every run of the job is the schedule's.
scheduled=""
deadline=$((SECONDS + 150))
while [ "$SECONDS" -lt "$deadline" ]; do
  out=$(lakana --output json runs list --env dev --job score_churn --status succeeded --limit 1) \
    || { echo "lakana runs list failed" >&2; exit 1; }
  scheduled=$(python3 -c 'import json,sys; runs=json.loads(sys.argv[1])["items"]; print(runs[0]["id"] if runs else "")' "$out")
  [ -z "$scheduled" ] || break
  out=$(lakana --output json runs list --env dev --job score_churn --status failed --status cancelled)
  python3 -c 'import json,sys; assert json.loads(sys.argv[1])["items"] == [], sys.argv[1]' "$out"
  sleep 3
done
test -n "$scheduled" || { echo "no scheduled run succeeded within 150 s" >&2; exit 1; }

capture_start
# docs:start schedule-runs
lakana runs list --env dev --job score_churn --status succeeded --limit 1
# docs:end schedule-runs
capture_end
RUN_ID=$(lakana --output json runs list --env dev --job score_churn --status succeeded --limit 1 | python3 -c 'import json,sys; print(json.load(sys.stdin)["items"][0]["id"])')
grep -Fq "$RUN_ID" "$captured"

capture_start
# docs:start schedule-run
lakana runs show "$RUN_ID" --env dev
# docs:end schedule-run
capture_end
# exit criterion 3: a scheduled scoring asset writes predictions to gold. The schedule started the
# run, as etl-dev; it rebuilt the features and wrote every customer's score with the champion,
# and it did not train the model: a scoring run always reads the pointer.
out=$(lakana --output json runs show "$RUN_ID" --env dev)
python3 -c '
import json, sys
r = json.loads(sys.argv[1])
assert (r["status"], r["trigger"], r["job"], r["run_as"], r["triggered_by"]) == ("succeeded", "schedule", "score_churn", "etl-dev", "etl-dev"), r
tasks = {t["asset"]: t["status"] for t in r["tasks"]}
assert tasks == {
    "silver.customers": "succeeded", "silver.orders": "succeeded", "gold.fact_orders": "succeeded",
    "gold.dim_customer": "succeeded", "gold.customer_activity": "succeeded",
    "gold.customer_plan": "succeeded", "gold.churn_scores": "succeeded",
}, tasks
assert {t["asset"]: t["rows_written"] for t in r["tasks"]}["gold.churn_scores"] == 2000, r
' "$out"

capture_start
# docs:start scores
lakana sql "SELECT model_version, model_pointer, act, count(*) AS customers, round(avg(churn_score), 2) AS average FROM gold.churn_scores GROUP BY ALL"
# docs:end scores
capture_end
out=$(sql_json "SELECT model_version, model_pointer, act, count(*) AS n, min(churn_score) AS low, max(churn_score) AS high FROM gold.churn_scores GROUP BY ALL")
python3 -c '
import json, sys
(r,) = json.loads(sys.argv[1])
assert (r["model_version"], r["model_pointer"], r["act"], r["n"]) == (1, "champion", True, 2000), r
assert 0 < r["low"] < r["high"] < 1, r
' "$out"

# Who sees what: an analyst who may query dev and read the scores, and nothing else.
capture_start
# docs:start analyst
lakana principal create ana --type USER
lakana grant create --principal ana --action SUBMIT_QUERY --kind ENVIRONMENT --env dev
lakana grant create --principal ana --action READ_TABLE --kind TABLE --env dev --namespace gold --table churn_scores
lakana token issue ana ana-laptop
# docs:end analyst
capture_end
grep -Eq '^Created grant [0-9a-f-]{36} \(SUBMIT_QUERY on environment dev\) to ana$' "$captured"
grep -Eq '^Created grant [0-9a-f-]{36} \(READ_TABLE on table gold\.churn_scores in environment dev\) to ana$' "$captured"
TOKEN=$(sed -n 's/^Token: //p' "$captured")
case "$TOKEN" in lakana_pat_*) ;; *) echo "no token in the output" >&2; exit 1 ;; esac

# Ana's commands run on this machine, as the page has the reader run them: from a profile of her
# own, named on each command, beside the administrator's profile `local`, which stays the default.
# The address of the instance is the one the administrator's profile holds (the page names
# http://localhost:8765 and `lakana profile list`).
URL=$(lakana --output json profile list | python3 -c 'import json,sys; print(json.load(sys.stdin)["items"][0]["url"])')
capture_start
# docs:start analyst-login
printf '%s\n' "$TOKEN" | lakana login --profile ana --url "$URL" --env dev --token-stdin
# docs:end analyst-login
capture_end
grep -Fq 'Logged in as ana (USER) at' "$captured"
grep -Fq "saved profile 'ana'" "$captured"
# Without --profile a command still runs as the administrator: the login did not switch profiles.
lakana --output json whoami | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["name"] == "admin", d'
lakana --profile ana --output json whoami | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["name"] == "ana", d'

capture_start
# docs:start analyst-reads
lakana --profile ana sql "SELECT customer_id, round(churn_score, 2) AS churn_score FROM gold.churn_scores WHERE act ORDER BY churn_score DESC, customer_id LIMIT 3"
# docs:end analyst-reads
capture_end
# exit criterion 7: everything goes through the API and grants. Ana reads the scores to act on...
out=$(lakana --profile ana --output json sql "SELECT count(*) AS n FROM gold.churn_scores WHERE act")
python3 -c 'import json,sys; assert json.loads(sys.argv[1]) == [{"n": 2000}], sys.argv[1]' "$out"

# ...and nothing else: the model is refused with the same words as a model that does not exist,
# so the refusal does not tell her that it exists; so are its drift and the training rows.
trap - ERR
set +e
capture_start
# docs:start analyst-refused
lakana --profile ana model show gold.churn_model
# docs:end analyst-refused
status=$?
capture_end
set -e
trap 'echo "run.sh line ${LINENO}: ${BASH_COMMAND}" >&2' ERR
test "$status" -eq 5
grep -Fxq "Error: 'ana' may not READ_TABLE this." "$captured"
REFUSED=$(cat "$captured")
refused_alike() {
  local status=0 text
  text=$(lakana --profile ana "$@" 2>&1) || status=$?
  test "$status" -eq 5 || { echo "lakana $* exited $status, not 5: $text" >&2; return 1; }
  test "$text" = "$REFUSED" || { echo "lakana $* said: $text" >&2; return 1; }
}
refused_alike model show gold.nope_model
refused_alike model version show gold.churn_model
refused_alike model drift list gold.churn_model
refused_alike model compare gold.churn_model
refused_alike model compare gold.nope_model
status=0
lakana --profile ana sql "SELECT count(*) AS n FROM gold.churn_training_rows" > "$WORK/refused.txt" 2>&1 || status=$?
test "$status" -ne 0
grep -Fq "PermissionDenied" "$WORK/refused.txt"
# Lineage starts at a table she may read, and still names nothing she may not: neither the model
# nor its spine and feature tables, nor the silver and gold tables behind them.
HIDDEN='["gold.churn_model", "gold.churn_spine", "gold.customer_activity", "gold.customer_plan", "gold.dim_customer", "gold.fact_orders", "silver.customers", "silver.orders"]'
out=$(lakana --profile ana --output json table lineage gold.churn_scores)
python3 -c '
import json, sys
d = json.loads(sys.argv[1])
names = {n["name"] for n in d["nodes"]}
assert names == {"gold.churn_scores"}, names
assert not names & set(json.loads(sys.argv[2])) and d["hidden_nodes"] > 0, d
' "$out" "$HIDDEN"
out=$(lakana --profile ana --output json graph lineage gold.churn_scores --direction upstream)
python3 -c '
import json, sys
d = json.loads(sys.argv[1])
names = {n["name"] for n in d["nodes"]}
assert not names & set(json.loads(sys.argv[2])), names
assert "gold.churn_scores" in names, names
' "$out" "$HIDDEN"
# The scheduled runs run as etl-dev, never as the administrator who deployed.
out=$(lakana --output json runs list --env dev --job score_churn)
python3 -c '
import json, sys
runs = json.loads(sys.argv[1])["items"]
assert runs and {(r["trigger"], r["run_as"]) for r in runs} == {("schedule", "etl-dev")}, runs
' "$out"

capture_start
# docs:start lineage
lakana table lineage gold.churn_scores --env dev
# docs:end lineage
capture_end
# exit criterion 6: lineage connects predictions to model version to training data. The scores'
# edge from the model names version 1, the version every score row names; version 1's edges come
# from the spine and both feature tables at exactly the snapshots its record names. The version
# page's Lineage and Training data tabs read these same answers; ui/e2e-server/models.spec.ts
# proves that the Models area renders them.
lineage=$(lakana --output json table lineage gold.churn_scores --env dev)
record=$(lakana --output json model version show gold.churn_model 1 --env dev)
scored=$(sql_json "SELECT DISTINCT model_version FROM gold.churn_scores")
python3 -c '
import json, sys
lineage, record, scored = (json.loads(a) for a in sys.argv[1:])
names = {n["id"]: (n["name"], n["kind"]) for n in lineage["nodes"]}
edges = {}
for e in lineage["edges"]:
    edges[(names[e["source_id"]][0], names[e["target_id"]][0])] = (e["source_snapshot_id"], e["target_snapshot_id"])
assert names[lineage["root_id"]] == ("gold.churn_scores", "TABLE"), lineage
assert ("gold.churn_model", "ARTIFACT") in names.values(), names
assert scored == [{"model_version": 1}], scored
version = str(scored[0]["model_version"])  # the edges name it as text
assert edges[("gold.churn_model", "gold.churn_scores")][0] == version, edges
snapshots = record["inputs"][0]["snapshots"]
for table in ("gold.churn_spine", "gold.customer_activity", "gold.customer_plan"):
    assert edges[(table, "gold.churn_model")] == (snapshots[table], version), (table, edges, snapshots)
assert ("gold.churn_scores", "gold.churn_model") not in edges, edges
' "$lineage" "$record" "$scored"

capture_start
# docs:start schedule-pause
lakana job pause score_churn --env dev
# docs:end schedule-pause
capture_end
grep -Fxq "Paused score_churn in dev; resume it with 'lakana job resume score_churn --env dev'." "$captured"
# A paused job starts nothing: after the next minute has begun, no run was added. A run that had
# started before the pause may still end; it is in both lists.
before=$(lakana --output json runs list --env dev --job score_churn | python3 -c 'import json,sys; print(" ".join(sorted(r["id"] for r in json.load(sys.stdin)["items"])))')
sleep 65
after=$(lakana --output json runs list --env dev --job score_churn | python3 -c 'import json,sys; print(" ".join(sorted(r["id"] for r in json.load(sys.stdin)["items"])))')
test "$before" = "$after" || { echo "the paused job started a run: $before -> $after" >&2; exit 1; }

# Part 2, "Compare, test and watch a model". It starts where part 1 ends: the job is paused, so
# from here on only the commands the page shows run anything, and no scheduled run moves a count
# or races a deploy that moves a pointer.
out=$(lakana --output json job show score_churn --env dev)
python3 -c 'import json,sys; job=json.loads(sys.argv[1]); assert job["paused_at"] is not None, job' "$out"

# A challenger: the same asset, which now also learns how the features combine (squares and
# products up to the third degree). It differs from the champion in its pipeline and params, not
# in a regularisation strength alone, so the two score differently. The page shows the file whole.
cp "$EXAMPLE_DIR/challenger/assets/gold/churn_model.py" assets/gold/churn_model.py
capture_start
# docs:start challenger
git commit -am "A challenger that also learns how the features combine"
lakana deploy --env dev
lakana run --env dev --select gold.churn_model
# docs:end challenger
capture_end
grep -Eq '^Run [0-9a-f-]{36} succeeded$' "$captured"
out=$(lakana --output json model version show gold.churn_model --env dev)
first=$(lakana --output json model version show gold.churn_model 1 --env dev)
python3 -c '
import json, sys
v, first = (json.loads(a) for a in sys.argv[1:])
assert (v["artifact"]["version"], v["format"], v["runs_code"]) == (2, "skops", False), v
assert v["params"] == {"class_weight": "balanced", "degree": 3}, v
assert [f["name"] for f in v["features"]] == [f["name"] for f in first["features"]], v
assert v["metrics"]["auc"] > first["metrics"]["auc"] + 0.02, (v["metrics"], first["metrics"])
' "$out" "$first"

# The pointers name both versions; the page shows the section of lakana.yaml whole.
python3 - "$EXAMPLE_DIR/pointers.yaml" "$EXAMPLE_DIR/challenger/pointers.yaml" <<'PY'
import sys
text = open("lakana.yaml").read()
old, new = (open(path).read() for path in sys.argv[1:])
assert text.count(old) == 1, text
open("lakana.yaml", "w").write(text.replace(old, new))
PY
cp "$EXAMPLE_DIR"/challenger/assets/gold/churn_holdout* "$EXAMPLE_DIR"/challenger/assets/gold/churn_comparison.py assets/gold/
capture_start
# docs:start shadow
git add -A
git commit -m "Score the challenger in shadow on held-out customers, and compare"
lakana deploy --env dev
# docs:end shadow
capture_end
grep -Fxq "  gold.churn_model challenger: set to 2" "$captured"
if grep -Fq "warning:" "$captured"; then echo "the challenger's deploy warned" >&2; exit 1; fi

capture_start
# docs:start shadow-run
lakana run --env dev --select gold.churn_holdout --select gold.churn_holdout_scores --select gold.churn_comparison
# docs:end shadow-run
capture_end
grep -Eq '^Run [0-9a-f-]{36} succeeded$' "$captured"

capture_start
# docs:start shadow-rows
lakana sql "SELECT model_version, model_pointer, act, count(*) AS customers FROM gold.churn_holdout_scores GROUP BY ALL ORDER BY model_version"
# docs:end shadow-rows
capture_end
# exit criterion 4: a Challenger shadow-scores. The champion's rows are acted on and the
# challenger's are not, and both scored the same 200 held-out customers in the same run.
out=$(sql_json "SELECT model_version, model_pointer, act, count(*) AS n, count(DISTINCT customer_id) AS customers, count(DISTINCT scored_at) AS runs FROM gold.churn_holdout_scores GROUP BY ALL ORDER BY model_version")
python3 -c '
import json, sys
assert json.loads(sys.argv[1]) == [
    {"model_version": 1, "model_pointer": "champion", "act": True, "n": 200, "customers": 200, "runs": 1},
    {"model_version": 2, "model_pointer": "challenger", "act": False, "n": 200, "customers": 200, "runs": 1},
], sys.argv[1]
' "$out"
out=$(sql_json "SELECT count(*) AS n FROM (SELECT customer_id FROM gold.churn_holdout_scores WHERE model_version = 1 INTERSECT SELECT customer_id FROM gold.churn_holdout_scores WHERE model_version = 2)")
python3 -c 'import json,sys; assert json.loads(sys.argv[1]) == [{"n": 200}], sys.argv[1]' "$out"

capture_start
# docs:start comparison
lakana sql "SELECT metric, round(max(value) FILTER (WHERE model_pointer = 'champion'), 3) AS champion, round(max(value) FILTER (WHERE model_pointer = 'challenger'), 3) AS challenger FROM gold.churn_comparison GROUP BY metric ORDER BY metric"
# docs:end comparison
capture_end
out=$(sql_json "SELECT model_version, model_pointer, count(*) AS metrics, min(rows) AS low, max(rows) AS high FROM gold.churn_comparison GROUP BY ALL ORDER BY model_version")
python3 -c '
import json, sys
assert json.loads(sys.argv[1]) == [
    {"model_version": 1, "model_pointer": "champion", "metrics": 8, "low": 200, "high": 200},
    {"model_version": 2, "model_pointer": "challenger", "metrics": 8, "low": 200, "high": 200},
], sys.argv[1]
' "$out"

# The two versions side by side on what their training logged, and the comparison table found
# downstream of the model.
capture_start
# docs:start compare
lakana model compare gold.churn_model --env dev
# docs:end compare
capture_end
grep -Fq "version 1 (champion)" "$captured"
grep -Fq "version 2 (challenger)" "$captured"
grep -Fqx "  gold.churn_comparison  metrics by model_version, model_pointer" "$captured"
grep -Fqx "    lakana table preview gold.churn_comparison --env dev" "$captured"
compared=$(lakana --output json model compare gold.churn_model --env dev)
second=$(lakana --output json model version show gold.churn_model 2 --env dev)
python3 -c '
import json, sys
compared, *shown = (json.loads(a) for a in sys.argv[1:])
assert [v["artifact"]["version"] for v in compared["versions"]] == [1, 2], compared
assert [v["metrics"] for v in compared["versions"]] == [v["metrics"] for v in shown], compared
assert [v["params"] for v in compared["versions"]] == [v["params"] for v in shown], compared
assert [(c["table"], c["kind"]) for c in compared["comparisons"]] == [("gold.churn_comparison", "metrics")], compared
assert compared["comparisons_truncated"] is False, compared
' "$compared" "$first" "$second"

# The promotion: champion moves to 2, and challenger is no longer set.
sed -i 's/        gold.churn_model: {champion: 1, challenger: 2}/        gold.churn_model: {champion: 2}/' lakana.yaml
grep -Fqx '        gold.churn_model: {champion: 2}' lakana.yaml
capture_start
# docs:start promote
git commit -am "Promote version 2 of the churn model to champion"
lakana deploy --env dev
# docs:end promote
capture_end
grep -Fxq "  gold.churn_model champion: 1 → 2" "$captured"
grep -Fxq "  gold.churn_model challenger: removed (was 2)" "$captured"
grep -Fxq 'warning: gold.churn_holdout_scores: input `model` shadows pointer `challenger` of `gold.churn_model`, which dev does not set; its runs score without it until it is set.' "$captured"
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
assert len(moves) == 2 and moves[0] == ("moved", 1, 2, sys.argv[2]) and moves[1][:3] == ("set", None, 1), moves
' "$out" "$promoted"

# Drift. Version 2's training profile is what every scoring run's features are judged against.
capture_start
# docs:start profile
lakana model profile show gold.churn_model --env dev
# docs:end profile
capture_end
grep -Eq "^Version 2, profiled " "$captured"
out=$(lakana --output json model profile show gold.churn_model --env dev)
python3 -c '
import json, sys
profile = json.loads(sys.argv[1])
assert (profile["version"], profile["state"]) == (2, "ready"), profile
(train,) = profile["training_sets"]
assert train["rows"] == 4000, train
assert [c["name"] for c in train["columns"]] == ["revenue_90d", "orders_90d", "plan_price"], train
' "$out"

# The shift: the orders' export starts sending amounts in cents, a hundred times the values the
# model was trained on. The page shows the one line that changes.
cp "$EXAMPLE_DIR/drift/assets/silver/orders.sql" assets/silver/orders.sql
test "$(git diff --numstat | awk '{print $1, $2, $3}')" = "1 1 assets/silver/orders.sql"
capture_start
# docs:start shift
git commit -am "Orders: amounts in cents"
lakana deploy --env dev
lakana run --env dev --select silver.orders --select gold.fact_orders --select gold.customer_activity --select gold.churn_scores
# docs:end shift
capture_end
grep -Eq '^Run [0-9a-f-]{36} succeeded$' "$captured"
shifted=$(grep -Eo '^Run [0-9a-f-]{36} succeeded$' "$captured" | cut -d' ' -f2)
out=$(sql_json "SELECT DISTINCT model_version, model_pointer FROM gold.churn_scores")
python3 -c 'import json,sys; assert json.loads(sys.argv[1]) == [{"model_version": 2, "model_pointer": "champion"}], sys.argv[1]' "$out"

# `lakana run` returns once the worker has judged the drift the scoring task queued, so the list
# holds the run's results at once. At 136 columns the run id and the alert's time each stay on
# one line, where the page's check can mask them.
export COLUMNS=136
capture_start
# docs:start drift
lakana model drift list gold.churn_model --env dev --state fired --kind feature
# docs:end drift
capture_end
export COLUMNS=120
# exit criterion 5: drift is computed and an injected shift raises an alert. The scoring run of
# the shift judged each feature against version 2's training data: revenue_90d fired, with an
# alert that names the version, its pointer, the feature and the next step; the other features
# did not move.
out=$(lakana --output json model drift list gold.churn_model --env dev --kind feature --run "$shifted")
python3 -c '
import json, sys
page = json.loads(sys.argv[1])
results = {r["column"]: r for r in page["items"]}
assert sorted(results) == ["orders_90d", "plan_price", "revenue_90d"], page
revenue = results["revenue_90d"]
assert (revenue["state"], revenue["version"], revenue["pointer"], revenue["measure"]) == ("fired", 2, "champion", "psi"), revenue
assert revenue["observed"]["psi"] >= 0.2 and revenue["run_id"] == sys.argv[2], revenue
assert revenue["table"] == "gold.churn_scores", revenue
assert revenue["alert"].startswith(
    "gold.churn_model version 2 (champion): feature revenue_90d drifted from its training data: "
), revenue
assert {results[c]["state"] for c in ("orders_90d", "plan_price")} == {"ok"}, results
' "$out" "$shifted"
out=$(lakana --output json model version show gold.churn_model --env dev)
python3 -c '
import json, sys
drift = json.loads(sys.argv[1])["drift"]
assert (drift["state"], drift["run_id"], drift["fired"]) == ("fired", sys.argv[2], 1), drift
' "$out" "$shifted"

# Putting it back: the revert commit restores the file, and the next scoring run is steady again.
capture_start
# docs:start restore
git revert --no-edit HEAD
lakana deploy --env dev
lakana run --env dev --select silver.orders --select gold.fact_orders --select gold.customer_activity --select gold.churn_scores
# docs:end restore
capture_end
grep -Eq '^Run [0-9a-f-]{36} succeeded$' "$captured"
restored=$(grep -Eo '^Run [0-9a-f-]{36} succeeded$' "$captured" | cut -d' ' -f2)
cmp assets/silver/orders.sql "$EXAMPLE_DIR/project/assets/silver/orders.sql"
out=$(lakana --output json model drift list gold.churn_model --env dev --kind feature --run "$restored")
python3 -c '
import json, sys
page = json.loads(sys.argv[1])
assert {(r["column"], r["state"]) for r in page["items"]} == {
    ("revenue_90d", "ok"), ("orders_90d", "ok"), ("plan_price", "ok"),
}, page
' "$out"
# The version's summary follows its newest scoring run, the restored one: steady, as the page says.
out=$(lakana --output json model version show gold.churn_model --env dev)
python3 -c '
import json, sys
drift = json.loads(sys.argv[1])["drift"]
assert (drift["state"], drift["run_id"], drift["fired"]) == ("ok", sys.argv[2], 0), drift
' "$out" "$restored"

# An A/B test. A new challenger, version 3, trained on its own as before: one degree more.
sed -i 's/^DEGREE = 3$/DEGREE = 4/' assets/gold/churn_model.py
grep -qx 'DEGREE = 4' assets/gold/churn_model.py
capture_start
# docs:start ab-challenger
git commit -am "A new challenger, with one degree more"
lakana deploy --env dev
lakana run --env dev --select gold.churn_model
# docs:end ab-challenger
capture_end
grep -Eq '^Run [0-9a-f-]{36} succeeded$' "$captured"
out=$(lakana --output json model version show gold.churn_model --env dev)
python3 -c '
import json, sys
v = json.loads(sys.argv[1])
assert (v["artifact"]["version"], v["params"]) == (3, {"class_weight": "balanced", "degree": 4}), v
' "$out"

# The test goes beside the pointers; the page shows the environment's models section. The
# outcomes arrive through bronze and silver, and the offer's scores and the result are new assets.
python3 - "$EXAMPLE_DIR/ab/models.yaml" <<'PY'
import sys
text = open("lakana.yaml").read()
old = "    models:\n      pointers:\n        gold.churn_model: {champion: 2}\n"
assert text.count(old) == 1, text
open("lakana.yaml", "w").write(text.replace(old, open(sys.argv[1]).read()))
PY
cp -R "$EXAMPLE_DIR/ab/assets/." assets/
capture_start
# docs:start ab-start
git add -A
git commit -m "Start A/B test retention_april: the challenger acts for 10% of customers"
lakana deploy --env dev
# docs:end ab-start
capture_end
grep -Fxq "  gold.churn_model challenger: set to 3" "$captured"
grep -Fxq '  A/B test `retention_april` of `gold.churn_model` starts: challenger 10%; about 10% of entities move from the act pointer to challenger.' "$captured"
# gold.churn_scores and gold.churn_holdout_scores act on the champion without split=: they score
# as before, and the deploy says so, once for each.
test "$(grep -c "warning:" "$captured")" -eq 2
for asset in gold.churn_holdout_scores gold.churn_scores; do
  grep -Fxq "warning: $asset: input \`model\` acts on \`champion\` of \`gold.churn_model\`, where dev runs A/B test \`retention_april\`; add split=[<key columns>] to take part." "$captured"
done

capture_start
# docs:start ab-run
lakana run --env dev --select '*cancellations' --select gold.fact_churn_outcome --select gold.offer_customers --select gold.churn_offer_scores --select gold.churn_ab_result --select gold.churn_holdout_scores --select gold.churn_comparison
# docs:end ab-run
capture_end
grep -Eq '^Run [0-9a-f-]{36} succeeded$' "$captured"

capture_start
# docs:start ab-rows
lakana sql "SELECT ab_group, model_pointer, act, count(*) AS customers FROM gold.churn_offer_scores GROUP BY ALL ORDER BY ALL"
# docs:end ab-rows
capture_end
# exit criterion 4: an A/B split scores; outcomes arrive and both are evaluated. Every customer is
# scored by both versions and acted on with the version of their group, about 10 % with the
# challenger's.
out=$(sql_json "SELECT ab_test, ab_group, model_pointer, model_version, act, count(*) AS n FROM gold.churn_offer_scores GROUP BY ALL ORDER BY ALL")
python3 -c '
import json, sys
rows = json.loads(sys.argv[1])
assert {r["ab_test"] for r in rows} == {"retention_april"}, rows
assert {r["model_pointer"]: r["model_version"] for r in rows} == {"champion": 2, "challenger": 3}, rows
acted = {r["ab_group"]: r["n"] for r in rows if r["act"]}
assert sum(acted.values()) == 2000 and sorted(acted) == ["challenger", "champion"], rows
assert 140 <= acted["challenger"] <= 260, acted
assert sum(r["n"] for r in rows) == 4000, rows
for r in rows:
    assert r["act"] == (r["ab_group"] == r["model_pointer"]), r
' "$out"

capture_start
# docs:start ab-result
lakana sql "SELECT ab_group, rows, open, round(value, 3) AS churn_rate, round(difference, 3) AS difference, round(lower, 3) AS lower, round(upper, 3) AS upper, state FROM gold.churn_ab_result"
# docs:end ab-result
capture_end
# The outcomes: 600 of the 2,000 customers cancelled in the 30 days after the offer; the others
# have no row and count as "did not churn". Each group's churn rate is evaluated, and the
# challenger's difference from the champion has its interval. The seeded outcomes do not depend
# on the group, so the interval holds zero.
out=$(sql_json "SELECT count(*) AS n, count(DISTINCT customer_id) AS customers FROM gold.fact_churn_outcome")
python3 -c 'import json,sys; assert json.loads(sys.argv[1]) == [{"n": 600, "customers": 600}], sys.argv[1]' "$out"
out=$(sql_json "SELECT * FROM gold.churn_ab_result")
python3 -c '
import json, sys
rows = json.loads(sys.argv[1])
assert [r["ab_group"] for r in rows] == ["champion", "challenger"], rows
assert [r["state"] for r in rows] == ["ok", "ok"], rows
assert sum(r["rows"] for r in rows) == 2000 and all(r["open"] == 0 and r["missing"] == 0 for r in rows), rows
assert round(sum(r["value"] * r["rows"] for r in rows)) == 600, rows
champion, challenger = rows
assert champion["difference"] is None and challenger["difference"] is not None, rows
assert challenger["lower"] < challenger["difference"] < challenger["upper"], rows
assert challenger["lower"] < 0 < challenger["upper"], rows
' "$out"
# The holdout comparison ran in the same run, now with the champion, version 2, against the new
# challenger, version 3: the shadow evaluation and the A/B evaluation stand side by side.
out=$(sql_json "SELECT model_version, model_pointer, count(*) AS metrics FROM gold.churn_comparison GROUP BY ALL ORDER BY model_version")
python3 -c '
import json, sys
assert json.loads(sys.argv[1]) == [
    {"model_version": 2, "model_pointer": "champion", "metrics": 8},
    {"model_version": 3, "model_pointer": "challenger", "metrics": 8},
], sys.argv[1]
' "$out"

capture_start
# docs:start ab-compare
lakana model compare gold.churn_model --env dev
# docs:end ab-compare
capture_end
grep -Fq "version 2 (champion)" "$captured"
grep -Fq "version 3 (challenger)" "$captured"
grep -Fqx "    lakana table preview gold.churn_ab_result --env dev" "$captured"

# exit criterion 6: the Models area reads these answers (ui/e2e-server/models.spec.ts renders
# them). `lakana model compare` lists the outcome tables from GET .../models/churn_model/comparisons,
# the route of the Compare page's "On outcomes"; `lakana model drift list` reads GET
# .../models/churn_model/drift, the route of version 2's Drift tab, which holds the shift's run.
out=$(lakana --output json model compare gold.churn_model --env dev)
python3 -c '
import json, sys
compared = json.loads(sys.argv[1])
assert [v["artifact"]["version"] for v in compared["versions"]] == [2, 3], compared
tables = sorted((c["table"], c["kind"]) for c in compared["comparisons"])
assert tables == [("gold.churn_ab_result", "groups"), ("gold.churn_comparison", "metrics")], tables
assert compared["comparisons_truncated"] is False, compared
' "$out"
out=$(lakana --output json model drift list gold.churn_model --env dev --version 2 --kind feature)
python3 -c '
import json, sys
page = json.loads(sys.argv[1])
runs = {r["run_id"] for r in page["items"] if r["column"] == "revenue_90d" and r["state"] == "fired"}
assert runs == {sys.argv[2]}, page
' "$out" "$shifted"
# Ana may read the scores and not the model: its comparison is refused her with the words of a
# model that does not exist, now that outcome tables lie downstream of it.
refused_alike model compare gold.churn_model
refused_alike model compare gold.churn_model 2 3
# With --output json too, the refusal of the model and of a model that does not exist are one text.
json_refusal() {
  local status=0 text
  text=$(lakana --profile ana --output json model compare "$1" 2>&1) || status=$?
  test "$status" -eq 5 || { echo "model compare $1 exited $status, not 5: $text" >&2; return 1; }
  printf '%s' "$text"
}
real=$(json_refusal gold.churn_model)
missing=$(json_refusal gold.nope_model)
test -n "$real"
python3 -c '
import json, sys
error = json.loads(sys.argv[1])
assert "may not READ_TABLE" in json.dumps(error), error
' "$real"
test "$real" = "$missing" || { echo "the JSON refusals differ: $real / $missing" >&2; exit 1; }

# Ending the test: remove it from lakana.yaml and deploy. The rows and the test's history stay.
python3 - <<'PY'
text = open("lakana.yaml").read()
old = "      ab_tests:\n        gold.churn_model: {name: retention_april, split: {challenger: 10%}}\n"
assert text.count(old) == 1, text
open("lakana.yaml", "w").write(text.replace(old, ""))
PY
capture_start
# docs:start ab-end
git commit -am "End A/B test retention_april"
lakana deploy --env dev
lakana model ab-test list gold.churn_model --env dev --status ended
# docs:end ab-end
capture_end
grep -Fxq '  A/B test `retention_april` of `gold.churn_model` ends: challenger 10%; about 10% of entities move from challenger back to the act pointer.' "$captured"
out=$(lakana --output json model ab-test list gold.churn_model --env dev --status ended)
python3 -c '
import json, sys
page = json.loads(sys.argv[1])
assert [(t["name"], t["status"]) for t in page["items"]] == [("retention_april", "ended")], page
' "$out"

# The job stayed paused through part 2: it started no run of its own.
now=$(lakana --output json runs list --env dev --job score_churn | python3 -c 'import json,sys; print(" ".join(sorted(r["id"] for r in json.load(sys.stdin)["items"])))')
test "$now" = "$after" || { echo "the paused job started a run: $after -> $now" >&2; exit 1; }
