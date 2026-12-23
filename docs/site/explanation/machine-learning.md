# Machine learning in Lakana

After reading this page you can say why Lakana's machine learning is built from tables, assets and
git, and what that means for your team: where features live, what a model version is, how a model
is promoted, which files are safe to load, who sees what a model learned, and what is not there. It
explains choices. The steps are in the two tutorials, [Train a model and score with
it](../tutorials/train-a-model.md) and [Compare, test and watch a
model](../tutorials/compare-test-and-watch-a-model.md). The facts and the limits are in
[Models](../reference/models.md) and [Feature tables](../reference/features.md).

## One workflow, not a collection of tools

Lakana's machine learning is one path: **features, a training set, a model, scores in gold**, and
then compare, test and watch the model while it scores. Each step is something Lakana already has:
an asset in git, a table, a run, a deploy, a grant. A data scientist who knows SQL, Polars and
scikit-learn needs no tracking server, no model store and no deploy plumbing of their own. The same
code runs by hand against `dev` and on a schedule in `prod`.

The price is that Lakana does one way of each thing. It does not wrap every library or every kind
of model, and some things a larger ML platform has are not there (see the end of this page).

## Features are tables, not a registry

A feature table is an ordinary SQL or Python asset in gold, declared `kind: feature`, with the
entity it describes as its key and a time from when each value holds: an event time, or the
validity columns of a `history` table. It reads silver and gold like any gold asset, never bronze.
So a feature has what every table has: lineage, grants, column masks, checks, health and drift (a
warning when a column's values move away from their usual ones).

A training set joins a spine (the entities, a time and the label) to feature tables **as of** each
row's time, so no row sees a value from after its time. A scoring set uses the same join with the
features of the model version it loads, so a model scores with exactly what it learned from.

A feature store in the style of Feast, an open-source feature store, has its own objects: named
features, entities and feature views. Lakana does not, because the declared data model already says
what a table is about, what its key is and where it comes from. A second catalog of the same facts
would double the work and could disagree with the first. What a registry gives on top, the same
values at training time and in a live request, needs an online store, and Lakana has none (see
below).

## The registry is the artifact store

A model is an [artifact](artifacts.md) whose versions carry a record: the training sets and the
snapshots they read, the features with their types, the run, the commit, the params and the
metrics. There is no separate registry service and no third-party tracking server. A model has a
catalog name like a table, its versions are numbered, and the same grants decide who reads it.

Experiment tracking is tables too. Each version's params and metrics are rows of two tables beside
the model, so comparing runs is a SQL query, `lakana model compare` puts versions side by side, and
`lakana.evaluate` and `lakana.compare` write the comparisons your team wants into tables of its
own. Every number is governed, audited and traced like any other row.

## Promotion promotes code, not files

A model is trained in each environment by the code deployed there. Version 7 in `dev` and version 3
in `prod` are different files, trained on each environment's own data. Nothing copies a model file
from one environment to the next.

Which version scores is a **pointer** such as `champion` or `challenger`, set per environment in
the project's `lakana.yaml`. Promoting a challenger is a commit that moves the pointer, reviewed
like any change, and a deploy. Rolling back is a revert and a deploy. The deploy refuses a pointer
that names a version the environment does not have.

Train on its own, by hand or on a schedule, not in the job that scores, as the tutorial does. Then
a scoring run that reads a pointer scores the version the pointer names, never one that its own job
has just trained.

This is slower than "push the model file to production". It is meant to be: every model that scores
in `prod` was trained by code deployed to `prod`, on `prod`'s data, and git and the deploys say who
moved which pointer when.

## Safe formats by default, pickle by choice

Loading a pickle runs whatever the file holds (see [A pickled model is
code](artifacts.md#a-pickled-model-is-code)). So Lakana stores a model in a format whose reader
builds it from data: skops for scikit-learn (a format made to store scikit-learn models without
pickle), which loads only the types it knows and those a project trusts by name; skops again for
statsforecast and sktime, with the past values a forecaster keeps stored beside it as Arrow;
LightGBM's text format; XGBoost's JSON. [Forecast with
statsforecast](../how-to/forecast-with-statsforecast.md) shows such a forecaster from training to table.

Pickle stays possible, because some libraries have nothing else, but only when the asset asks for
it. Such a version is marked as running code when it is loaded, wherever it is shown, and storing
it is audited. The project that loads it must also name the model in its own `lakana.yaml`. A
producer that switches to pickle never runs code in a project that did not agree to it.

## One prediction table, with the rows to act on

A scoring asset writes one table of predictions in gold. With prediction columns, each row says
which version scored it, by which pointer, when, in which group of an A/B test (the share of
entities acted on with one version), and whether it is the row to act on. The rows of the pointer
the asset acts on, usually `champion`, are to act on; a challenger scored **in shadow** (on the
same rows in the same run, but not acted on) writes rows beside them that are not.

So everything downstream reads one table with one filter (`WHERE act`), and a comparison of
champion and challenger is a query over rows scored in the same run on the same entities. An A/B
test changes which version's rows are acted on for a share of the entities, and nothing else
downstream has to change. Outcomes come back through ordinary ingestion into gold and are joined to
the predictions that came before them.

## Who sees what a model learned

A model holds what it learned from its training data, and Lakana cannot hide rows or mask columns
inside a file. So whoever may read a model can learn about its training data, even rows a policy
hides from them in the table. Grant read on a model as carefully as on its training tables.

The same rule decides who sees a model's profile (a summary of the values of each feature) and its
drift (how far the data it scores, or its predictions, moved from what it learned). A version's
training profile is frozen when it is trained and kept with the version, and anyone who may read
the model sees it. A feature from a table that a row filter or a column mask restricted for the
training run is profiled only as counts and nulls, never as values. A table's own profiles, outside
any model, follow the table's read rules, with masks and row filters applied. And a model never
names a table to a reader who may not read that table.

## What is not there, and why

- **Autolog.** Some tools record a training run on their own by hooking a library's training call,
  such as scikit-learn's `fit()`. Lakana does not. Tracking is explicit (`lakana.Model`,
  `lakana.log_metrics`, `lakana.log_params`): a few lines more, but they do not break when a
  library changes its internals. Autolog could come later, on top of the same calls.
- **An online feature store.** Features are read in batches. A store that returns the current value
  for a key within milliseconds is only needed to score during a live request.
- **Model serving.** Lakana scores in batches into tables. Whether and how it serves models over a
  network is discussed after v1.0.0 (#24); see the [roadmap](roadmap.md).
- **A third-party tracking server.** Lakana does not embed or bundle one.

The [scope page](scope.md) says what is in and out of scope as a whole, and the
[roadmap](roadmap.md) what is still to come for machine learning before v1.0.0.
