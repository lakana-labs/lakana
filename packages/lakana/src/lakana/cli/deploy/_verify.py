"""Check that images are the ones Lakana's release workflow built.

Every published image has a build provenance attestation: a statement that names the image's digest,
the repository, the workflow and the commit, signed by the workflow through Sigstore. GitHub hands
it out to everybody. Three things are checked:

1. The signature, by cosign, which runs in a container without a socket, a volume or a right: the
   statement was signed by `WORKFLOW` and names this digest.
2. The statement is about the image it is taken for: the Lakana image or a task image.
3. All images come from one commit. The statement does not name the release, so the caller reads
   the version inside the Lakana image; the commit ties the task images, which hold no version, to
   it.

An answer that something is wrong and "could not be checked" read differently, and both stop.
"""

from __future__ import annotations

import base64
import io
import json
import re
import tarfile
from collections.abc import Callable, Mapping
from importlib.resources import files
from typing import Any

import httpx

from lakana.cli import _output
from lakana.cli._exit_codes import NOT_OK_EXIT_CODE
from lakana.cli._state import CliError
from lakana.cli.deploy._docker import Compose, Result
from lakana.cli.deploy._init import IMAGE_REPOSITORY, TASK_IMAGE_SUFFIX

REPOSITORY = "lakana-labs/lakana"
WORKFLOW = f"https://github.com/{REPOSITORY}/.github/workflows/release.yml@refs/heads/main"
"""Who must have signed: the release workflow, on the main branch."""
ISSUER = "https://token.actions.githubusercontent.com"
PROVENANCE = "https://slsa.dev/provenance/v1"

_ATTESTATIONS = f"https://api.github.com/repos/{REPOSITORY}/attestations/"
_MOST_BYTES = 4 * 1024 * 1024
_MOST_STATEMENTS = 5
_PROXIES = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy")
"""Given to cosign by name alone, so that no password of a proxy is an argument."""
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_FROM = re.compile(r"^FROM (\S+@sha256:[0-9a-f]{64})$", re.MULTILINE)
_WAY_ON = (
    "--skip-verification goes on without this check: only for images you built or checked yourself"
)

Fetch = Callable[[str], bytes | None]
"""Gives GitHub's answer about a digest; None when it knows no attestation."""


def cosign_image() -> str:
    """Name the image of cosign, by tag and digest.

    Returns
    -------
    str
        The image in the `FROM` line of `cosign/Dockerfile`, which Dependabot renews.
    """
    text = files("lakana.cli.deploy").joinpath("cosign", "Dockerfile").read_text("utf-8")
    found = _FROM.findall(text)
    assert len(found) == 1  # nosec B101 -- a file of this package; a test holds it to this
    return found[0]


def unchecked(why: str) -> CliError:
    """Say that an image could not be checked.

    Parameters
    ----------
    why
        The reason, safe to show.

    Returns
    -------
    CliError
        The error (exit 13).
    """
    return CliError(
        f"Could not verify the images: {why}.",
        NOT_OK_EXIT_CODE,
        kind="VerificationUnavailable",
        hint=_WAY_ON,
    )


def refused(image: str, why: str) -> CliError:
    """Say that an image is not what it should be.

    Parameters
    ----------
    image
        The image.
    why
        What is wrong, safe to show.

    Returns
    -------
    CliError
        The error (exit 13).
    """
    return CliError(
        f"DO NOT USE {_output.inline(image)}: {why}. It is not the image Lakana published for "
        "this release.",
        NOT_OK_EXIT_CODE,
        kind="VerificationFailed",
        hint="find out where the image came from (a mirror, a proxy, a local build) before you "
        "go on; if it came from ghcr.io, tell the project: https://github.com/lakana-labs/lakana/security",
    )


def fetch_attestations(digest: str, client: httpx.Client | None = None) -> bytes | None:
    """Ask GitHub for the attestations of an image. No sign-in is needed, and none is sent.

    Parameters
    ----------
    digest
        The image's digest.
    client
        The HTTP client, for tests.

    Returns
    -------
    bytes or None
        The answer; None when GitHub has none for this digest.

    Raises
    ------
    CliError
        When GitHub does not answer, or not with 200 or 404 (exit 13).
    """
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "lakana"}
    try:
        with (
            client or httpx.Client(timeout=20.0) as http,
            http.stream("GET", _ATTESTATIONS + digest, headers=headers) as answer,
        ):
            if answer.status_code == 404:
                return None
            if answer.status_code in (403, 429):
                error = unchecked(
                    "api.github.com refuses more questions from this address for now (it allows "
                    "60 in an hour); try again in an hour"
                )
                raise error
            if answer.status_code != 200:
                error = unchecked(f"api.github.com answered with status {answer.status_code}")
                raise error
            data = b""
            for chunk in answer.iter_bytes():
                data += chunk
                if len(data) > _MOST_BYTES:
                    error = unchecked("the answer of api.github.com is too large")
                    raise error
            return data
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        error = unchecked(f"api.github.com cannot be reached ({type(exc).__name__})")
        raise error from None


def _statements(answer: bytes) -> list[dict[str, Any]]:
    """Take the signed bundles out of GitHub's answer.

    Parameters
    ----------
    answer
        The answer.

    Returns
    -------
    list of dict
        At most `_MOST_STATEMENTS` bundles.
    """
    try:
        found = json.loads(answer)["attestations"]
        bundles = [one["bundle"] for one in found[:_MOST_STATEMENTS]]
    except (ValueError, KeyError, TypeError, RecursionError):
        error = unchecked("the answer of api.github.com cannot be read")
        raise error from None
    return [bundle for bundle in bundles if isinstance(bundle, dict)]


def _signed_by_lakana(docker: Compose, digest: str, bundle: Mapping[str, Any]) -> Result:
    """Let cosign check one signature.

    Parameters
    ----------
    docker
        Docker.
    digest
        The digest the statement must name.
    bundle
        The signed statement.

    Returns
    -------
    Result
        Exit code 0 when it is right.

    Raises
    ------
    CliError
        When Docker fails in a way that is no answer.
    """
    given = [part for name in _PROXIES if name in docker.env for part in ("-e", name)]
    # cosign reads the statement twice, so it cannot come through a pipe. It is copied into the
    # container, for which that must be writable; a volume would need a path the daemon can see.
    made = docker.run(
        *("create", "--rm", "--user", "65532:65532", "--cap-drop", "ALL"),
        *("--tmpfs", "/tmp:rw,noexec,nosuid,mode=1777", "-e", "HOME=/tmp", *given),  # nosec B108 -- inside the container
        *("--memory", "512m", "--pids-limit", "256"),
        *(cosign_image(), "verify-blob-attestation", "--bundle", "/bundle.json"),
        *("--type", PROVENANCE, "--digest", digest.removeprefix("sha256:")),
        *("--digestAlg", "sha256"),
        *("--certificate-identity", WORKFLOW, "--certificate-oidc-issuer", ISSUER),
    )
    container = made.out.strip()
    if made.code != 0 or not re.fullmatch(r"[0-9a-f]{12,64}", container):
        return Result(made.code or 1, "", made.err)
    try:
        copied = docker.run("cp", "-", f"{container}:/", stdin=_packed("bundle.json", bundle))
        return copied if copied.code != 0 else docker.run("start", "--attach", container)
    except CliError as exc:
        if exc.kind != "Timeout":
            raise
        return Result(1, "", "it did not answer in time")
    finally:
        # Gone by itself after it ran; left over when it did not start or did not end.
        docker.run("rm", "--force", container)


def _packed(name: str, content: Mapping[str, Any]) -> bytes:
    """Pack one JSON file, as `docker cp` takes it.

    Parameters
    ----------
    name
        The file's name.
    content
        What it holds.

    Returns
    -------
    bytes
        A tar archive.
    """
    data, packed = json.dumps(content).encode(), io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w") as archive:
        member = tarfile.TarInfo(name)
        member.size, member.mode = len(data), 0o444
        archive.addfile(member, io.BytesIO(data))
    return packed.getvalue()


def _commit(bundle: Mapping[str, Any], name: str, digest: str) -> str | None:
    """Read which commit an image was built from, out of a statement whose signature is right.

    Parameters
    ----------
    bundle
        The signed statement.
    name
        The name of the image the statement must be about.
    digest
        The digest it must name.

    Returns
    -------
    str or None
        The commit; None when the statement is about something else.
    """
    try:
        said = json.loads(base64.b64decode(bundle["dsseEnvelope"]["payload"]))
        about = [(one["name"], one["digest"]["sha256"]) for one in said["subject"]]
        built_from = said["predicate"]["buildDefinition"]["resolvedDependencies"]
        commit = built_from[0]["digest"]["gitCommit"]
    except (ValueError, KeyError, TypeError, IndexError, RecursionError):
        return None
    named = (name, digest.removeprefix("sha256:")) in about
    return commit if named and isinstance(commit, str) else None


def _verify_one(docker: Compose, image: str, name: str, fetch: Fetch) -> str:
    """Check one image.

    Parameters
    ----------
    docker
        Docker.
    image
        The image, by its name on this host.
    name
        The name Lakana publishes it under, which a mirror does not change.
    fetch
        Asks GitHub.

    Returns
    -------
    str
        The commit it was built from.
    """
    listed = docker.run("image", "inspect", "--format", "{{json .RepoDigests}}", image)
    # The digest is what is checked, not where it came from: a mirror keeps it.
    found = (one.rpartition("@")[2] for one in _digests(listed.out))
    digests = [digest for digest in found if _DIGEST.fullmatch(digest)]
    if not digests:
        error = unchecked(
            f"{_output.inline(image)} was not pulled from a registry, so nothing says which "
            "published image it is"
        )
        raise error
    problem = ""
    for digest in digests[:_MOST_STATEMENTS]:
        answer = fetch(digest)
        for bundle in _statements(answer) if answer is not None else []:
            checked = _signed_by_lakana(docker, digest, bundle)
            if checked.code == 0:
                commit = _commit(bundle, name, digest)
                if commit is not None:
                    return commit
                problem = "its signed statement is about another image"
            elif "failed to verify" in checked.err:
                problem = "its signature is not that of Lakana's release workflow"
            else:
                error = unchecked(f"cosign did not get that far:\n{docker.shown(checked.err, 5)}\n")
                raise error
    if problem:
        error = refused(image, problem)
        raise error
    error = unchecked(f"GitHub knows no signature for {_output.inline(image)}")
    raise error


def _digests(out: str) -> list[str]:
    """Read the list of digests Docker names.

    Parameters
    ----------
    out
        A JSON list.

    Returns
    -------
    list of str
        ``name@sha256:...`` items.
    """
    try:
        read = json.loads(out)
    except ValueError:
        return []
    return [one for one in read if isinstance(one, str)] if isinstance(read, list) else []


def verify_images(
    docker: Compose, lakana: str, tasks: tuple[str, ...], fetch: Fetch = fetch_attestations
) -> None:
    """Check the images of one release. Returns only when every one is right.

    Parameters
    ----------
    docker
        Docker.
    lakana
        The Lakana image, already on this host.
    tasks
        The task images, already on this host.
    fetch
        Asks GitHub.

    Raises
    ------
    CliError
        When an image is wrong (`VerificationFailed`) or could not be checked
        (`VerificationUnavailable`); exit 13 for both.
    """
    pulled = docker.run("pull", "--quiet", cosign_image(), timeout=None)
    if pulled.code != 0:
        error = unchecked(f"cosign's image cannot be pulled:\n{docker.shown(pulled.err, 5)}\n")
        raise error
    commit = _verify_one(docker, lakana, IMAGE_REPOSITORY, fetch)
    for task in tasks:
        if _verify_one(docker, task, IMAGE_REPOSITORY + TASK_IMAGE_SUFFIX, fetch) != commit:
            error = refused(task, "it was built from another commit than the Lakana image")
            raise error
