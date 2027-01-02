"""Which fields of an audit event are content, and how much query text is stored.

A field of an event's `detail` is either **shown** to every reader of the audit log (a name, an
id, a count, a fixed reason) or **content**: a value that can carry anything, today the SQL text
of `QUERY_COMPLETED` and the watermark (a column value) of `TABLE_WRITE`. `CONTENT_FIELDS` and
`SHOWN_FIELDS` are the one list of that decision. `AuditService.query` hides the content of
another principal's event from a reader who does not hold `READ_QUERY_TEXT`; a reader's own
events are always shown in full. Each content field says how it is hidden (`Hiding`): query text
by its `fingerprint`, so that the same query can be recognised; a value from a small set (a
watermark: a number, a date or a time) by `WITHHELD`, with no digest and no length, since trying
every candidate against a digest would give the value back.

A field in neither list is withheld, so a field added to an event without a decision never
shows. `AuditService.record` warns (`UnclassifiedAuditFieldWarning`) when it writes such a
field; the test suite turns that warning into an error (`pyproject.toml`), so a new field fails
the tests of the code that writes it until it is classified here.

`LAKANA_AUDIT__QUERY_TEXT` decides what a new `QUERY_COMPLETED` stores of the text
(`stored_query_text`); each process installs it once at start (`install_query_text`). Events
already written keep what they stored.
"""

from __future__ import annotations

import copy
import enum
import hashlib
import json
import re
import warnings
from collections.abc import Mapping
from types import MappingProxyType

from lakana_core.config import QUERY_TEXT_MODES
from lakana_core.models import AuditEventType


class Hiding(enum.Enum):
    """How a content field of another principal's event is shown to a reader without the right."""

    FINGERPRINT = "fingerprint"
    """As its SHA-256 and length (`fingerprint`): for text long and varied enough that guessing
    it is hard, so that a reader can still tell two events of the same query apart from others.
    Short or templated query text can still be guessed and confirmed."""
    WITHHELD = "withheld"
    """As `WITHHELD`, with nothing derived from the value: for a value from a small set, which a
    digest would give back to anyone who tries the candidates."""


WITHHELD: dict[str, bool] = {"hidden": True}
"""What a withheld field shows instead of its value: no value, no digest, no length."""

CONTENT_FIELDS: Mapping[AuditEventType, Mapping[str, Hiding]] = MappingProxyType(
    {
        AuditEventType.QUERY_COMPLETED: MappingProxyType({"sql_text": Hiding.FINGERPRINT}),
        # The highest value of an incremental write's key column (#239). A key is an int, long,
        # decimal, date or timestamp (`catalog.watermark`), stored typed (`date:2026-10-20`): few
        # enough values to try them all against a digest, so it is withheld.
        AuditEventType.TABLE_WRITE: MappingProxyType({"watermark": Hiding.WITHHELD}),
        # The digest of a view's SQL that `table show` showed (#587). A short view's text can be
        # guessed and confirmed against a digest, and the text is shown only under the content
        # gate, so the digest is withheld from a reader of the audit log without the right.
        AuditEventType.SOURCE_VIEWED: MappingProxyType({"view_sql_sha256": Hiding.WITHHELD}),
    }
)
"""The fields of each event type that hold content, and how each is hidden without the right.

Content is a query's text or a value read from a table's columns: a reader of the audit log
need not hold `READ_TABLE` on the table it came from. A break-glass `reason` is not here: it is
written for the reviewer of the audit log, which is what it is for. A table or column
description is never in an event (only its lengths); a schema diff holds column names and types
only; a check's failure holds the count of rows, never the rows.
"""

SHOWN_FIELDS: frozenset[str] = frozenset(
    {
        # the access apply a change belongs to (`lakana_core.access.managed`)
        "access_apply_id",
        # who and what
        "action",
        "actor",
        # a connection's address: hosts, ports, URLs, buckets, roots and paths, never a secret
        # value or its CA certificate (`lakana_core.connections.service` writes neither)
        "address",
        # the opt-in of a CI trust rule that allowed the start of a CI deploy's `on_deploy` job
        "allowed_by",
        # an A/B test's arms after and before a deploy changed it: pointer -> share in basis
        # points (`MODEL_AB_TEST_CHANGED`)
        "arms_after",
        "arms_before",
        "artifact",
        "artifact_id",
        # the asset (table) of a task attempt, and the attempt's claim counter
        "asset",
        "asset_scope",
        "attempt",
        # the administrator who removed another person's profile picture
        "by",
        # a change made by hand in a scope an access file manages (`MANAGED_SCOPE_OVERRIDDEN`)
        "change",
        "check",
        "check_result_id",
        "checks",
        # the CI trust rule whose opt-in allowed a start (#102)
        "ci_rule_id",
        "claim",
        "column",
        # the deployed commit of a file read (`SOURCE_VIEWED`)
        "commit",
        # the commit of the project version whose run stored a model version
        "commit_sha",
        # a CI trust rule's claim conditions: claim names and the texts an administrator set
        # (a repository id, a ref, an environment name); configuration, never data.
        "conditions",
        # a connection's name, as a task asked for it
        "connection",
        # the kind of credential an authentication event names (``session``; a token's row
        # names only its key id), never the credential itself
        "credential",
        "credential_secret",
        "delivery_id",
        "deploy_id",
        "dropped_name",
        "environment",
        "event",
        # an access file's name and hash, and the commit it came from (`lakana_core.access`)
        "file_name",
        "file_sha256",
        # the version numbers a model pointer named before and after a deploy moved it
        "from",
        "grant_id",
        "group",
        "group_id",
        "holder_run_id",
        # the host and port a repository check reaches (`lakana_core.projects.probes`), never a
        # credential
        "host",
        # the SHA256 fingerprints of the SSH host keys a repository trusts, never a key
        "host_key_fingerprints",
        "id",
        # an OIDC sign-in's verified provider identity (``SIGN_IN_OIDC``, ``SIGN_IN_OIDC_REFUSED``):
        # the issuer and the provider's subject id, never a code, a token or the client secret
        "iss",
        "issuer",
        "job",
        "jti_sha256",
        # a merge's or a history write's key: column names, as `column` and a schema diff hold
        "key",
        "key_id",
        "kind",
        "kinds",
        # the language a label edit was made in when it is not the description's: a tag
        "label_language",
        # the language a description or label edit was made in: a tag, never the text
        "language",
        # the library that made a model version (``scikit-learn``), never the model
        "library",
        # the line of a file a stored credential was found on (#561)
        "line",
        # the sign-in link a browser session began with (`lakana_core.identity.sessions`)
        "link_id",
        # how many people's links to the identity provider stopped counting when the server
        # started with another issuer, or with OIDC sign-in off (#809)
        "links_not_counted",
        # how many open sign-in links an unlink from the identity provider withdrew (#32)
        "links_withdrawn",
        "location",
        "locations",
        # a deploy key Lakana made: environment -> fingerprint of the new public key, never a key
        "made",
        "manifest_sha256",
        "mode",
        # the model of a pointer a deploy moved (`MODEL_POINTER_MOVED`)
        "model",
        # the share of entities, in basis points, an A/B test change moved to another arm
        "moved_share",
        "name",
        # a namespace's dotted path (`NAMESPACE_CREATED`, `NAMESPACE_DROPPED`, `NAMESPACE_RENAMED`)
        "namespace",
        "operation",
        # a saved query's owner: a principal's name, `null` once that principal is deleted
        "owner",
        # a passkey's id (`lakana_core.identity.passkeys`), never its key or credential id
        "passkey_id",
        # how many passkeys an unlink from the identity provider deleted (#32)
        "passkeys_deleted",
        # the personal token a task token was minted with: its public key id, never a secret
        "pat_key_id",
        "path",
        # the client's address and browser of a sign-in, as the server saw them
        "peer",
        # a model pointer's name, such as `champion`
        "pointer",
        "port",
        "principal",
        "principal_id",
        "probe_id",
        "project_version_id",
        # what an OIDC sign-in was for, when not a sign-in (``step_up``, #32)
        "purpose",
        "query_id",
        "ref",
        "repository",
        "requested_by",
        # the client address that started a device sign-in of `lakana login` (#32, PR 3)
        "requested_from",
        "resumed_from_run_id",
        "role",
        # the gitleaks rule a stored credential matched (#561), never the value
        "rule",
        "rule_id",
        "rule_ids",
        "run_as",
        "run_id",
        # whether loading a model version runs code the file carries (format ``pickle``)
        "runs_code",
        # the scope an override changed, and the scopes an access file manages
        "scope",
        "scopes",
        # the name of the secret a connection uses, never a value
        "secret",
        "sha",
        "source_commit",
        # a CI trust rule's opt-in to starting the `on_deploy` jobs of its deploys (#102)
        "start_on_deploy_jobs",
        "storage_root",
        "sub",
        "subject",
        "submitted_by",
        "table",
        "table_id",
        "target",
        "task_run_id",
        # an A/B test's name (`MODEL_AB_TEST_CHANGED`)
        "test",
        "test_id",
        "to",
        "type",
        # an artifact upload's id, withdrawn before its commit (`ARTIFACT_UPLOAD_ABORTED`)
        "upload_id",
        "url",
        "use",
        "user_agent",
        # the column a history write took each version's start from, or "run" for the run clock
        "valid_from",
        "version",
        # how a browser session began: setup, invite, recovery, local, passkey or oidc
        "via",
        # a saved query's visibility: private or everyone
        "visibility",
        "waits_for_run_id",
        # states, outcomes and fixed reasons
        "already_deleted",
        "code",
        "complete",
        "conflict",
        "in_run",
        "is_protected",
        # the grant migration `0080` kept of identical ones, on each other copy's
        # `GRANT_REVOKED` (#673)
        "kept_grant_id",
        "kept_not_restored",
        "kept_reason",
        "kept_restored",
        "kept_unknown",
        # how many namespace grants a namespace rename moved to the new path
        "moved_grants",
        "note",
        "outcome",
        "problem",
        "protected",
        "purge",
        "reason",
        # why a person rebuilt a table (`lakana_core.catalog.rebuild`), on its `TABLE_DROPPED`:
        # one line written for the reviewer of the log, like a break-glass reason
        "rebuild_reason",
        # the scopes an access apply stopped managing
        "released",
        "replaced",
        # the stale link to another issuer that a new link replaced: its `iss` and `sub` (#809)
        "replaces",
        "request_trigger",
        "reset",
        "rows_only",
        "secret_ref_set",
        "shortened",
        # the environments a deploy key was not made in: their secrets are not the caller's
        "skipped",
        # grants a restore left revoked because an identical one is live, each with that one's
        # id (#673)
        "skipped_grants",
        # where a `PAT_REVOKED` came from when not a person: `bootstrap_recovery`
        "source",
        "state",
        "status",
        "stopped",
        "trigger",
        "unchecked",
        "view",
        "why",
        # counts, sizes and times
        "after",
        # whether a passkey is synced (its counters when disabled: stored_, presented_count)
        "backup_eligible",
        "before",
        "bytes",
        "bytes_after",
        "bytes_before",
        "bytes_deleted",
        "claimed_at",
        "closed_missing",
        "count",
        "counts",
        "created",
        "days",
        "deleted_at",
        "diff",
        "distinct_others",
        "dropped_at",
        "dry_run",
        "expires_at",
        "file_count",
        "files",
        "files_after",
        "files_before",
        "files_deleted",
        # the first record of the identity provider's issuer on a database, which has no
        # `before` (#809)
        "first_record",
        "freed_files",
        "keep_days",
        "keep_last",
        "kept",
        "label_new_length",
        "label_old_length",
        "merged",
        "missed",
        "more_locations",
        "new_length",
        # a personal access token issued without expiry, which the token policy allowed (#517)
        "no_expiry",
        "old_length",
        "older_than_days",
        "on",
        "others_shown",
        "presented_count",
        "preview",
        "previous",
        "previous_credential_secret",
        "previous_days",
        "purge_after",
        "removed",
        # the new dotted name of a renamed namespace or table (`NAMESPACE_RENAMED`, `TABLE_RENAMED`)
        "renamed_to",
        "restored_policies",
        "retention",
        "retention_cleared",
        "revoked_grants",
        "revoked_policies",
        "row_count",
        "rows",
        "rows_inserted",
        "rows_shown",
        "rows_updated",
        "run_started_at",
        "scheduled_for",
        "sessions_ended",
        "size_bytes",
        "snapshot_id",
        "snapshots_expired",
        "stored_count",
        "suppressed",
        "tables",
        "tables_touched",
        "tables_without_tombstone",
        "tags_removed",
        "tasks",
        # how many personal tokens an unlink from the identity provider revoked (#32)
        "tokens_revoked",
        "versions",
        "versions_closed",
        "versions_filled",
        "versions_opened",
        # settings and changes
        "approved_options",
        # policy kinds, ids and column names of a write's schema change, never an expression
        "broken_policies",
        "changed",
        # the columns a history write added (#426), names only
        "columns_added",
        "filters",
        # an external table's file format: parquet, csv or json
        "format",
        "options_keys",
        "schema_after",
        "schema_before",
        "schema_diff",
        "targeting_key",
    }
)
"""The fields every reader of the audit log sees: names, ids, counts, times and fixed reasons.

A field name means the same in every event that has it. A field that is content in some event
type is listed in `CONTENT_FIELDS` for it and never here.
"""


class UnclassifiedAuditFieldWarning(UserWarning):
    """An audit event was written with a field that neither list classifies.

    The field is stored as given and hidden like content from a reader without
    `READ_QUERY_TEXT`. Add it to `CONTENT_FIELDS` or `SHOWN_FIELDS`.
    """


_HEX_DIGEST = re.compile(r"[0-9a-f]{64}")

_QUERY_TEXT: str = "full"
"""What a new `QUERY_COMPLETED` stores of its SQL text; set once by `install_query_text`."""


def install_query_text(mode: str) -> None:
    """Set what this process's new `QUERY_COMPLETED` events store of their SQL text.

    The server and the worker call it once at start with `LAKANA_AUDIT__QUERY_TEXT`.

    Parameters
    ----------
    mode
        ``full``, ``hash`` or ``off`` (`lakana_core.config.AuditConfig`, which validates it).

    Raises
    ------
    ValueError
        If `mode` is not one of `QUERY_TEXT_MODES`.
    """
    global _QUERY_TEXT
    if mode not in QUERY_TEXT_MODES:
        raise ValueError(f"The query text mode must be full, hash or off, not {mode!r}.")
    _QUERY_TEXT = mode


def fingerprint(text: str) -> dict[str, object]:
    """Describe a text by its SHA-256 and length, without the text.

    The same text always gives the same fingerprint, so a reader can tell that two events hold
    the same query; it is not a secret: who guesses the exact text can confirm the guess.

    Parameters
    ----------
    text
        The text.

    Returns
    -------
    dict
        ``{"sha256": <hex of its UTF-8 bytes>, "length": <characters>}``.
    """
    return {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "length": len(text)}


def stored_query_text(sql: str) -> str | dict[str, object] | None:
    """Give what a new `QUERY_COMPLETED` event stores of a query's text.

    Parameters
    ----------
    sql
        The query's text.

    Returns
    -------
    str or dict or None
        The text (``full``), its `fingerprint` (``hash``), or `None` (``off``), by the mode
        `install_query_text` set.
    """
    if _QUERY_TEXT == "full":
        return sql
    if _QUERY_TEXT == "hash":
        return fingerprint(sql)
    return None


def _is_fingerprint(value: object) -> bool:
    """Say whether a stored value is already a `fingerprint`.

    Parameters
    ----------
    value
        A value from an event's detail.

    Returns
    -------
    bool
        `True` for a dict of exactly ``sha256`` (64 hexadecimal digits) and ``length`` (a whole
        number), which can carry no text.
    """
    if not isinstance(value, dict) or set(value) != {"sha256", "length"}:
        return False
    digest, length = value["sha256"], value["length"]
    return (
        isinstance(digest, str)
        and _HEX_DIGEST.fullmatch(digest) is not None
        and isinstance(length, int)
        and not isinstance(length, bool)
    )


def unclassified_fields(event_type: AuditEventType, detail: Mapping[str, object]) -> list[str]:
    """Name the fields of a detail that neither list classifies.

    Parameters
    ----------
    event_type
        The event's type.
    detail
        Its detail.

    Returns
    -------
    list of str
        The field names in neither `CONTENT_FIELDS[event_type]` nor `SHOWN_FIELDS`, sorted.
    """
    content = CONTENT_FIELDS.get(event_type, {})
    return sorted(key for key in detail if key not in content and key not in SHOWN_FIELDS)


def warn_unclassified(event_type: AuditEventType, detail: Mapping[str, object]) -> None:
    """Warn about the fields of a new event that neither list classifies.

    Parameters
    ----------
    event_type
        The event's type.
    detail
        Its detail.
    """
    unknown = unclassified_fields(event_type, detail)
    if unknown:
        warnings.warn(
            f"The audit event {event_type.value} has fields that are neither content nor shown: "
            f"{unknown}. Add each to CONTENT_FIELDS or SHOWN_FIELDS in "
            "lakana_core.audit.content; until then a reader without READ_QUERY_TEXT sees none of "
            "their values.",
            UnclassifiedAuditFieldWarning,
            stacklevel=3,
        )


def hidden_fields(event_type: AuditEventType, detail: Mapping[str, object]) -> dict[str, Hiding]:
    """Say which fields of another principal's event a reader without the right must not see.

    Parameters
    ----------
    event_type
        The event's type.
    detail
        Its detail.

    Returns
    -------
    dict
        Each content field the detail has, with its `Hiding`, and every field that is not
        classified, as `Hiding.WITHHELD`.
    """
    content = CONTENT_FIELDS.get(event_type, {})
    return {
        key: content.get(key, Hiding.WITHHELD)
        for key in sorted(detail)
        if key in content or key not in SHOWN_FIELDS
    }


def shown_detail(detail: Mapping[str, object], hidden: Mapping[str, Hiding]) -> dict[str, object]:
    """Copy a detail for a reader, with each hidden field replaced as its `Hiding` says.

    The copy is deep, so changing the answer never changes the stored row. A hidden value that
    is `None` (nothing was stored) stays `None`. A `Hiding.FINGERPRINT` value that is already a
    fingerprint (stored with ``LAKANA_AUDIT__QUERY_TEXT=hash``) stays as it is; any other is
    fingerprinted, as its JSON when it is not text. A `Hiding.WITHHELD` value always becomes
    `WITHHELD`, whatever was stored.

    Parameters
    ----------
    detail
        The stored detail.
    hidden
        The fields to hide and how (`hidden_fields`), or none.

    Returns
    -------
    dict
        The detail to show.
    """
    shown = copy.deepcopy(dict(detail))
    for key, hiding in hidden.items():
        value = shown[key]
        if value is None:
            continue
        if hiding is Hiding.WITHHELD:
            shown[key] = dict(WITHHELD)
        elif not _is_fingerprint(value):
            text = (
                value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)
            )
            shown[key] = fingerprint(text)
    return shown
