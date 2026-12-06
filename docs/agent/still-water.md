# Lakana UI: Still Water

This is the Still Water checklist for the web interface in `ui/`: the rules to follow when you
build or change anything under `ui/src` that a person sees (a screen, component, stylesheet,
string or glyph). Every screen pull request is checked against it. The reasons behind every
rule are on the contributor page `docs/site/explanation/how-lakana-looks.md`; read that once.
Code rules for `ui/` (CSP, i18n, parity, breadcrumb component, licences) are in
`docs/agent/conventions.md`, "The `ui/` project"; its gates in `docs/agent/testing.md`.

## Tokens

From `ui/src/styles/tokens.css`, always as `var(--…)`:

- **Colours.** Surfaces `ground`, `surface`, `sunk`, `float`; text `text`, `text-muted`,
  `text-faint`; `line` and `edge`; one `accent` (links, the current place, the primary button,
  focus, the running glyph) with `accent-hover` and `accent-bg`; `ok`, `warn`, `bad` and their
  backgrounds only for state, warnings and errors; `knockout`, `on-accent`, `scrim`. Literal
  only: `transparent`, `currentColor`, and system colours (`Canvas`, `CanvasText`, ...) inside
  `@media (forced-colors: active)`. The logo's sail amber never enters the interface.
- **Type.** Font size and line height from the seven `--type-*` steps (title, section, body,
  dense, data, code, label), never below 12 px; `--font-sans` (IBM Plex Sans) and `--font-mono`.
  A literal `font-weight` may be 400 or 500, the two weights bundled.
- **Spacing.** Padding, margin and gaps between elements from `--space-1`…`--space-8`
  (4–64 px), on one 4/8 px grid. One density, compact: a list's row `--row-height` (32 px), a
  data grid's row `--grid-row-height` (24 px), a list cell's line `--cell-line` (the dense line).
  There is no density setting.
- **Layout.** `--control-height` (32 px) for every control, `--control-gap` (8 px) between
  adjacent controls, `--page-gutter` (24 px) around the working area, `--panel-gap` (16 px)
  between panels, `--reading-width` (720 px) for running text only, `--name-width` (360 px)
  where a name in a list is cut.
- **Flat panels.** A block among several on a page is `.flat-panel` (`ui/src/shell/screen.css`):
  `--color-surface`, a `--color-line` hairline, `--radius-panel`, `--space-4` padding, no
  shadow; its heading is the section step (`.panel-title`), its own actions at its top right
  (`.panel-head`); panels stand `--panel-gap` apart (`.panel-stack`). Reuse the classes, never a
  copy of them.
- **Radii** `--radius-control` (4 px), `--radius-panel` (6 px) and `--radius-round` (a person's
  circle: picture or initials); **shadow** only
  `--shadow-float`, only on floating surfaces (menus, the palette, dialogs).
- **Motion.** `--motion-fast` (hover), `--motion-panel` (panels, the theme fade), `--ease`,
  `--pulse`. The only literal duration is `0ms` under reduced motion. Nothing moves unless the
  user or a run caused it; everything stops under reduced motion.
- **Focus** `--focus-ring` with `--focus-offset`.

Literal values the merged stylesheets use, and which stay allowed:

- border widths: 1 px hairlines and control edges, 2–3 px indicator bars (tab underline,
  current-area bar, notice bar);
- layout bounds: `min-height`/`max-height`, `min-width` (a table inside its own scrolling region), `width`/`max-width` (also inside `min(…px, 100%)`),
  `flex-basis`, the `max-width: 639.98px` breakpoint, and `min-width: 1600px` for a job's page,
  where the Runs list and the chosen run stand side by side only from the width at which both
  tables fit whole (measured with the stubs; `ui/src/jobs/jobs.css`); a pill's 20 px minimum height
  (a control's height is `--control-height`; touch targets stay ≥ 24 px);
- icon and glyph sizes (16 px, 12 px smallest) and small optical nudges (`vertical-align`,
  a negative `outline-offset`, the 2 px gap between sidebar links);
- `z-index`, the visually-hidden pattern (1 px), and opacity for disabled controls and the
  running pulse (whose lowest point is tested at 3:1 in `colour-vision.test.ts`). Never opacity
  on a held control (`aria-disabled="true"`), which keeps the focus: it would dim the focus ring
  too. Quieten its label and edge with tokens instead; `tokens.test.ts` fails on any opacity,
  filter or outline of its own in a rule for `[aria-disabled]` (in any form) and checks its label
  at 4.5:1 in both themes. A disabled control (`[data-disabled]`, which takes no focus) may dim.

Anything else that needs a new value: add a token in its own reviewed step, with its test.
Light and dark are equals: check both, every time. The documentation site wears the same colour
tokens (`docs/site/assets/stylesheets/still-water.css`): a changed colour in `tokens.css` is
copied into both of its schemes in the same change, or `scripts/tests/test_docs_look.py` fails
(`docs/agent/testing.md`, "The documentation site").

## Components and patterns

- **One pattern per area:** sidebar in words (place) → one search field and few filters (find)
  → one table: name first, state as glyph + word, numbers right-aligned (list) → at most one
  primary action, top right (act). Detail page: name, one row of tabs, Overview first. At most
  two levels.
- **Rows open their object:** the name is a real link in the accent colour, a quiet `›` ends the
  row, the whole row is clickable. Something without a detail page is not a list row. Where a
  list of facts names something with no page (a dropped table, an orphan, an upload, a version),
  the name is plain text in the text colour (`span.row-name`), with no click layer over the row:
  only a link (`a.row-name`) takes the accent and covers the row.
- **Lists keep at least 24 px between columns** (`--space-3` on each side of a cell); numbers
  right-aligned with tabular figures (`.number`).
- **Lists span the full width** of their place, one hairline between rows, no stripes; column
  heads are small muted labels (the label step) on one line, a row high. A name never wraps:
  `.list .row-name` (and `.truncate` elsewhere) stays on one line and ends with an ellipsis past
  `--name-width`; `TruncationTip` (`ui/src/shell/TruncationTip.tsx`, mounted once in the shell)
  shows it whole on hover and on focus; a cut name without a page (`span.row-name`) is made a Tab
  stop while it is cut, so the keyboard reaches its tooltip. Never add a tooltip of your own for
  a cut name.
- **A short sentence on hover** (what a waiting job waits for) goes through the same tooltip: put
  it in `data-tip` on the element (marked with `markedText`), and repeat it inside the element in
  a `.visually-hidden` span for screen readers, since the tooltip is `aria-hidden`. The tooltip
  makes the element a Tab stop for good (not for an empty `data-tip`), so it shows on focus too.
  Inside a list row the element must sit above the row's link (`position: relative; z-index: 1`,
  as `.jobs-waits`), and the row forwards a plain click to its link (`openFromCell`). Never a
  `title` or a tooltip of your own, and never anything a person must read only there: the same
  sentence is in the object's own page.
- **Every dialog has a × in its top corner** (`DialogClose`, `ui/src/shell/DialogClose.tsx`;
  `ActionDialog` adds it): named "Close dialog", it calls the same handler as the dialog's
  Cancel or Close and Escape (and so whatever that handler asks first), comes last in the Tab
  order and stands beside the title (`.dialog-close`), whose heading leaves it room. A new modal
  that does not use `ActionDialog` adds `DialogClose` itself (#855), and to keep the × in reach
  in a tall dialog it also puts `dialog-framed` on its `Dialog` and its content in a
  `div.dialog-body`, which scrolls in place of the dialog, as Keyboard shortcuts and Defined in
  do: the × is opaque and the body's `scroll-padding-top` keeps a focused control clear of it.
  The tour and the command
  palette are not dialogs of this kind: the tour ends with its own buttons, the palette is a
  search field.
- **Something that cannot be taken back asks for the name typed** (`TypedName`,
  `ui/src/settings/TypedName.tsx`): deleting an environment or its files and removing a package
  index; deleting a repository asks the same way. The field's label names what to type ("Type corp-pypi to remove
  it"), and the confirming button stays disabled until the text is the name exactly. A new action
  of that kind uses the same field, never a checkbox or a second question of its own.
- **Breadcrumbs on every detail page:** pass `trail` to `Page`; never a breadcrumb on an area's
  own list or tab. Alt+Left goes back from any page (the shell's, global as in the browser); it
  does nothing while a dialog, a menu or a popover is shown, from a text field inside it too, and
  outside an overlay a text field keeps the key.
- **State** uses `StatusGlyph`/`StatusLabel` (shape + word, never colour alone). `StatusLabel` is
  a small pill (`.pill`): the 12 px glyph and the word in the label step, sentence case, on the
  state's tint (`.pill-ok`, `-bad`, `-warn`, `-accent`; a hairline for states without a colour).
  A new state needs a new silhouette and passes `ui/src/status/colour-vision.test.ts`, which also
  checks each glyph at 3:1 on its pill's tint. A server value is mapped to a state with
  `statusOf` (`ui/src/status/status.ts`): one the interface does not know (an open list, #964)
  is `other`, a ring with a dot, named by the value as sent (`StatusLabel`'s `value`), never a
  translation key or an empty glyph.
- **Refusals and errors name the cause and the next step**, in the user's words, next to the
  field they belong to, or above the form when they concern the whole step. Every view designs
  its empty, loading, partial, error, offline or stale, and permission-denied states.
- **A field that names a principal, a group or a table suggests what exists** (`NamePicker`,
  `ui/src/shell/NamePicker.tsx`, a React Aria `ComboBox`): the server filters under the person's
  own rights; a click into the field (after the typing pause) or Arrow Down (at once) opens the
  list for the text as it is, the first names for an empty field; the list marks hidden
  characters, says while it waits, when nothing matches ("No principal named …") and when it
  shows only the first matches, and Escape closes it without closing the dialog around it;
  Enter takes the highlighted suggestion, or with none sends the form as any field does
  (through its submit button, so a waiting one sends nothing). What is typed may still be sent;
  the server judges it. A person who may not list those names gets the plain field, which asks
  nothing.
- Every string through i18next (`ui/src/i18n/en.json`; the lint rule `lakana/no-literal-text`
  fails on one written in a component); sentence case; the same term everywhere. Numbers in a
  message are passed as numbers, and i18next writes them for the language ("12,400 rows").
  React Aria's own words (its announcements, a list's default name) follow i18next's language
  through `ui/src/i18n/LanguageProvider.tsx`: a new root (another entry, a test's render) wraps
  in it.

## Layout and rhythm

Every screen, every time (the end-to-end test `ui/e2e/layout.spec.ts` measures most of them):

- **Full width.** A screen and its tables take the full width of the working area; only running
  text (a paragraph) keeps `--reading-width`. A paragraph that is a block spans its column: a
  banner (`.step-error`, `.step-warning`, `.step-notice`, `.page-notice`) and Home's update note,
  whose × ends the note; a new banner class joins the exemptions of `.page :where(p…)` in
  `ui/src/shell/shell.css` (#820). No horizontal page scroll from 1280 px on, and no
  list that scrolls sideways there; at 320 px a table scrolls inside its own region.
- **Title left, primary action right**, on the title's line (`Page`'s `action`, `.page-head`).
- **One height for a row of controls**: buttons, fields, pickers and search are
  `--control-height`; adjacent controls stand `--control-gap` apart (`.button-row`; a toolbar is
  `.toolbar`, its search on the left and the rest in `.toolbar-end` on the right). Never let two
  buttons touch.
- **A list has its toolbar** (`ListToolbar`, `ui/src/shell/ListToolbar.tsx`, or `ViewList`'s
  `toolbar`): the count as the section's title on the left ("5 connections", "The first 100
  grants" while more can be read; `countWords` with the list's `count` and `countFirst` plural
  strings), then the search; the filters and Refresh on the right. A list whose page renders
  the toolbar above a list that remounts per filter passes `onState` (`useListState`), so the
  search and the pickers keep their focus. A list that already counts in its sections' headings
  (Jobs) leaves the count out. Filters that are a form of their own (Grants, Row filters &
  masks, the Runs tab, a token's owner) keep their own row under the toolbar. While a list is
  read again, its count keeps saying "The first …" if the last read had more (`useSteadyMore`),
  and Refresh shows that it waits (`refreshing`, from the read's `busy`).
- **A panel that holds one list** has no heading of its own: the toolbar's count is the panel's
  `h2` (`ListToolbar`'s `heading`: an id for the panel's `aria-labelledby`, a ref for the focus,
  and the panel's name to say until the count is known). Tokens' two panels and Row filters &
  masks' two are the examples.
- **The row's `›` sits at the list's right edge**: its column is only as wide as the mark
  (`.list td:has(> .chevron)`), so the spare width goes to the data.
- **A state column names every row's state.** Never a blank cell: a state with no colour to
  claim is a quiet pill (`.pill-neutral`, "Active"), one that needs attention a tinted one
  ("Deactivated", `.pill-warn`); run states use `StatusLabel`.
- **Left edges line up** from the title to the toolbar to the table; nothing is indented by a
  one-off margin.
- **Labels and values share a baseline**: facts are `.fact-list` (a `dl`, names muted, one baseline),
  or a flex row with `align-items: baseline`.
- **State as small pills** (`StatusLabel`); colour only for state, links and the one primary
  button.
- **Panels** are `.flat-panel` with a `.panel-head` (title, own actions at the right), `--panel-gap`
  apart. A dashboard panel (`.dashboard-panel`, for Home) has a title and a muted subtitle
  (`.panel-subtitle`, "Newest first · top 5"), the newest five rows with their state on the
  right, and at its foot (`.panel-foot`) **Show all N**, a `.link-button` that shows the other
  rows in place (`aria-expanded`, `aria-controls` on the table) and moves the focus to the first
  of them; **Show fewer** hides them again, and the subtitle drops "· top 5" while all are shown.
  When the server cut the list, a muted `.panel-note` under the rows says how many are shown and
  links on to the full list (Home's Needs your attention, #785). A drawing that shows part of something
  says under it, in a muted line (`.second`), how far it reaches (the Lineage tab's "Showing 1
  step upstream and 1 downstream."), and a list whose texts could not be read again in a newly
  saved language keeps its rows with a quiet `.panel-note` saying so.
- **Tokens, not pixels.** A new spacing or size need is a token or a shared class in
  `ui/src/shell/screen.css`, never a one-off value in an area's stylesheet.

## Accessibility (WCAG 2.2 AA)

- Keyboard first: every action reachable, focus visible (`--focus-ring`), no traps.
- A heading the interface focuses by script (`tabIndex={-1}`: a sign-in step's, a page's after a
  navigation, a panel's after an action) shows the ring, since no pointer was used. Leave at
  least `--space-2` between it and the text above and below, so the ring (2 px at a 2 px
  offset) touches no line; `ui/e2e/heading-focus.spec.ts` checks it on every kind (#821).
- React Aria for interactive patterns; a native element when it does the job.
- Contrast: body text 7:1, other text 4.5:1, glyphs, edges and focus 3:1.
- A decorative SVG is `aria-hidden`; one that stands alone has `role="img"` and a name.
- Works at 320 px wide (reflow), in forced colours, with reduced motion.
- The axe smoke test passes; screenshots in light and dark for review, and the visual
  regression baselines updated for every screen the change touches.

## Forbidden

A screen with any of these is sent back:

- purple-blue (or any) gradients;
- glassmorphism: frosted, translucent or blurred panels (the `--color-scrim` behind a modal is
  not a panel);
- emoji as icons;
- shadowed rounded cards for everything, KPI tiles, dashboards of boxes (a shadow belongs only
  to a floating surface);
- centred hero layouts, big welcome banners;
- Inter (or any face but Plex) as the body face;
- placeholder data like "John Doe", "Jane Smith", "Acme", "Lorem ipsum", "foo/bar"; use
  realistic Lakana data (tables such as `gold.station_ranking`, real job and run names);
- a second accent colour, colour as the only signal, a spinner without words after 1 s;
- hover-only controls, menus more than one level deep, a second primary action.

## Reviewing a screen pull request

Check it against each section above and say which rules it meets and which it breaks, with the
file and line. Look at its light and dark screenshots at 1280 and 1440 px, and at every baseline
it changes under `ui/e2e/visual/screenshots/` (`docs/agent/testing.md`, "Visual regression"): a
changed picture is reviewed like code.
