# How Lakana looks and why

This page explains the look of Lakana's web interface and the reasons behind it. It is
for anyone who changes a screen, and for anyone who wants to know why the interface is so
quiet. The rules themselves live in the code: the token file `ui/src/styles/tokens.css` and
its tests, and the checklist `docs/agent/still-water.md`, which every pull request
that changes a screen is checked against.

**Short answer.** The interface should feel calm and familiar after ten minutes: few
colours, compact rows that use the whole width, one way of doing each thing, and nothing that
moves unless you or a run caused it. Colour is kept for state, and state never depends on
colour alone.

## Still Water

The direction is called Still Water, after the lakes and lagoons a lakana (an outrigger
canoe) travels on:

- a cool, pale ground and ink-navy text, never pure white or pure black;
- one lake-blue accent, for what you can act on: links, the current place, the primary button;
- hairlines instead of shadows (in dark, a floating surface is lighter instead of shadowed);
  where a page has several blocks, each is a flat panel: the surface tint and a hairline, never
  a shadow;
- colour kept for state: green for succeeded, red for failed, amber for a warning;
- light and dark as equals: each is designed and tested, neither is derived from the other,
  and the browser's own parts, such as the scrollbars, follow the theme you see;
- IBM Plex Sans for text and IBM Plex Mono for code and data, served by Lakana itself, so the
  interface makes no request to another site.

The amber of the logo's sail stays in the logo. Inside the interface amber means "warning",
and a brand colour that looks like a warning would teach people to ignore warnings.

## The tokens

Every colour, size, space and duration comes from one reviewed file, `ui/src/styles/tokens.css`.
A screen takes its colours, type sizes, spacing, radii and durations from it; only
hairline borders, layout bounds and a few small optical adjustments are written as plain values.
If no token fits, the token file changes in its own reviewed step. Its tests check the contrast of every pair that is used together.

**Colour.** Ground, surface, sunk and float are the four surfaces; text, muted and faint
the three text levels; line and edge the hairlines and control borders; accent with its hover
and background; ok, warn and bad with their backgrounds. Body text reaches 7:1 (WCAG AAA)
on the ground and on surfaces, the other text levels and the state colours 4.5:1 (AA), and
control edges 3:1.

**Type scale.** Seven steps, none below 12 px:

| Step | Size and line | Weight | Used for |
|---|---|---|---|
| Title | 20 / 28 px | 500 | the page heading |
| Section | 15 / 22 px | 500 | a panel's or a section's heading, the product name |
| Body | 14 / 22 px | 400 | running text |
| Dense | 13 / 18 px | 400 | secondary lines |
| Data | 12.5 / 18 px | 400 | numbers and values in tables |
| Code | 12.5 / 20 px | 400 | code, in Plex Mono |
| Label | 12 / 16 px | 500 | field labels, column heads |

**Spacing.** Eight steps: 4, 8, 12, 16, 24, 32, 48 and 64 px, so everything sits on one
4/8 px grid. A few layout tokens are built on them: every control is 32 px high, controls side
by side stand 8 px apart, the working area keeps 24 px from the window's edges, and panels
stand 16 px apart. Corners are 4 px on controls
and 6 px on panels; only a person is round: their picture, or their initials in the accent on
its pale ground, in a circle beside their name.

**Motion.** Two durations, 120 ms for a hover and 200 ms for a panel or a change of theme,
with one easing curve, and a slow 2.4 s pulse for a running glyph. All of them become 0 under
the system setting "reduce motion".

## The status glyphs

Every state has its own shape, so that colour is never the only signal:

| State | Shape |
|---|---|
| Succeeded | a filled circle with a tick |
| Failed | a filled diamond with a cross |
| Warning | a filled triangle with an exclamation mark |
| Running | a ring, half filled, pulsing slowly |
| Queued | an empty ring |
| Upstream failed | a ring with a dash |
| Cancelled | a ring with a slash |
| Other | a ring with a dot |

**Other** is for a state the interface does not know: a value of a list that grows, sent by a
newer server ([What your code should allow for](../reference/stability.md#what-your-code-should-allow-for)).
Its word is the server's own value, such as `awaiting_approval`, never an error.

A glyph always sits beside its word (Succeeded, Failed, ...), except where it stands alone
and carries the word as its accessible name. In a list the two form a small pill on a pale tint
of the state's colour (green, red, amber, or the accent for running); the four ring states
have no colour to claim and get a hairline instead. The tint only repeats what the shape and
the word say, and each glyph keeps at least 3:1 against its tint under every simulation below. The glyphs are tested at 12 px, the smallest
size in use, in light and dark and in greyscale. In the system's high-contrast mode (forced
colours) they take the system's text colour.

**Colour blindness.** The glyphs' colours are checked through simulations of protanopia,
deuteranopia and tritanopia (the matrices of Machado, Oliveira and Fernandes, 2009, at full
severity) and of achromatopsia (luminance only), in light and dark. The result:

- every glyph keeps at least 3:1 against every surface it is drawn on (WCAG 1.4.11, non-text
  contrast) under every simulation, also while the running glyph pulses. At rest the lowest is
  4.17:1, the failed glyph in light under deuteranopia; at the faintest point of its pulse
  (opacity 0.75) the running glyph measures at least 3.15:1, in light under protanopia on the
  sunk surface;
- every knock-out mark (the tick, the cross, the exclamation mark) keeps at least 3:1 against
  its glyph; the lowest is 5.34:1, the failed glyph in light under deuteranopia;
- the colours alone do **not** tell the states apart: succeeded, failed and warning differ in
  lightness by a ratio of 1.0 to 1.45 under the simulations, and the four ring states share one
  colour. That is by design: every pair of the eight glyphs differs in shape, and the test
  checks all 28 pairs.

The check runs with the interface's unit tests (`ui/src/status/colour-vision.test.ts`), so a
changed colour that breaks it fails before review. The browser tests also save the glyphs as
each simulation shows them, for a look by eye.

## The mark

The Lakana mark is the logo's outrigger canoe drawn flat in one colour: the sail, and the hull
with its outrigger boom and float. The waves and the circle of the logo are left out, because
they turn into noise at 16 px. It is drawn on a 16 px grid so that its edges fall on whole
pixels at 16 and 32 px, and a browser test checks that the sail, the hull and the float stay
apart at 16 px. It is the favicon and sits beside the product name in the sidebar, in the text
colour. The source is `ui/src/shell/lakana-mark.svg`; it is covered by the same terms as the
logo (see `docs/legal/TRADEMARK.md` in the repository).

## Density and width

There is one density, compact: 32 px rows with a hairline between them, small muted column
heads, and the kind and last change of an object as a quiet second line under its name. An
earlier version offered a roomy choice in the menu under your name; it is gone, and a choice
stored by that version is ignored. One density means every screen is designed and checked in
one form, and the lists show enough rows to compare without scrolling.

Every screen takes the whole width of the window beside the sidebar, its tables too, so a list
of connections or environments shows all its columns from a 1280 px window on without scrolling
sideways. Two panels stand side by side only where both fit whole: a job's page shows the chosen
run beside its list of runs from a 1600 px window on, and stacks them below that, rather than
hide a column or let a table scroll sideways. Only running text, such as a paragraph that
explains a page, keeps a narrower width that is easier on the eye. A name in a list never wraps:
a long one ends with an ellipsis, and pointing at it or moving the focus to it shows the whole
name in a small tooltip. A screen reader always reads the whole name.

Rows of data, such as a table's Preview or a query's result, are scanned rather than read, so
they get a denser grid of their own: 24 px rows, less space in each cell, numbers aligned right
in figures of one width, the column names staying in view while the rows scroll, and the row
numbers in a muted gutter that is not part of the data.

## Alignment

Small misalignments make an interface look unfinished, so a few rules hold on every screen:
the title sits at the top left and the one primary action at the top right, on the title's
line; controls in a row are one height, 8 px apart; left edges line up from the title down to
the table; a label and its value share a baseline; and a state is a small pill, its shape and
its word on a pale tint of its colour. Above every list a toolbar says how many rows it has
("5 connections", or "The first 100 grants" while more can be read), with the search beside the
count and the filters and Refresh on the right. A name cut short in a list shows whole in a
tooltip, also to the keyboard: one that is not a link becomes a Tab stop while it is cut. The
checklist names the shared classes that carry these rules, and an end-to-end test measures them.

## One pattern for every area

Every area has the same four parts in the same places:

1. **Place:** the sidebar on the left, in words, with the current area marked by a bar and a
   heavier weight, not by colour alone.
2. **Find:** one search field and a few filters above the list; Ctrl K (⌘ K on a Mac) searches
   everywhere.
3. **List:** one table, the name first, a state as glyph and word, numbers aligned right.
4. **Act:** at most one primary action, top right.

Every object has the same detail page: its name, one row of tabs, Overview first. There are
at most two levels, the area and then the object with its tabs. Once you know one area, you
know them all. A tab with several blocks, such as a table's Overview, Lineage list, Health and
Access, shows each block as a flat panel under its own heading, with more space between the
panels than inside them; a tab that is one list, such as Columns or Preview, has no panel. A
panel's title sits at its top left and its own actions, such as Refresh, at its top right.

**Rows open their object.** Every row of every list opens its object, and something without a
detail page is not shown as a row. You can see this before you point at it: the name is in the
accent colour and a quiet chevron (›) ends the row; on hover the row is highlighted, the name
underlined and the chevron turns to the accent. The name is a real link, so the keyboard and
screen readers reach it; the whole row is clickable too. A list of facts can name something
that has no page of its own, such as a dropped table or an upload: that name is plain text in
the text colour, so only what opens something looks like it does.

**Names are picked, not guessed.** A field that names a person, a service account, a group or a
table suggests, as you type, the names that exist and that you may see, so a typo shows before you save.
A click into the empty field (or Arrow Down) lists the first names before you type anything.
The suggestions are help: what you type is still sent, and the server checks it.

**Every dialog closes from its corner.** A dialog has a × in its top right corner beside its
title, which does what its Cancel (or Close) does, so a long form never has to be scrolled to its
foot to leave it. Escape does the same. The × comes last when you move with Tab, after the
dialog's own fields and buttons.

**What cannot be taken back asks for the name.** Deleting an environment or a repository, or
removing a package index, asks you to type its name first, and the button that does it waits
until the name is right. Typing the name makes sure the change is meant for this one, not for its
neighbour in the list.

**Breadcrumbs.** Every detail page shows where it sits above its heading, for example
Settings › Access › People › test1. Every part but the last is a link. A list or a tab of an area has no
breadcrumb, because the sidebar already says where you are.

## Accessibility

The web interface is built with accessibility as a goal, and the goal is WCAG 2.2 level AA.
We treat it as an engineering rule, not a final polish: it is checked automatically on every
change that touches the interface.

- **axe** runs with the WCAG 2.2 AA rules on every area of the interface, in light and dark,
  and on the dialogs and states the tests open. A violation fails the build.
- **Keyboard-only walks** cover the main screens and tasks, and on Queries, Connections and
  Jobs a test also checks that a visible focus ring shows at every Tab stop.
- **Contrast tests** check the colour tokens in both themes: body text at AAA, other text at
  AA, and edges and graphics at 3:1.
- **Reflow at 320 px** is checked on every area and on the dialogs and states the tests open:
  nothing is cut off and nothing scrolls sideways.

Beyond these checks, motion turns off when your system asks for reduced motion, and the
stylesheets have rules for forced colours (high-contrast mode). Of these, only the status
glyphs are tested for forced colours.

Lakana has **not been formally audited** for accessibility, so we make no statement that it
conforms to WCAG or any other standard, and automatic checks cannot find every problem. If
something is hard or impossible to use, please
[open an issue](https://github.com/lakana-labs/lakana/issues) and say what you tried and
which tools you use.

## What we avoid

The interface fails, even if every feature works, when it:

- looks like a generic generated interface;
- feels slow or does not respond;
- has menus with many levels;
- makes things hard to find;
- asks for workflows that are too complex;
- looks crowded: dense is fine where it helps comparing rows, clutter is not.

The checklist lists the patterns that make an interface look generated, such as purple
and blue gradients, frosted glass, emoji as icons, and shadowed rounded cards for everything.

## Influences

Three bodies of work shaped how we think about this interface. None of their authors was
involved in Lakana, and none of them endorses it.

- **Kenya Hara**, the Japanese graphic designer, who writes in *Designing Design* and *White*
  about emptiness as something that invites the person to bring their own meaning, rather than
  as a style. What we take from it: leave space empty instead of filling it with summaries
  and tiles.
- **Arata Isozaki**, the Japanese architect, who curated the exhibition *Ma: Space-Time in
  Japan* (Paris, 1978) about *ma*, the interval between things. What we take from it: the
  space between things is designed, so spacing is a token of its own, not what is left over.
- **The design system of Japan's Digital Agency**
  ([design.digital.go.jp](https://design.digital.go.jp/)), a public-sector design system with
  accessibility as a stated aim. What we take from it: shared tokens and components, the same
  way everywhere, with accessibility checked rather than assumed.
