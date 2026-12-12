# Look at a model in the web interface

After this guide you can find a model in the web interface, see which of its versions are
Champion and Challenger, whether a scored version needs a look for drift, and how an A/B test
splits the scoring. You need read permission (`READ_TABLE`) on the model and permission to read its
environment. The Models area only shows; training, pointers and tests change through the project's
Git repository (see [Train a model and score with its features](train-and-score-a-model.md)).

A **model** is an artifact whose versions a training run stored with what they were trained on.
The **pointers**, such as `champion` and `challenger`, name the version each scoring asset uses.
More in [Models](../reference/models.md).

## 1. Open the Models area

Choose **Models** in the sidebar. The area lists the models of one environment; if you have not
chosen one yet, it asks you to choose. Each row shows:

- the model's name, as `namespace.name`;
- the version each of **Champion** and **Challenger** names, or **None**;
- **Drift**: **Needs a look** when the newest scoring run of a version a pointer names found
  columns that moved, **Steady** when it found none, and **Not scored** before any scoring run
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

## 3. Open an A/B test

Choose a test's name on the **A/B tests** tab, or in the A/B test panel of the Overview. Its page
shows the arms and their shares, when, at which commit and by whom it started, and three panels:

- **Group sizes**: how many entities and rows each arm had in the newest scoring run, per
  prediction table. A prediction table you may not read is left out, and a line says how many
  were;
- the test's changes, headed by their count (such as "2 changes"): each start, change of share
  and end, with the shares before and after;
- the sizes of every scoring run, newest first, headed by their count (such as "2 sizes").

## If you are refused

A model you may not read and a model that does not exist show the same page: "You may not read
this model, or there is no such page." Check the address; if the model exists, ask an
administrator for `READ_TABLE` on it.

## The same from the command line

Each part of the area has a `lakana model` command: `lakana model list`, `lakana model show`,
`lakana model version list`, `lakana model pointer list` and `history`, and `lakana model ab-test
list`, `show`, `history` and `run list`. See [lakana model](../reference/cli/lakana-model.md).
