"""Fail the build when a dependency carries a licence that is not known to be permissive.

Covers Python (installed distributions) and npm (any ``package-lock.json`` in the
repository) under one policy. A licence passes when it is on `PERMISSIVE` (or an expression
built from such licences); a copyleft or source-available one fails with its family, and any
other (``Custom``, ``Proprietary``, ``CC-BY-4.0``) fails as ``UNLISTED`` unless the package is
listed with that licence and a reason in `ACCEPTED_LICENCES` (#695). Weak copyleft passes only for
the packages in ``ALLOWLIST``.

Lakana ships under Apache-2.0 and its default dependency set is kept fully
permissive, so the licence gate stays meaningful rather than exception-ridden.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN: dict[str, tuple[str, ...]] = {
    # Order matters: the specific families must be tested before the general one.
    # "GNU Affero General Public License" and "GNU Lesser General Public License"
    # both contain "general public license", so AGPL and LGPL come first. The SPDX
    # short identifiers "agpl" and "lgpl" (PEP 639 licence expressions, e.g.
    # "AGPL-3.0-only") likewise both contain "gpl", so they too must be tested
    # before the bare "gpl" needle. Do not add a bare "bsl" needle: BSL-1.0 is the
    # (permissive) Boost Software License, distinct from BUSL, the Business Source
    # License.
    "AGPL": ("affero", "agpl"),
    "LGPL": ("lesser general public", "lgpl"),
    "GPL": ("general public license", "gpl"),
    "BUSL": ("business source", "busl"),
    "SSPL": ("server side public", "sspl"),
    # Weak (file-level) copyleft, not strong copyleft like the GPL family above,
    # but still not "fully permissive" per the no-copyleft rule, so the gate
    # catches these the same way. Each pairs the prose licence name (as reported
    # by package metadata, e.g. certifi's "Mozilla Public License 2.0 (MPL 2.0)")
    # with the SPDX short identifier (e.g. hypothesis's own "MPL-2.0"), the same
    # two-needle-per-family shape as the strong-copyleft entries above. EUPL gets
    # both the American ("license") and the official EU ("licence") spelling,
    # since either could appear in the wild.
    "MPL": ("mozilla public license", "mpl"),
    "EPL": ("eclipse public license", "epl"),
    "CDDL": ("common development and distribution license", "cddl"),
    "EUPL": ("european union public license", "european union public licence", "eupl"),
    # The SIL Open Font License is font-level copyleft (a modified font must stay under
    # the OFL). Accepted only for FONT_PACKAGES on the npm side; everywhere else it fails.
    "OFL": ("open font license", "ofl"),
}

PERMISSIVE: frozenset[str] = frozenset(
    {
        # SPDX ids, as PEP 639 metadata and package-lock.json write them.
        "Apache-2.0",
        "MIT",
        "MIT-0",
        "MIT-CMU",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "PSF-2.0",
        "Python-2.0",
        "ISC",
        "0BSD",
        "BlueOak-1.0.0",
        "CC0-1.0",
        # Trove classifier names, as pip-licenses reports a package without an SPDX licence.
        "Apache Software License",
        "Apache License 2.0",
        "BSD License",
        "MIT License",
        "ISC License (ISCL)",
        "Python Software Foundation License",
    }
)
"""The licences a dependency may carry without an entry: the permissive ones some dependency
uses. Another permissive licence is added here when a dependency first needs it, not before.
Compared without regard to case."""

ACCEPTED_LICENCES: dict[tuple[str, str], str] = {
    ("spdx-exceptions", "CC-BY-3.0"): (
        "npm, dev only: the list of SPDX licence exceptions that eslint-plugin-jsdoc reads "
        "(through spdx-expression-parse); data, never in the bundle"
    ),
    ("caniuse-lite", "CC-BY-4.0"): (
        "npm, dev only: the browser support data browserslist reads at build time; never in "
        "the bundle"
    ),
    ("pycryptodome", "Public Domain"): (
        "Python, test only: minio (testcontainers' minio extra) pulls it in; its other licence "
        "is BSD, and only some of its files are public domain; never shipped"
    ),
    ("numpy", "Zlib"): (
        "Python, test only: the dependency groups `models` and `forecasting` pull it in; a "
        "permissive licence of some bundled code, beside BSD-3-Clause; in no package's "
        "dependencies or extras and in no image (`uv export --no-dev`), never shipped"
    ),
}
"""A licence off `PERMISSIVE` that one package may carry, by ``(package, licence)``, with why.

The name is exact, as the listing or the lock reports it, and the licence is one term of the
package's licence text, so a package that changes its licence fails until it is checked again.
An entry no package uses any longer is stale and fails too. Adding one is a deliberate
decision, like an ``ALLOWLIST`` entry."""

UNLISTED = "UNLISTED"
"""The family of a licence that is neither forbidden nor on `PERMISSIVE`."""

_PERMISSIVE_LOWER = frozenset(licence.lower() for licence in PERMISSIVE)


# Bundled, unmodified, never subset: IBM Plex reserves the name "Plex" (OFL-1.1 with a
# Reserved Font Name), so only the complete upstream woff2 files ship (M7 part-1 design).
FONT_PACKAGES: frozenset[str] = frozenset({"@ibm/plex-sans", "@ibm/plex-mono"})

# Exact names, unlike UNKNOWN_PYTHON_LICENCES (PEP 503-normalised); keep entries as reported.
ALLOWLIST: frozenset[str] = frozenset(
    {
        "hypothesis",
        "certifi",
        "pathspec",
        "tqdm",
        "axe-core",
        "@axe-core/playwright",
        "lightningcss",
        "lightningcss-android-arm64",
        "lightningcss-darwin-arm64",
        "lightningcss-darwin-x64",
        "lightningcss-freebsd-x64",
        "lightningcss-linux-arm-gnueabihf",
        "lightningcss-linux-arm64-gnu",
        "lightningcss-linux-arm64-musl",
        "lightningcss-linux-x64-gnu",
        "lightningcss-linux-x64-musl",
        "lightningcss-win32-arm64-msvc",
        "lightningcss-win32-x64-msvc",
    }
)
"""Distributions explicitly permitted despite their licence. Each entry needs a
comment justifying it, and adding one is a deliberate decision.

* ``hypothesis`` — MPL-2.0, a `dev` dependency-group only (property-based testing,
  see `docs/agent/testing.md`). It is never a runtime dependency of any of the
  four packages and is never shipped.
* ``certifi`` — MPL-2.0, but *not* dev-only: `lakana-worker` depends on it directly
  (the last place its query process looks for a CA bundle, `lakana_worker.ca_bundle`),
  and it is a transitive dependency of `requests`, which `pyiceberg` (a `lakana-core`
  default dependency) requires for its REST catalog client, and of `httpx`, so it is
  present in the default, shipped dependency set (confirmed via ``uv export --no-dev``).
  The worker only calls `certifi.where()`. MPL-2.0 is file-level copyleft —
  its share-alike obligation attaches only to modifications of certifi's own
  files (a CA bundle plus a loader), never to code that merely imports it — so
  bundling it alongside Apache-2.0 code imposes no obligation on Lakana's own
  source. Recorded here rather than silently passed so this reasoning is
  visible the next time someone re-derives what the gate actually allows.
* ``pathspec`` — MPL-2.0, a transitive dependency of ``hatchling``, itself a
  `dev` dependency-group-only addition that lets
  `packages/lakana/tests/test_packaging.py` unit-test
  `packages/lakana/hatch_build.py`'s metadata hook directly, instead of only
  through a full `uv build`. `hatchling` is already an implicit PEP 517 build
  dependency of every package (`[build-system].requires`); declaring it (and
  therefore `pathspec`) explicitly in `dev` changes nothing about what ships —
  neither is a runtime dependency of any of the four packages.
* ``tqdm`` — `MPL-2.0 AND MIT`, a transitive dependency of ``statsforecast`` in the
  `forecasting` dependency group only, used unmodified by the integration tests of the model
  format `skops-arrow`. It is in no package's dependencies or extras and in no image
  (confirmed via ``uv export --no-dev``), and is never shipped.
* ``axe-core`` and ``@axe-core/playwright`` — MPL-2.0, npm, test-time only (Playwright's
  accessibility checks), unmodified, never in the built bundle (dependency-cruiser's
  ``not-to-dev-dep`` rule keeps ``ui/src`` from importing them).
* ``lightningcss`` (and its ``lightningcss-<platform>`` packages) — MPL-2.0, npm, Vite 8's
  CSS transformer and minifier: a build tool used unmodified whose output is our own CSS;
  it is never shipped.
"""


UNKNOWN_PYTHON_LICENCES: dict[tuple[str, str], tuple[str, str]] = {
    ("atheris", "3.1.0"): (
        "Apache-2.0",
        "installed atheris 3.1.0: dist-info/licenses/LICENSE is the Apache License 2.0 text; "
        "the package declares no licence field or classifier (checked 2026-11-17)",
    ),
    ("skops", "0.16.0"): (
        "MIT",
        "installed skops 0.16.0: dist-info/licenses/LICENSE is the MIT License text; the package "
        "declares no licence field and only the classifier `License :: OSI Approved` (checked "
        "2026-12-23). Test only, in the groups `models` and `forecasting`; never shipped",
    ),
}
"""Python distributions whose metadata names no licence, with the licence found and where.

Keyed by ``(normalised name, version)``: the licence was read from that version's files, so
another version fails until it is checked again. An entry whose package is no longer unknown
or no longer installed is stale and fails too (`find_stale_unknown_entries`).

``pip-licenses`` reports ``UNKNOWN`` for them, and an unknown licence fails the gate unless
the package is listed here. Each value is ``(licence, evidence)``: the licence read from the
package's own files and where it was checked. Adding an entry is a deliberate decision."""


def _canonical(name: str) -> str:
    """Normalise a distribution name as PEP 503 does.

    Parameters
    ----------
    name
        The distribution name.

    Returns
    -------
    str
        Lower case, with runs of ``-``, ``_`` and ``.`` as one ``-``.
    """
    return re.sub(r"[-_.]+", "-", name).lower()


def reported_licence(entry: dict[str, str]) -> str:
    """Name the licence of one distribution from the first source that has one.

    The licence expression (PEP 639) counts before the classifiers, and those before the free
    ``License`` text. The sources are never joined: since version 6, ``pip-licenses`` joins the
    classifiers and the free text with ``"; "`` by default, which `classify_python` reads as
    alternatives, so a GPL classifier beside ``License: MIT`` would pass. Only an empty field or
    ``UNKNOWN`` counts as missing: another odd value is judged, not skipped.

    Parameters
    ----------
    entry
        A distribution as reported by ``pip-licenses --from=all --format=json``.

    Returns
    -------
    str
        The licence text, or ``UNKNOWN``.
    """
    sources = ("License-Expression", "License-Classifier", "License-Metadata")
    return next((entry[s] for s in sources if entry[s] not in {"", "UNKNOWN"}), "UNKNOWN")


def is_unknown(license_text: str) -> bool:
    """Whether package metadata names no usable licence.

    Parameters
    ----------
    license_text
        Licence text as reported by ``pip-licenses``.

    Returns
    -------
    bool
        True for an empty text or ``UNKNOWN``.
    """
    return license_text.strip().lower() in {"", "unknown", "none", "n/a"}


def _needle_matches(needle: str, lowered: str) -> bool:
    """Match one needle: phrases by substring, short ids as whole tokens.

    Parameters
    ----------
    needle
        A lower-case needle from `FORBIDDEN`.
    lowered
        The lower-cased licence text.

    Returns
    -------
    bool
        Whether the needle matches. A space-free needle (an SPDX-style id such
        as ``mpl``) must start at a token boundary and end at a non-letter, an
        optional ``v``-version, or the end, so ``Simplified BSD`` is not MPL.
    """
    if " " in needle:
        return needle in lowered
    return re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?:v?\d|[^a-z]|$)", lowered) is not None


def classify(
    license_text: str,
    accepted: frozenset[str] = frozenset(),
    used: set[str] | None = None,
) -> str | None:
    """Match a licence string against the forbidden families and the permissive list.

    Licences that grant nothing (``UNLICENSED``) or are opaque
    (``SEE LICENSE IN ...``, ``LicenseRef-*``) also fail, as ``NO-GRANT`` and
    ``OPAQUE``, so they need an allowlist entry like any other exception. A licence that
    matches no family passes only when it is on `PERMISSIVE` or in `accepted`; otherwise it
    is `UNLISTED`.

    Parameters
    ----------
    license_text
        Licence name as reported by package metadata.
    accepted
        Licences this package may carry besides `PERMISSIVE` (its `ACCEPTED_LICENCES`).
    used
        Collects each licence of `accepted` that a match relied on, to find stale entries.

    Returns
    -------
    str or None
        The forbidden family matched, `UNLISTED`, or ``None`` when acceptable.
    """
    lowered = license_text.lower().strip()
    if lowered == "unlicensed":
        return "NO-GRANT"
    if lowered.startswith(("see license", "see licence", "licenseref-")):
        return "OPAQUE"
    for family, needles in FORBIDDEN.items():
        if any(_needle_matches(needle, lowered) for needle in needles):
            # LGPL contains "general public license" too, so the more specific
            # families are checked first by dict ordering.
            return family
    if lowered in _PERMISSIVE_LOWER:
        return None
    match = next((a for a in accepted if a.lower() == lowered), None)
    if match is None:
        return UNLISTED
    if used is not None:
        used.add(match)
    return None


def accepted_for(name: str) -> frozenset[str]:
    """Name the licences off `PERMISSIVE` that one package may carry.

    Parameters
    ----------
    name
        The package's name, as the listing or the lock reports it.

    Returns
    -------
    frozenset of str
        Its licences in `ACCEPTED_LICENCES`.
    """
    return frozenset(licence for package, licence in ACCEPTED_LICENCES if package == name)


def classify_python(
    license_text: str, accepted: frozenset[str] = frozenset(), used: set[str] | None = None
) -> str | None:
    """Classify what ``pip-licenses`` reports for one distribution.

    A distribution with several licence classifiers is reported with them joined by ``"; "``;
    any of them may be chosen, so they count as alternatives (``OR``). Each part is an SPDX
    expression (PEP 639) or a classifier name, which can hold parentheses (``ISC License
    (ISCL)``) and so is read as one name when it does not parse as an expression.

    Parameters
    ----------
    license_text
        The ``License`` text of the listing.
    accepted
        Licences this distribution may carry besides `PERMISSIVE`.
    used
        Collects each licence of `accepted` that a part relied on.

    Returns
    -------
    str or None
        ``None`` when any part is acceptable, else the first part's family.
    """
    results = []
    for part in (p.strip() for p in license_text.split("; ")):
        if part.lower() in _PERMISSIVE_LOWER:
            results.append(None)
            continue
        try:
            results.append(classify_expression(part, accepted, used))
        except ValueError:
            results.append(classify(part, accepted, used))
    return None if any(r is None for r in results) else results[0]


def find_violations(
    entries: list[dict[str, str]],
    allowlist: frozenset[str],
    used: set[tuple[str, str]] | None = None,
) -> list[tuple[str, str, str]]:
    """Find every entry with a forbidden licence, skipping the allowlist.

    Parameters
    ----------
    entries
        Distributions with at least ``"Name"`` and ``"License"`` keys, the licence as
        `reported_licence` names it.
    allowlist
        Distribution names exempted regardless of their reported licence.
        An unknown licence fails unless the name is in `UNKNOWN_PYTHON_LICENCES`.
    used
        Collects the ``(name, licence)`` entries of `ACCEPTED_LICENCES` a pass relied on.

    Returns
    -------
    list of tuple of str
        ``(name, license_text, family)`` for each violation, in input order.
    """
    violations: list[tuple[str, str, str]] = []
    for entry in entries:
        name, text = entry["Name"], entry["License"]
        if name in allowlist:
            continue
        if is_unknown(text):
            if (_canonical(name), entry.get("Version", "")) not in UNKNOWN_PYTHON_LICENCES:
                violations.append((name, text, "UNKNOWN"))
        else:
            relied: set[str] = set()
            family = classify_python(text, accepted_for(name), relied)
            if used is not None:
                used.update((name, licence) for licence in relied)
            if family is not None:
                violations.append((name, text, family))
    return violations


def find_stale_unknown_entries(entries: list[dict[str, str]]) -> list[tuple[str, str]]:
    """Find `UNKNOWN_PYTHON_LICENCES` entries that match no unknown installed package.

    Parameters
    ----------
    entries
        Distributions as `find_violations` takes them.

    Returns
    -------
    list of tuple of str
        The ``(name, version)`` keys whose package is not installed at that version or no
        longer reports an unknown licence.
    """
    unknown = {
        (_canonical(e["Name"]), e.get("Version", "")) for e in entries if is_unknown(e["License"])
    }
    return [key for key in UNKNOWN_PYTHON_LICENCES if key not in unknown]


SKIP_DIRS = frozenset({".git", ".venv", "node_modules", ".worktrees", "__pycache__"})
UNSUPPORTED_LOCKFILES = ("pnpm-lock.yaml", "yarn.lock")
_TOKEN = re.compile(r"\(|\)|[^\s()]+")


def classify_expression(
    expression: str,
    accepted: frozenset[str] = frozenset(),
    used: set[str] | None = None,
) -> str | None:
    """Classify an SPDX licence expression such as ``MIT OR GPL-3.0``.

    ``OR`` passes when any alternative is acceptable; ``AND`` fails when any
    term is forbidden. Terms without an operator between them (prose licence
    names) are joined and classified as one licence.

    Parameters
    ----------
    expression
        The licence string, optionally with ``AND``/``OR`` and parentheses.
    accepted
        Licences this package may carry besides `PERMISSIVE`.
    used
        Collects each licence of `accepted` that a term relied on.

    Returns
    -------
    str or None
        The forbidden family that makes the expression unusable, or ``None``.

    Raises
    ------
    ValueError
        If the expression is malformed (empty term, unbalanced parenthesis,
        trailing tokens); malformed input never passes.
    """
    tokens = _TOKEN.findall(expression)
    pos = 0

    def parse_or() -> str | None:
        nonlocal pos
        results = [parse_and()]
        while pos < len(tokens) and tokens[pos] == "OR":
            pos += 1
            results.append(parse_and())
        return None if any(r is None for r in results) else results[0]

    def parse_and() -> str | None:
        nonlocal pos
        results = [parse_atom()]
        while pos < len(tokens) and tokens[pos] == "AND":
            pos += 1
            results.append(parse_atom())
        return next((r for r in results if r is not None), None)

    def parse_atom() -> str | None:
        nonlocal pos
        if pos < len(tokens) and tokens[pos] == "(":
            pos += 1
            result = parse_or()
            if pos >= len(tokens) or tokens[pos] != ")":
                raise ValueError(f"missing ')' in licence expression {expression!r}")
            pos += 1
            return result
        words: list[str] = []
        while pos < len(tokens) and tokens[pos] not in {"(", ")", "AND", "OR"}:
            words.append(tokens[pos])
            pos += 1
        if not words:
            raise ValueError(f"empty term in licence expression {expression!r}")
        return classify(" ".join(words), accepted, used)

    result = parse_or()
    if pos < len(tokens):
        raise ValueError(f"unexpected {tokens[pos]!r} in licence expression {expression!r}")
    return result


def find_lockfiles(root: Path) -> tuple[list[Path], list[Path]]:
    """Locate npm lockfiles under ``root``, skipping vendored directories.

    Parameters
    ----------
    root
        Directory to walk.

    Returns
    -------
    tuple of list of Path
        ``(package-lock.json files, unsupported lockfiles)``; the latter are
        pnpm/yarn lockfiles, which this check cannot read.
    """
    npm: list[Path] = []
    unsupported: list[Path] = []
    for directory, subdirs, files in os.walk(root):
        subdirs[:] = sorted(d for d in subdirs if d not in SKIP_DIRS)
        for name in sorted(files):
            if name == "package-lock.json":
                npm.append(Path(directory) / name)
            elif name in UNSUPPORTED_LOCKFILES:
                unsupported.append(Path(directory) / name)
    return npm, unsupported


def find_npm_violations(
    lock: dict[str, object],
    allowlist: frozenset[str],
    used: set[tuple[str, str]] | None = None,
) -> list[tuple[str, str, str]]:
    """Find every npm dependency with a forbidden or missing licence.

    Parameters
    ----------
    lock
        A parsed ``package-lock.json`` (``lockfileVersion`` 2 or 3).
    allowlist
        Package names exempted regardless of licence.
    used
        Collects the ``(name, licence)`` entries of `ACCEPTED_LICENCES` a pass relied on.

    Returns
    -------
    list of tuple of str
        ``(name, license_text, family)``; a missing licence is reported as
        ``("<name>", "<missing>", "UNKNOWN")``.

    Raises
    ------
    ValueError
        If the lockfile has no ``packages`` map (``lockfileVersion`` 1), since
        it then carries no licence data.
    """
    packages = lock.get("packages")
    if not isinstance(packages, dict):
        raise ValueError(f"lockfileVersion {lock.get('lockfileVersion')} has no licence data")
    violations: list[tuple[str, str, str]] = []
    for key, entry in packages.items():
        if key == "":
            continue
        tail = key.rsplit("node_modules/", 1)[-1]
        if not isinstance(entry, dict):
            violations.append((tail, repr(entry), "UNPARSEABLE"))
            continue
        # Links and workspace members (keys outside node_modules/) are first-party.
        if entry.get("link") is True or "node_modules/" not in key:
            continue
        alias = entry.get("name")
        name = alias if isinstance(alias, str) and alias else tail
        if name in allowlist:
            continue
        licence = entry.get("license")
        if isinstance(licence, dict):
            licence = licence.get("type")
        if isinstance(licence, list) and licence:
            terms = [t.get("type") if isinstance(t, dict) else t for t in licence]
            if not all(isinstance(t, str) and t for t in terms):
                violations.append((name, repr(licence), "UNPARSEABLE"))
                continue
            licence = " OR ".join(terms)
        if (
            licence is None
            or licence in ((), [], "")
            or (isinstance(licence, str) and is_unknown(licence))
        ):
            shown = licence if isinstance(licence, str) and licence.strip() else "<missing>"
            violations.append((name, shown, "UNKNOWN"))
        elif not isinstance(licence, str):
            violations.append((name, str(licence), "UNPARSEABLE"))
        else:
            relied: set[str] = set()
            try:
                family = classify_expression(licence, accepted_for(name), relied)
            except ValueError:
                violations.append((name, licence, "UNPARSEABLE"))
                continue
            if used is not None:
                used.update((name, accepted) for accepted in relied)
            if family == "OFL" and name in FONT_PACKAGES:
                continue
            if family is not None:
                violations.append((name, licence, family))
    return violations


NEXT_STEP = (
    "not on the permissive list: allow it for this package with a reason in "
    "ACCEPTED_LICENCES (scripts/check_licenses.py), or pick another dependency"
)
"""What to do about an `UNLISTED` licence, said with each one."""


def describe(name: str, text: str, family: str) -> str:
    """Say what is wrong with one package's licence.

    Parameters
    ----------
    name
        The package.
    text
        Its licence text.
    family
        What `classify` found.

    Returns
    -------
    str
        ``name: text (family)``, with the next step for an `UNLISTED` licence.
    """
    return (
        f"{name}: {text} ({family}: {NEXT_STEP})"
        if family == UNLISTED
        else (f"{name}: {text} ({family})")
    )


def find_stale_accepted_entries(used: set[tuple[str, str]]) -> list[tuple[str, str]]:
    """Find the `ACCEPTED_LICENCES` entries no package relied on.

    Parameters
    ----------
    used
        The entries the Python and npm checks relied on.

    Returns
    -------
    list of tuple of str
        The ``(name, licence)`` keys of the entries nothing used, in their order.
    """
    return [key for key in ACCEPTED_LICENCES if key not in used]


def check_npm(
    root: Path, allowlist: frozenset[str], used: set[tuple[str, str]] | None = None
) -> list[str]:
    """Check every npm lockfile under ``root``.

    Parameters
    ----------
    root
        Repository root.
    allowlist
        Package names exempted regardless of licence.
    used
        Collects the ``(name, licence)`` entries of `ACCEPTED_LICENCES` a pass relied on.

    Returns
    -------
    list of str
        One message per problem; empty when there is no lockfile or all pass.
    """
    npm, unsupported = find_lockfiles(root)
    problems = [
        f"unsupported lockfile {path.relative_to(root)} (only package-lock.json is checked)"
        for path in unsupported
    ]
    for path in npm:
        rel = path.relative_to(root)
        try:
            violations = find_npm_violations(json.loads(path.read_text()), allowlist, used)
        except ValueError as error:
            problems.append(f"{rel}: {error}")
            continue
        problems.extend(
            f"{rel}: {describe(name, text, family)}" for name, text, family in violations
        )
    return problems


PIP_LICENSES_COMMAND = (
    "uv",
    "run",
    "--all-groups",
    "--all-extras",
    "--all-packages",
    "pip-licenses",
    "--format=json",
    "--with-urls",
    "--from=all",
)
"""What the gate runs: every dependency group, every extra of every workspace package.

Groups alone miss an extra's dependencies (`lakana[assets]`): their licences would never be
judged. ``--from=all`` reports each source of a licence in a field of its own
(`reported_licence`)."""


def main() -> int:
    """Check every Python distribution of every dependency group and extra, and every npm lockfile.

    Returns
    -------
    int
        Process exit code.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()

    raw = subprocess.run(
        list(PIP_LICENSES_COMMAND), capture_output=True, text=True, check=True, cwd=REPO_ROOT
    ).stdout
    entries = [{**entry, "License": reported_licence(entry)} for entry in json.loads(raw)]
    used: set[tuple[str, str]] = set()
    violations = find_violations(entries, ALLOWLIST, used)
    stale = find_stale_unknown_entries(entries)
    npm_problems = check_npm(REPO_ROOT, ALLOWLIST, used)
    stale_accepted = find_stale_accepted_entries(used)

    if violations or npm_problems or stale or stale_accepted:
        print("Forbidden dependency licences:", file=sys.stderr)
        for name, license_text, family in violations:
            print(f"  {describe(name, license_text, family)}", file=sys.stderr)
        for name, version in stale:
            print(f"  {name} {version}: stale UNKNOWN_PYTHON_LICENCES entry", file=sys.stderr)
        for name, licence in stale_accepted:
            print(
                f"  {name} {licence}: stale ACCEPTED_LICENCES entry (no package relies on it); "
                "remove it",
                file=sys.stderr,
            )
        for problem in npm_problems:
            print(f"  npm {problem}", file=sys.stderr)
        return 1

    print("All dependency licences are permissive or accepted for their package.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
