# Compare, test and watch a model

This is the second part of the machine-learning tutorial. In [the first
part](train-a-model.md) you trained a churn model, named version 1 the **champion**, and scored
every customer with it on a schedule. A model does not stay right for ever: you will train better
versions, and the data it scores will change under it. At the end of this part you will know how
to:

1. **Judge a challenger.** Train a new version, score it beside the champion without acting on its
   scores, compare the two on the same customers, and promote it.
2. **Watch for drift.** See what the model learned from, change the data under it, and read the
   alert Lakana raises.
3. **Run an A/B test.** Act on the challenger's scores for a share of the customers, let the
   outcomes arrive as ordinary data, and compare the groups.
4. **Find it all in the web interface.**

Plan on thirty minutes.

## Before you start

You need the project `churn` and the local instance from the first part, as the first part left
them, and a terminal in the project's folder, `~/churn`. If you stopped the instance, start it
again as in the first part. At the end of the first part you paused the job `score_churn`. Leave
it paused. In this part you run every step by hand, so the
counts you see stay the ones shown here, and no scheduled run reads a pointer while you move it.

## A challenger, trained on its own

Version 1 is a straight line through three features: it weighs revenue, orders and plan price
each on its own. A **challenger** is a new version you want to judge before it decides anything.
This one also learns how the features combine: `PolynomialFeatures(degree=DEGREE)` adds their
squares and products up to the third degree before the regression. Replace
`assets/gold/churn_model.py` with:

<!-- source: docs/examples/predict-churn/challenger/assets/gold/churn_model.py -->
```python
import polars as pl
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import PolynomialFeatures, StandardScaler

import lakana
from lakana import asset

FEATURES = ["revenue_90d", "orders_90d", "plan_price"]
CLASS_WEIGHT = "balanced"
DEGREE = 3


@asset(
    inputs={
        "train": lakana.training_set(
            spine="gold.churn_spine",
            features=["gold.customer_activity", "gold.customer_plan"],
        )
    },
    output="model",
    keep_versions=5,
)
def churn_model(train: pl.DataFrame) -> lakana.Model:
    """Who is likely to place no order in the next 30 days."""
    held_out = pl.col("customer_id").str.ends_with("0")
    fit, holdout = train.filter(~held_out), train.filter(held_out)
    model = make_pipeline(
        StandardScaler(),
        PolynomialFeatures(degree=DEGREE),
        StandardScaler(),
        LogisticRegression(class_weight=CLASS_WEIGHT, max_iter=1000),
    )
    model.fit(fit.select(FEATURES).to_numpy(), fit["churned"].to_numpy())
    scores = model.predict_proba(holdout.select(FEATURES).to_numpy())[:, 1]
    lakana.log_metrics(lakana.evaluate(holdout["churned"], scores, task="classification"))
    params = {"class_weight": CLASS_WEIGHT, "degree": DEGREE}
    return lakana.Model(model, params=params, features=FEATURES)
```

`DEGREE` is recorded with the version's params, so a reader of the model sees how the two
versions differ. The second `StandardScaler()` puts the new columns, whose values range much wider
than the features', back on one scale, so the regression settles quickly and on the same answer
every time; `max_iter=1000` leaves it room. Commit, deploy and train, as in the first part. The model is trained on its own, never in
a run that scores with it:

<!-- source: docs/examples/predict-churn/run.sh#challenger -->
```bash
git commit -am "A challenger that also learns how the features combine"
lakana deploy --env dev
lakana run --env dev --select gold.churn_model
```

The run stores version 2. Its holdout metrics are on its record, beside version 1's.

## Score it in shadow

Logged metrics come from each version's own training run. To judge two versions fairly, score
both on the same customers in the same run, and compare their scores with what really happened.

Name both versions with pointers. Change the `dev` section of `lakana.yaml`, so that it reads:

<!-- source: docs/examples/predict-churn/challenger/pointers.yaml -->
```yaml
environments:
  prod:
    secrets_scan: block
  dev:
    models:
      pointers:
        gold.churn_model: {champion: 1, challenger: 2}
```

You need rows whose outcome you know, and that neither version trained on. The model holds back
the customers whose id ends in 0. Create `assets/gold/churn_holdout.sql` with those customers on 1
March 2026, and whether each churned:

<!-- source: docs/examples/predict-churn/challenger/assets/gold/churn_holdout.sql -->
```sql
/* lakana
description: The customers the churn model never learned from, on 1 March 2026, and whether each churned.
kind: fact
grain: One row per customer and moment.
key: [customer_id, as_of]
time: as_of
columns:
  churned: Whether the customer placed no order in the 30 days from `as_of`; the label.
*/
SELECT customer_id, as_of, churned
FROM gold.churn_spine
WHERE customer_id LIKE '%0' AND as_of = DATE '2026-03-01'
```

Create `assets/gold/churn_holdout_scores.py`. It acts on `champion` and scores `challenger` in
**shadow**: Lakana calls the function once per pointer, each time with that pointer's version, and
writes the rows of both calls to one table. The column `act` is true only on the champion's rows,
so anything downstream that acts on scores reads `WHERE act` and never acts on the challenger:

<!-- source: docs/examples/predict-churn/challenger/assets/gold/churn_holdout_scores.py -->
```python
import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "model": lakana.model_input("gold.churn_model", act="champion", shadow=["challenger"]),
        "rows": lakana.scoring_set(spine="gold.churn_holdout", model="model", time="as_of"),
    },
    predictions=lakana.prediction_columns(),
)
def churn_holdout_scores(model: lakana.Model, rows: pl.DataFrame) -> pl.DataFrame:
    """Each held-out customer's churn score, by the champion and by the challenger in shadow."""
    x = rows.select(model.feature_names).to_numpy()
    return rows.select("customer_id", "as_of", "churned").with_columns(
        churn_score=pl.Series(model.model.predict_proba(x)[:, 1])
    )
```

Create `assets/gold/churn_comparison.py`. `lakana.compare` computes the same metrics as the
training run did, for each version and pointer, on these rows:

<!-- source: docs/examples/predict-churn/challenger/assets/gold/churn_comparison.py -->
```python
import polars as pl

import lakana
from lakana import asset


@asset(inputs={"scores": "gold.churn_holdout_scores"})
def churn_comparison(scores: pl.DataFrame) -> pl.DataFrame:
    """The champion's and the challenger's metrics on the same held-out customers."""
    return lakana.compare(
        scores,
        label="churned",
        prediction="churn_score",
        by=["model_version", "model_pointer"],
        task="classification",
    )
```

Commit and deploy. The deploy checks that both versions exist in `dev` and says which pointer it
set:

<!-- source: docs/examples/predict-churn/run.sh#shadow -->
```bash
git add -A
git commit -m "Score the challenger in shadow on held-out customers, and compare"
lakana deploy --env dev
```

<!-- output: predict-churn#shadow -->
```text
[master ac275bc] Score the challenger in shadow on held-out customers, and compare
 4 files changed, 48 insertions(+), 1 deletion(-)
 create mode 100644 assets/gold/churn_comparison.py
 create mode 100644 assets/gold/churn_holdout.sql
 create mode 100644 assets/gold/churn_holdout_scores.py
Queued deploy 5651c8fc-095c-4793-8525-9a58efc82efc
Deployed churn in dev at ac275bc239a1cf1358c2738184e6943c20cccfdd
┏━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ change ┃ table                     ┃
┡━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ added  │ gold.churn_comparison     │
│ added  │ gold.churn_holdout        │
│ added  │ gold.churn_holdout_scores │
└────────┴───────────────────────────┘
Checks:
  gold.churn_holdout: key_not_null (generated), key_unique (generated)
  gold.churn_spine: key_not_null (generated), key_unique (generated)
  gold.customer_activity: key_not_null (generated), key_unique (generated)
  gold.customer_plan: key_not_null (generated), key_unique (generated), surrogate_key_unique (generated)
  gold.dim_customer: key_not_null (generated), key_unique (generated), surrogate_key_unique (generated)
  gold.fact_orders: key_not_null (generated), key_unique (generated)
  silver.customers: key_not_null (generated), key_unique (generated)
Model pointers:
  gold.churn_model challenger: set to 2
Hint: run 'lakana run --env dev' to run what you just deployed.
```

Run the holdout, its scores and the comparison:

<!-- source: docs/examples/predict-churn/run.sh#shadow-run -->
```bash
lakana run --env dev --select gold.churn_holdout --select gold.churn_holdout_scores --select gold.churn_comparison
```

Each held-out customer now has a score from each version, and only the champion's are to be acted
on:

<!-- source: docs/examples/predict-churn/run.sh#shadow-rows -->
```bash
lakana sql "SELECT model_version, model_pointer, act, count(*) AS customers FROM gold.churn_holdout_scores GROUP BY ALL ORDER BY model_version"
```

<!-- output: predict-churn#shadow-rows -->
```text
┏━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━┓
┃ model_version ┃ model_pointer ┃ act   ┃ customers ┃
┡━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━┩
│ 1             │ champion      │ True  │ 200       │
│ 2             │ challenger    │ False │ 200       │
└───────────────┴───────────────┴───────┴───────────┘
2 rows
```

## Compare the two

The comparison table holds one row per version and metric, each computed on the same 200
customers. Its numbers differ from the metrics each version logged when it was trained (below):
those come from the training run's own held-out rows, the customers ending in 0 on both 1 February
and 1 March, 400 rows, while this table has only 1 March's 200:

<!-- source: docs/examples/predict-churn/run.sh#comparison -->
```bash
lakana sql "SELECT metric, round(max(value) FILTER (WHERE model_pointer = 'champion'), 3) AS champion, round(max(value) FILTER (WHERE model_pointer = 'challenger'), 3) AS challenger FROM gold.churn_comparison GROUP BY metric ORDER BY metric"
```

<!-- output: predict-churn#comparison -->
```text
┏━━━━━━━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━━┓
┃ metric        ┃ champion ┃ challenger ┃
┡━━━━━━━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━━┩
│ accuracy      │ 0.635    │ 0.64       │
│ auc           │ 0.662    │ 0.706      │
│ brier         │ 0.233    │ 0.215      │
│ f1            │ 0.497    │ 0.544      │
│ log_loss      │ 0.661    │ 0.624      │
│ positive_rate │ 0.42     │ 0.485      │
│ precision     │ 0.429    │ 0.443      │
│ recall        │ 0.59     │ 0.705      │
└───────────────┴──────────┴────────────┘
8 rows
```

`lakana model compare` puts the versions side by side on the metrics their training runs logged,
champion and challenger by default. Below, it lists the comparison tables it finds
downstream of the model, each with the command that shows its rows:

<!-- source: docs/examples/predict-churn/run.sh#compare -->
```bash
lakana model compare gold.churn_model --env dev
```

<!-- output: predict-churn#compare -->
```text
┏━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ metric        ┃ version 1 (champion) ┃ version 2 (challenger) ┃
┡━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━┩
│ accuracy      │ 0.6575               │ 0.6575                 │
│ auc           │ 0.676279             │ 0.713789               │
│ brier         │ 0.229082             │ 0.211634               │
│ f1            │ 0.519298             │ 0.553746               │
│ log_loss      │ 0.653618             │ 0.615694               │
│ positive_rate │ 0.405                │ 0.46                   │
│ precision     │ 0.45679              │ 0.461957               │
│ recall        │ 0.601626             │ 0.691057               │
└───────────────┴──────────────────────┴────────────────────────┘
Outcome comparisons:
  gold.churn_comparison  metrics by model_version, model_pointer
    lakana table preview gold.churn_comparison --env dev
```

Your metrics may differ in the last digits. Ana, the analyst from the first part, may read the
scores and not the model, so this command refuses her as `lakana model show` did, with the same
words as for a model that does not exist.

## Promote it

Lakana gives the comparison; the decision is yours. Here the challenger scores churners better on
every measure that does not depend on a cut-off: it ranks them higher (`auc`), and its
probabilities are closer to what happened (`brier` and `log_loss` are lower). Keep in mind that 200
customers is a small sample for a gap of a few hundredths; with your own data, compare on more. To promote version 2, change the pointer line in
`lakana.yaml` to `gold.churn_model: {champion: 2}`. Commit and deploy:

<!-- source: docs/examples/predict-churn/run.sh#promote -->
```bash
git commit -am "Promote version 2 of the churn model to champion"
lakana deploy --env dev
```

<!-- output: predict-churn#promote -->
```text
[master 56e661a] Promote version 2 of the churn model to champion
 1 file changed, 1 insertion(+), 1 deletion(-)
Queued deploy 05f107af-f0c6-4339-9258-47ef67a2f418
Deployed churn in dev at 56e661a0054463b3f615a38760003980fea3a0aa
No changes to list. Most settings in lakana.yaml apply without being listed.
Checks:
  gold.churn_holdout: key_not_null (generated), key_unique (generated)
  gold.churn_spine: key_not_null (generated), key_unique (generated)
  gold.customer_activity: key_not_null (generated), key_unique (generated)
  gold.customer_plan: key_not_null (generated), key_unique (generated), surrogate_key_unique (generated)
  gold.dim_customer: key_not_null (generated), key_unique (generated), surrogate_key_unique (generated)
  gold.fact_orders: key_not_null (generated), key_unique (generated)
  silver.customers: key_not_null (generated), key_unique (generated)
Model pointers:
  gold.churn_model challenger: removed (was 2)
  gold.churn_model champion: 1 → 2
warning: gold.churn_holdout_scores: input `model` shadows pointer `challenger` of `gold.churn_model`, which dev does not set; its runs score without it until it is set.
Hint: run 'lakana run --env dev' to run what you just deployed.
```

Leaving out `challenger` removes it. `gold.churn_holdout_scores` still asks for a challenger to
score in shadow, so the deploy warns that its runs score with the champion alone until a new one
is set. Rolling back is `git revert` of the commit and a deploy. Every move of a pointer is kept,
with the commit that made it:

<!-- source: docs/examples/predict-churn/run.sh#history -->
```bash
lakana model pointer history gold.churn_model champion --env dev
```

<!-- output: predict-churn#history -->
```text
┏━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━┳━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━┓
┃ at                   ┃ change ┃ from ┃ to ┃ commit_sha                               ┃ deployed_by ┃
┡━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━╇━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━┩
│ 2026-12-12T13:07:17Z │ moved  │ 1    │ 2  │ 56e661a0054463b3f615a38760003980fea3a0aa │ admin       │
│ 2026-12-12T13:04:52Z │ set    │      │ 1  │ 100ef93475ddb23a3474c80df0f8410cafd20442 │ admin       │
└──────────────────────┴────────┴──────┴────┴──────────────────────────────────────────┴─────────────┘
```

## Watch for drift

A model learns what its training data held. When the rows it scores stop looking like that data,
its scores may no longer mean what they did, and nothing fails to tell you. This is **drift**.
When a version is stored, Lakana keeps a **profile** of its training data: for each feature, what
its values were. See version 2's:

<!-- source: docs/examples/predict-churn/run.sh#profile -->
```bash
lakana model profile show gold.churn_model --env dev
```

<!-- output: predict-churn#profile -->
```text
Version 2, profiled 2026-12-12 13:06 UTC.
Training set train: 4000 rows, every row read.
┏━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━┳━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ column      ┃ kind   ┃ rows ┃ nulls ┃ values                     ┃
┡━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━╇━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ revenue_90d │ number │ 4000 │ 0.0 % │ median 126, p10–p90 23–225 │
│ orders_90d  │ number │ 4000 │ 0.0 % │ median 2, p10–p90 1–3      │
│ plan_price  │ number │ 4000 │ 0.0 % │ median 20, p10–p90 10–40   │
└─────────────┴────────┴──────┴───────┴────────────────────────────┘
```

After every scoring run, Lakana compares the features it scored with that profile. You need to
set nothing for it. To see it raise an alert, change the data: suppose the shop's export starts
sending amounts in cents, a hundred times the values the model learned from, without telling
anyone. Change the `amount` line of `assets/silver/orders.sql`, so that the file reads (its
description still says euros, as nobody updated it):

<!-- source: docs/examples/predict-churn/drift/assets/silver/orders.sql -->
```sql
/* lakana
description: The shop's orders from November 2025 to March 2026; generated for the tutorial.
columns:
  ordered_at: The day the order was placed.
  amount: What the customer paid, in euros.
*/
SELECT
  n * 10 + slot AS order_id,
  'C-' || lpad(CAST(n AS VARCHAR), 4, '0') AS customer_id,
  DATE '2025-11-01' + CAST((n * 37 + slot * 29) % 151 AS INTEGER) AS ordered_at,
  CAST((20 + (n * 13 + slot * 7) % 80) * 100 AS DECIMAL(10, 2)) AS amount
FROM range(1, 2001) AS customers(n), range(0, 5) AS slots(slot)
WHERE slot <= (n + 3) % 7
```

Commit, deploy, and run what the job would run: the orders, the features built from them, and the
scores:

<!-- source: docs/examples/predict-churn/run.sh#shift -->
```bash
git commit -am "Orders: amounts in cents"
lakana deploy --env dev
lakana run --env dev --select silver.orders --select gold.fact_orders --select gold.customer_activity --select gold.churn_scores
```

The run succeeds and the scores are written: drift never stops a run. But `revenue_90d` moved, and
Lakana raised an alert:

<!-- source: docs/examples/predict-churn/run.sh#drift -->
```bash
lakana model drift list gold.churn_model --env dev --state fired --kind feature
```

<!-- output: predict-churn#drift -->
```text
┏━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━━━━┳━━━━━━━━━┳━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ state ┃ version ┃ pointer  ┃ kind    ┃ column      ┃ segment ┃ value    ┃ alert                                                      ┃
┡━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━━━━╇━━━━━━━━━╇━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ fired │ 2       │ champion │ feature │ revenue_90d │         │ PSI 7.22 │ gold.churn_model version 2 (champion): feature revenue_90d │
│       │         │          │         │             │         │          │ drifted from its training data: median 12,650, at training │
│       │         │          │         │             │         │          │ 126; middle 80 % 2,290–23,100, at training 23–225 (PSI     │
│       │         │          │         │             │         │          │ 7.22, alerts from 0.20; run                                │
│       │         │          │         │             │         │          │ ab1d39e2-22b5-478f-9022-8af4e0c9500e, 12 Dec 13:07 UTC);   │
│       │         │          │         │             │         │          │ check what fills revenue_90d upstream, or train a new      │
│       │         │          │         │             │         │          │ version on recent data and move the pointer to it          │
└───────┴─────────┴──────────┴─────────┴─────────────┴─────────┴──────────┴────────────────────────────────────────────────────────────┘
```

The alert names the version and its pointer, the feature, its usual values and its new ones, the
measure (the population stability index, PSI, which alerts from 0.2), the run, and what to do
next. `orders_90d` and `plan_price` did not move, and `--state fired` leaves them out. The
version's `drift` line in `lakana model version show` now says `fired`. A job that runs the
scoring asset and has `notify:` settings sends the same alert as a message, as `score_churn`
would once you give it some ([Drift](../reference/models.md#drift)).

Put the data back. Revert the commit, deploy, and run the same assets again. The next scoring run
finds the features as they were, and the version's `drift` line says `ok` again:

<!-- source: docs/examples/predict-churn/run.sh#restore -->
```bash
git revert --no-edit HEAD
lakana deploy --env dev
lakana run --env dev --select silver.orders --select gold.fact_orders --select gold.customer_activity --select gold.churn_scores
```

## An A/B test

Shadow scoring judges a challenger on the same rows. An **A/B test** judges what acting on it
does. A share of the customers is acted on with the challenger's scores, the rest with the
champion's, and when the outcomes are in, you compare the groups. Each customer's group comes
from a hash of their key, so a customer stays in their group on every run.

Train a new challenger first. In `assets/gold/churn_model.py`, change `DEGREE = 3` to
`DEGREE = 4`, then commit, deploy and train. The run stores version 3:

<!-- source: docs/examples/predict-churn/run.sh#ab-challenger -->
```bash
git commit -am "A new challenger, with one degree more"
lakana deploy --env dev
lakana run --env dev --select gold.churn_model
```

On the holdout, versions 2 and 3 rank customers about equally well: their `auc` and `brier`
barely differ. They differ in how many customers they flag. Version 3 flags more of them, so its
`recall` is higher at about the same `precision`; `lakana model compare` at the end of this
section shows the numbers. Whether a retention offer to the customers each one picks keeps more
of them is what the test answers. **Acting** on a score means using it to decide
something: in a real shop, a step after the scores reads `gold.churn_offer_scores WHERE act` and
sends the offer to the customers with the highest scores, so each group's offers follow its own
version. In this tutorial nothing sends an offer, so the scores cannot change what the customers
do; the test still shows every step. Name version 3 as the challenger again, and
put the test beside the pointers. Change the `models` section of the `dev` environment in
`lakana.yaml`, so that it reads:

<!-- source: docs/examples/predict-churn/ab/models.yaml -->
```yaml
    models:
      pointers:
        gold.churn_model: {champion: 2, challenger: 3}
      ab_tests:
        gold.churn_model: {name: retention_april, split: {challenger: 10%}}
```

`retention_april` acts on `challenger` for 10 % of the customers. The test needs a scoring asset
that takes part. Create `assets/gold/offer_customers.sql`, the customers of April's retention
offer on the day it goes out:

<!-- source: docs/examples/predict-churn/ab/assets/gold/offer_customers.sql -->
```sql
/* lakana
description: The customers of April's retention offer, on the day the offer goes out.
kind: fact
grain: One row per customer and offer day.
key: [customer_id, as_of]
time: as_of
*/
SELECT customer_id, DATE '2026-04-01' AS as_of
FROM silver.customers
```

Create `assets/gold/churn_offer_scores.py`. `split=["customer_id"]` names the column that keys a
customer, so the asset takes part in the test. Both versions score every customer; `act` is true
on the rows of the customer's group, and the columns `ab_test` and `ab_group` say which test and
group each row belongs to. `write="append"` keeps the rows of every run:

<!-- source: docs/examples/predict-churn/ab/assets/gold/churn_offer_scores.py -->
```python
import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "model": lakana.model_input(
            "gold.churn_model", act="champion", shadow=["challenger"], split=["customer_id"]
        ),
        "rows": lakana.scoring_set(spine="gold.offer_customers", model="model", time="as_of"),
    },
    predictions=lakana.prediction_columns(),
    write="append",
    watermark="scored_at",
)
def churn_offer_scores(model: lakana.Model, rows: pl.DataFrame) -> pl.DataFrame:
    """Each customer's churn score for the retention offer, acted on by their A/B group."""
    x = rows.select(model.feature_names).to_numpy()
    return rows.select("customer_id", "as_of").with_columns(
        churn_score=pl.Series(model.model.predict_proba(x)[:, 1])
    )
```

The outcomes arrive later, as any data does: they are pulled in like the orders, not pushed by
the model. Here the billing system's cancellations land in bronze, are typed in silver, and
become a fact in gold. Create the three files:

<!-- source: docs/examples/predict-churn/ab/assets/bronze/cancellations.sql -->
```sql
/* lakana
description: The subscriptions cancelled in April 2026, as the billing system sends them; generated for the tutorial.
columns:
  customer_id: The customer who cancelled.
  cancelled_at: When they cancelled, as text.
*/
SELECT
  'C-' || lpad(CAST(n AS VARCHAR), 4, '0') AS customer_id,
  CAST(TIMESTAMP '2026-04-02 09:00:00' + INTERVAL (n % 28) DAY AS VARCHAR) AS cancelled_at
FROM range(1, 2001) AS customers(n)
WHERE n * 37 % 100 < 30
```

<!-- source: docs/examples/predict-churn/ab/assets/silver/cancellations.sql -->
```sql
/* lakana
description: Each cancelled subscription, typed.
kind: fact
grain: One row per customer and cancellation.
key: [customer_id, cancelled_at]
time: cancelled_at
*/
SELECT customer_id, CAST(cancelled_at AS TIMESTAMP) AS cancelled_at
FROM bronze.cancellations
```

<!-- source: docs/examples/predict-churn/ab/assets/gold/fact_churn_outcome.sql -->
```sql
/* lakana
description: Each customer who cancelled, and when; a customer who stayed has no row.
kind: fact
grain: One row per customer and cancellation.
key: [customer_id, happened_at]
time: happened_at
columns:
  churned: Always true, as only a customer who cancelled has a row.
*/
SELECT customer_id, cancelled_at AS happened_at, true AS churned
FROM silver.cancellations
```

A customer who stayed has no row in `gold.fact_churn_outcome`. Last, create
`assets/gold/churn_ab_result.py`. `lakana.outcome_set` joins each score to the customer's outcome
in the 30 days after the offer. Outcomes here land at once, so `settle="0d"`; a row whose 30 days
have not passed would be `open`, counted and not compared. A customer with no outcome in the 30
days did not churn. `lakana.compare_groups` then compares the groups, counting each customer once:

<!-- source: docs/examples/predict-churn/ab/assets/gold/churn_ab_result.py -->
```python
import polars as pl

import lakana
from lakana import asset


@asset(
    inputs={
        "rows": lakana.outcome_set(
            spine="gold.churn_offer_scores",
            outcome="gold.fact_churn_outcome",
            within="30d",
            settle="0d",
            columns=["churned"],
            time="as_of",
        ),
    },
)
def churn_ab_result(rows: pl.DataFrame) -> pl.DataFrame:
    """The churn rate of each group of A/B test retention_april, and the challenger's difference."""
    acted = rows.filter(pl.col("act") & (pl.col("ab_test") == "retention_april"))
    return lakana.compare_groups(
        acted, outcome="outcome_churned", kind="proportion", unit="customer_id"
    )
```

Commit and deploy. The deploy sets the pointer, starts the test and says how many customers move.
It warns about `gold.churn_scores` and `gold.churn_holdout_scores`, which act on the champion
without `split=`: they take no part in the test and score as they did.

<!-- source: docs/examples/predict-churn/run.sh#ab-start -->
```bash
git add -A
git commit -m "Start A/B test retention_april: the challenger acts for 10% of customers"
lakana deploy --env dev
```

<!-- output: predict-churn#ab-start -->
```text
[master 8483c96] Start A/B test retention_april: the challenger acts for 10% of customers
 7 files changed, 90 insertions(+), 1 deletion(-)
 create mode 100644 assets/bronze/cancellations.sql
 create mode 100644 assets/gold/churn_ab_result.py
 create mode 100644 assets/gold/churn_offer_scores.py
 create mode 100644 assets/gold/fact_churn_outcome.sql
 create mode 100644 assets/gold/offer_customers.sql
 create mode 100644 assets/silver/cancellations.sql
Queued deploy 5cc77415-6593-4813-a2c0-9e52dc3a12ae
Deployed churn in dev at 8483c96e5d79eccf86ee39ab67dea0d6563bc993
┏━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ change ┃ table                   ┃
┡━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━━┩
│ added  │ bronze.cancellations    │
│ added  │ gold.churn_ab_result    │
│ added  │ gold.churn_offer_scores │
│ added  │ gold.fact_churn_outcome │
│ added  │ gold.offer_customers    │
│ added  │ silver.cancellations    │
└────────┴─────────────────────────┘
Checks:
  gold.churn_holdout: key_not_null (generated), key_unique (generated)
  gold.churn_spine: key_not_null (generated), key_unique (generated)
  gold.customer_activity: key_not_null (generated), key_unique (generated)
  gold.customer_plan: key_not_null (generated), key_unique (generated), surrogate_key_unique (generated)
  gold.dim_customer: key_not_null (generated), key_unique (generated), surrogate_key_unique (generated)
  gold.fact_churn_outcome: key_not_null (generated), key_unique (generated)
  gold.fact_orders: key_not_null (generated), key_unique (generated)
  gold.offer_customers: key_not_null (generated), key_unique (generated)
  silver.cancellations: key_not_null (generated), key_unique (generated)
  silver.customers: key_not_null (generated), key_unique (generated)
Model pointers:
  gold.churn_model challenger: set to 3
A/B tests:
  A/B test `retention_april` of `gold.churn_model` starts: challenger 10%; about 10% of entities move from the act pointer to challenger.
warning: gold.churn_holdout_scores: input `model` acts on `champion` of `gold.churn_model`, where dev runs A/B test `retention_april`; add split=[<key columns>] to take part.
warning: gold.churn_scores: input `model` acts on `champion` of `gold.churn_model`, where dev runs A/B test `retention_april`; add split=[<key columns>] to take part.
Hint: run 'lakana run --env dev' to run what you just deployed.
```

Run the outcomes, the offer's scores and the result, and the holdout comparison with them:

<!-- source: docs/examples/predict-churn/run.sh#ab-run -->
```bash
lakana run --env dev --select '*cancellations' --select gold.fact_churn_outcome --select gold.offer_customers --select gold.churn_offer_scores --select gold.churn_ab_result --select gold.churn_holdout_scores --select gold.churn_comparison
```

Each customer has a score from each version, and is acted on with the version of their group:

<!-- source: docs/examples/predict-churn/run.sh#ab-rows -->
```bash
lakana sql "SELECT ab_group, model_pointer, act, count(*) AS customers FROM gold.churn_offer_scores GROUP BY ALL ORDER BY ALL"
```

<!-- output: predict-churn#ab-rows -->
```text
┏━━━━━━━━━━━━┳━━━━━━━━━━━━━━━┳━━━━━━━┳━━━━━━━━━━━┓
┃ ab_group   ┃ model_pointer ┃ act   ┃ customers ┃
┡━━━━━━━━━━━━╇━━━━━━━━━━━━━━━╇━━━━━━━╇━━━━━━━━━━━┩
│ challenger │ challenger    │ True  │ 193       │
│ challenger │ champion      │ False │ 193       │
│ champion   │ challenger    │ False │ 1807      │
│ champion   │ champion      │ True  │ 1807      │
└────────────┴───────────────┴───────┴───────────┘
4 rows
```

The result has a row per group: how many customers it compared, how many still wait for their
outcome (`open`), the churn rate and, for the challenger, the difference from the champion with
its 95 % interval. `state` is `ok` when a group has enough customers for an interval (`too_few`
when it has fewer than 30, or fewer than 5 of either outcome); it says nothing about which version
is better:

<!-- source: docs/examples/predict-churn/run.sh#ab-result -->
```bash
lakana sql "SELECT ab_group, rows, open, round(value, 3) AS churn_rate, round(difference, 3) AS difference, round(lower, 3) AS lower, round(upper, 3) AS upper, state FROM gold.churn_ab_result"
```

<!-- output: predict-churn#ab-result -->
```text
┏━━━━━━━━━━━━┳━━━━━━┳━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━┳━━━━━━━┓
┃ ab_group   ┃ rows ┃ open ┃ churn_rate ┃ difference ┃ lower  ┃ upper ┃ state ┃
┡━━━━━━━━━━━━╇━━━━━━╇━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━╇━━━━━━━┩
│ champion   │ 1807 │ 0    │ 0.297      │            │        │       │ ok    │
│ challenger │ 193  │ 0    │ 0.326      │ 0.029      │ -0.037 │ 0.101 │ ok    │
└────────────┴──────┴──────┴────────────┴────────────┴────────┴───────┴───────┘
2 rows
```

The interval holds zero, and that is all it says: the data are consistent with a change in the
churn rate anywhere from about 4 points lower to 10 points higher, no change included. With 193
customers in the challenger's group, this test cannot tell such a change from none; a narrower interval needs more customers or a
longer test. (The tutorial's outcomes do not depend on the group, so acting on the challenger
cannot change them.) `compare_groups` gives intervals, not a verdict: decide how long a test runs
before it starts.

`lakana model compare` now lists both kinds of evaluation: the holdout comparison of champion and
challenger, and the A/B test's groups:

<!-- source: docs/examples/predict-churn/run.sh#ab-compare -->
```bash
lakana model compare gold.churn_model --env dev
```

<!-- output: predict-churn#ab-compare -->
```text
┏━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━━━┓
┃ metric        ┃ version 2 (champion) ┃ version 3 (challenger) ┃
┡━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━━━┩
│ accuracy      │ 0.6575               │ 0.6525                 │
│ auc           │ 0.713789             │ 0.716841               │
│ brier         │ 0.211634             │ 0.211339               │
│ f1            │ 0.553746             │ 0.582583               │
│ log_loss      │ 0.615694             │ 0.612252               │
│ positive_rate │ 0.46                 │ 0.525                  │
│ precision     │ 0.461957             │ 0.461905               │
│ recall        │ 0.691057             │ 0.788618               │
└───────────────┴──────────────────────┴────────────────────────┘
Outcome comparisons:
  gold.churn_ab_result  groups by ab_group
    lakana table preview gold.churn_ab_result --env dev
  gold.churn_comparison  metrics by model_version, model_pointer
    lakana table preview gold.churn_comparison --env dev
```

**End the test**: delete the two `ab_tests` lines from `lakana.yaml`, commit and deploy. The rows
and the test's history stay, and the next runs act on the champion for everyone:

<!-- source: docs/examples/predict-churn/run.sh#ab-end -->
```bash
git commit -am "End A/B test retention_april"
lakana deploy --env dev
lakana model ab-test list gold.churn_model --env dev --status ended
```

<!-- output: predict-churn#ab-end -->
```text
[master c30495d] End A/B test retention_april
 1 file changed, 2 deletions(-)
Queued deploy e9194512-cbc1-443a-942b-b2af021af7e6
Deployed churn in dev at c30495dabe610ef4d34030b2d611ac32d2f7e9f5
No changes to list. Most settings in lakana.yaml apply without being listed.
Checks:
  gold.churn_holdout: key_not_null (generated), key_unique (generated)
  gold.churn_spine: key_not_null (generated), key_unique (generated)
  gold.customer_activity: key_not_null (generated), key_unique (generated)
  gold.customer_plan: key_not_null (generated), key_unique (generated), surrogate_key_unique (generated)
  gold.dim_customer: key_not_null (generated), key_unique (generated), surrogate_key_unique (generated)
  gold.fact_churn_outcome: key_not_null (generated), key_unique (generated)
  gold.fact_orders: key_not_null (generated), key_unique (generated)
  gold.offer_customers: key_not_null (generated), key_unique (generated)
  silver.cancellations: key_not_null (generated), key_unique (generated)
  silver.customers: key_not_null (generated), key_unique (generated)
A/B tests:
  A/B test `retention_april` of `gold.churn_model` ends: challenger 10%; about 10% of entities move from challenger back to the act pointer.
Hint: run 'lakana run --env dev' to run what you just deployed.
┏━━━━━━━━━━━━━━━━━┳━━━━━━━━┳━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━┳━━━━━━━━━━━━━━━━━━━━━━┓
┃ name            ┃ status ┃ arms           ┃ started_at           ┃ ended_at             ┃
┡━━━━━━━━━━━━━━━━━╇━━━━━━━━╇━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━╇━━━━━━━━━━━━━━━━━━━━━━┩
│ retention_april │ ended  │ challenger 10% │ 2026-12-12T13:08:03Z │ 2026-12-12T13:08:41Z │
└─────────────────┴────────┴────────────────┴──────────────────────┴──────────────────────┘
Not shown: started_by, started_commit. Use --output json to see them.
```

## In the web interface

Everything above is also in the web interface, which shows and does not change: training,
pointers and tests change through the project's git repository. Open the address the instance
printed when it started, and choose **Models** in the sidebar, then the environment `dev`.

- The list shows `gold.churn_model` with its **Champion** (2) and **Challenger** (3), its
  **Drift**, its versions and when it was last trained.
- Choose `gold.churn_model`. Its **Overview** shows where each pointer stands; **History** next to
  `champion` lists the moves from 1 to 2. **Versions** lists versions 1 to 3 with their metrics,
  and **A/B tests** lists `retention_april`, ended.
- Choose version 2 on **Versions**. **Training data** shows its features, its training set and
  the profile you saw above. **Lineage** shows the tables it was trained on, at their snapshots,
  and under **Scored by** the scoring runs that judged its drift. **Drift** shows how its newest
  scoring run compared each feature; choose `revenue_90d` for its results, the alert among them.
- On **Versions**, choose **Compare**. The page puts Champion and Challenger side by side on their
  metrics and params, and **On outcomes** lists `gold.churn_comparison` and
  `gold.churn_ab_result`; **Show** reads their rows.

[Look at a model in the web interface](../how-to/look-at-a-model.md) describes each page.

## What you built

You judged a challenger in shadow on customers neither version trained on, compared it with the
champion on the same rows, and promoted it with a commit. You changed the data under the model and
read the drift alert that named the feature, its usual and new values and the next step. You ran
an A/B test whose outcomes arrived through bronze, silver and gold like any data, and compared
the groups with an interval. Every step was a commit, a deploy or a run, so each one is recorded
with who made it.

## Stop the instance

Go to the terminal where the instance runs and press Ctrl-C. Your tables and your model stay where
they are, and starting the instance again as in the first part brings them back. Delete the
folder `~/churn` when you no longer need it.

## Where next

- [Train a model and score with its features](../how-to/train-and-score-a-model.md) does the same
  steps for models from LightGBM and XGBoost, and for a scikit-learn pipeline with a transformer of
  your own.
- [Models](../reference/models.md) lists every rule of pointers, shadow scoring, drift and A/B
  tests, and every command.
- [Look at a model in the web interface](../how-to/look-at-a-model.md) shows each page of the
  Models area.
