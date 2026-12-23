# Look at a model in the web interface

After this guide you can find a model in the web interface, see which of its versions are
Champion and Challenger, what a version was trained on and what scored it, whether a scored
version needs a look for drift, how an A/B test splits the scoring, and how versions compare on
their metrics and on outcomes. You need read permission
(`READ_TABLE`) on the model and permission to read its environment. The Models area only shows;
training, pointers and tests change through the project's Git repository (see
[Train a model and score with its features](train-and-score-a-model.md)). The tutorial
[Compare, test and watch a model](../tutorials/compare-test-and-watch-a-model.md) builds a model
with every page below filled in.

A **model** is an artifact whose versions a training run stored with what they were trained on.
The **pointers**, such as `champion` and `challenger`, name the version each scoring asset uses.
More in [Models](../reference/models.md).

## 1. Open the Models area

Choose **Models** in the sidebar. The area lists the models of one environment; if you have not
chosen one yet, it asks you to choose. Each row shows:

- the model's name, as `namespace.name`;
- the version each of **Champion** and **Challenger** names, or **None**;
- **Drift**: **Needs a look** when the newest scoring run of a version a pointer names found
  columns that moved, **Steady** when it found none, and **No results yet** when no scoring run has
  judged one;
- how many versions the model has had, the newest version's format and when it was last trained.

A format that runs code when it is loaded, such as `pickle`, is marked **Runs code when loaded**.
Type in **Find a model by name** to keep only the models whose name holds the text, and choose a
namespace to see one. A model you may not read is not listed, and a search finds nothing more.

## 2. Open a model

Choose the model's name. Its page has three tabs:

- **Overview**: where each pointer stands, when it was set, by whom and from which commit;
  **History** next to a pointer lists every move of it. Below are the running A/B test, if there
  is one, the drift of the versions the pointers name, and the model's facts: its current version,
  its newest format and when it was last trained.
- **Versions**: every version, newest first, with its format, its pointers, its drift and its
  first metrics. A deleted version stays in the list, marked **Deleted**. Choose a number to open
  the version.
- **A/B tests**: every test of the model, running or ended, with each arm's share.

Files, access and deletion stay in the Catalog: the line under the model's name, above the tabs,
opens the model there. The other way round, the Overview of an artifact in the Catalog says when
the artifact is a model and links to its page in Models; that line needs read access to the
artifact's environment, as the list of models does.

## 3. Open a version

Choose a version's number on the **Versions** tab. A version stored in a format that runs code
when it is loaded says so above its tabs. The page has four tabs:

- **Overview**: the version's format, library, class, when and by whom it was trained, the run and
  commit that trained it, its pointers and its drift; where its params and metrics are kept, every
  metric and param it logged, and its files with the command that downloads them.
- **Training data**: its features and their types; each training set, with its spine, its time
  column and the feature tables it joined; each input with the snapshots it read; and the profile
  of the training data, a row per feature. **Show profile** next to a feature shows that
  feature's whole profile.
- **Lineage**: the tables it was trained on and the snapshot of each; what the model feeds, as the
  project declares it; and **Scored by**, the scoring runs of the last 30 days that judged its
  drift, a row per run and prediction table, with the pointer it scored through and how many
  columns needed a look. A scoring set with drift switched off is not listed. When the version
  has more drift results than one read holds, only the newest runs are listed, and a line says
  so; when the newest run alone has more, no run is listed and the line points to the
  **Drift** tab.
- **Drift**: how the newest scoring run compared each feature and prediction with the training
  data, a row per column, filtered by kind and state. A row that needs a look says what moved;
  choose a column's name for its results of the last 30 days.

A table you may not read is left out: a training set whose spine it is, a feature table and an
input that reads it are not listed, and a scoring run whose prediction table you may not read
says **No table you may read**. The profile and the drift of each feature come with the model,
so a reader of the model sees them for every feature.

## 4. Open an A/B test

Choose a test's name on the **A/B tests** tab, or in the A/B test panel of the Overview. Its page
shows the arms and their shares, when, at which commit and by whom it started, and three panels:

- **Group sizes**: how many entities and rows each arm had in the newest scoring run, per
  prediction table. A prediction table you may not read is left out, and a line says how many
  were;
- the test's changes, headed by their count (such as "2 changes"): each start, change of share
  and end, with the shares before and after;
- the sizes of every scoring run, newest first, headed by their count (such as "2 sizes").

Below the panels, a link opens the test's outcomes on the Compare page.

## 5. Compare versions

On the **Versions** tab, tick the box of each version to compare, 2 to 5 live versions, and
choose **Compare 2 versions** (the button counts the ticks). **Compare** with no box ticked
compares Champion with Challenger, or the newest two live versions when the model has no such
pair. The Compare page shows, a column per version:

- **Metrics**: every metric the versions' training runs logged, with **Not logged** where a version
  has none;
- **Params**: every param, and whether it **Differs** between the versions or is the **Same**.

The page's address names the versions (`…/compare?versions=3,5`), so it can be shared. A deleted
version cannot be compared; the page names it and sends you back to the Versions tab. The outcomes
below stay on the page when the versions cannot be compared.

**On outcomes** lists the tables your project's assets write with `lakana.compare` (Champion
against Challenger, or one version against another, on rows whose outcome is known) and
`lakana.compare_groups` (the groups of an A/B test), found downstream of the model; see
[Finding the comparison tables](../reference/models.md#finding-the-comparison-tables). Choose
**Show** next to a table to read its rows: a metrics table shows a column per pointer or version
with the rows each metric was computed on, and a groups table shows each group's rows, its value,
the difference from the control with its interval, and whether it had **Enough rows** or **Too few
rows to compare**. The page shows numbers only, no charts; open a table in the Catalog for more.

The rows are read with a query that runs as you, with your masks and row filters, so **Show**
needs the right to run queries in the environment; without it, the page says so and sends no
query. A masked column says **Masked** in its cells, and a line above the rows names the masked
columns. A table you may not read is not listed. When none is found, the page says how a table is
found and links to the reference: an asset you may see must write it from the model's
predictions, and seeing assets needs read access to the environment.

## If you are refused

A model you may not read and a model that does not exist show the same page: "You may not read
this model, or there is no such page." Check the address; if the model exists, ask an
administrator for `READ_TABLE` on it.

## The same from the command line

Each part of the area has a `lakana model` command: `lakana model list`, `lakana model show`,
`lakana model version list` and `show`, `lakana model compare`, `lakana model profile show`, `lakana model drift list`,
`lakana model pointer list` and `history`, and `lakana model ab-test list`, `show`, `history` and
`run list`. See [lakana model](../reference/cli/lakana-model.md).
