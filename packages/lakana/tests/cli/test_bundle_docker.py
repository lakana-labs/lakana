"""Tests for what `lakana bundle upgrade` takes from Docker, cosign and GitHub."""

from __future__ import annotations

import base64
import io
import json
import os
import re
import tarfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from lakana.cli._filelock import locked, try_lock
from lakana.cli._state import CliError
from lakana.cli.deploy import _docker, _verify
from lakana.cli.deploy._docker import Compose, Files, Result

LAKANA = "ghcr.io/lakana-labs/lakana"
IMAGE, TASK = f"{LAKANA}:0.28.0", f"{LAKANA}-task:0.28.0-py3.14"
DIGEST = "sha256:" + "a" * 64
WRONG = "Error: failed to verify certificate identity: no matching CertificateIdentity found"
FINE = Result(0, "", "Verified OK")
OFFLINE = "Error: setting trusted material: failed to load metadata: tuf refresh failed"


def _program(directory: Path, text: str) -> str:
    """Write a program in shell.

    Parameters
    ----------
    directory
        Where.
    text
        Its lines.

    Returns
    -------
    str
        Its path.
    """
    path = directory / "docker"
    path.write_text(f"#!/bin/sh\n{text}\n")
    path.chmod(0o700)
    return str(path)


def _statement(name: str, digest: str = DIGEST, commit: str = "c1") -> dict[str, Any]:
    """Make a signed bundle, as far as this side of cosign reads it.

    Parameters
    ----------
    name
        The image's name in it.
    digest
        The digest in it.
    commit
        The commit in it.

    Returns
    -------
    dict
        The bundle.
    """
    said = {
        "subject": [{"name": name, "digest": {"sha256": digest.removeprefix("sha256:")}}],
        "predicate": {
            "buildDefinition": {"resolvedDependencies": [{"digest": {"gitCommit": commit}}]}
        },
    }
    payload = base64.b64encode(json.dumps(said).encode()).decode()
    return {"dsseEnvelope": {"payload": payload}}


def _answer(*bundles: object) -> bytes:
    """Make GitHub's answer.

    Parameters
    ----------
    *bundles
        The signed bundles.

    Returns
    -------
    bytes
        The body.
    """
    return json.dumps({"attestations": [{"bundle": bundle} for bundle in bundles]}).encode()


def _verified(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answers: Callable[[str], bytes | None],
    cosign: Result = FINE,
    pulled: Result = FINE,
    digests: str | None = None,
    given: list[bytes] | None = None,
) -> list[str]:
    """Check a Lakana image and a task image, whose digests are all `a` and all `b`.

    Parameters
    ----------
    tmp_path
        A directory.
    monkeypatch
        Pytest's patcher.
    answers
        GitHub.
    cosign
        How cosign ends.
    pulled
        How the pull of cosign's image ends.
    digests
        What Docker says about the images, in place of their digests.
    given
        Takes the archives that are copied into cosign's container.

    Returns
    -------
    list of str
        The command lines.
    """
    calls = []

    def run(args: list[str], stdin: bytes | None = None, **kwargs: object) -> Result:
        """Stand in for the program.

        Parameters
        ----------
        args
            The command line.
        stdin
            What it reads.
        **kwargs
            The rest.

        Returns
        -------
        Result
            Its end.
        """
        calls.append(" ".join(args))
        if args[1] == "create":
            return Result(0, "c" * 64 + "\n", "")
        if args[1] == "cp":
            if given is not None:
                given.append(stdin or b"")
            return FINE
        if "pull" in args:
            return pulled
        if "inspect" in args:
            digest = "sha256:" + ("b" if "-task" in args[-1] else "a") * 64
            named = json.dumps([f"mirror.example/x@{digest}"])
            return Result(0, digests if digests is not None else named, "")
        return cosign

    monkeypatch.setattr(_docker, "run_program", run)
    _verify.verify_images(
        Compose("docker", tmp_path, tmp_path / "no-pull"), IMAGE, (TASK,), answers
    )
    return calls


def _right(digest: str) -> bytes:
    """Answer as GitHub does for both images of one release.

    Parameters
    ----------
    digest
        The digest.

    Returns
    -------
    bytes
        The body.
    """
    return _answer(_statement(LAKANA + ("-task" if "b" in digest else ""), digest))


def test_images_of_one_release_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cosign gets the exact signer and digest, and neither a volume nor the Docker socket."""
    monkeypatch.setenv("HTTPS_PROXY", "http://u:hunter2@proxy.example:3128")
    given: list[bytes] = []
    calls = _verified(tmp_path, monkeypatch, _right, given=given)
    checks = [call for call in calls if "verify-blob-attestation" in call]
    assert len(checks) == 2
    assert f"--digest {'a' * 64} " in checks[0]
    assert f"--certificate-identity {_verify.WORKFLOW} " in checks[0]
    assert re.search(r" ghcr\.io/sigstore/cosign/cosign:\S+@sha256:[0-9a-f]{64} ", checks[0])
    assert not re.search(r" (-v|--volume|--mount|--privileged|--network)\b", checks[0])
    assert "docker.sock" not in checks[0]
    # Docker fails with it on some hosts, such as one with Docker from snap: tried for real.
    assert "no-new-privileges" not in checks[0]
    assert "--user 65532:65532 --cap-drop ALL" in checks[0]
    assert " -e HTTPS_PROXY " in checks[0]
    assert "hunter2" not in " ".join(calls)
    # A file, because cosign reads it twice: from a pipe it is empty the second time.
    with tarfile.open(fileobj=io.BytesIO(given[0])) as archive:
        held = archive.extractfile("bundle.json")
        assert held is not None
        assert json.load(held) == _statement(LAKANA)
    assert " --bundle /bundle.json " in checks[0]
    assert calls.count(f"docker rm --force {'c' * 64}") == 2


def test_a_cosign_that_does_not_answer_is_no_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a name server it tries for longer than the command waits; its container goes."""
    calls: list[str] = []

    def run(args: list[str], **kwargs: object) -> Result:
        """Stand in for Docker.

        Parameters
        ----------
        args
            The command line.
        **kwargs
            The rest.

        Returns
        -------
        Result
            Its end.

        Raises
        ------
        CliError
            When cosign is started.
        """
        calls.append(" ".join(args))
        if args[1] == "start":
            raise CliError("docker did not answer", 14, kind="Timeout")
        if args[1] == "create":
            return Result(0, "c" * 64, "")
        return Result(0, json.dumps([f"x@{DIGEST}"]), "")

    monkeypatch.setattr(_docker, "run_program", run)
    docker = Compose("docker", tmp_path, tmp_path / "no-pull")
    with pytest.raises(CliError, match="did not answer in time") as caught:
        _verify.verify_images(docker, IMAGE, (TASK,), _right)
    assert caught.value.kind == "VerificationUnavailable"
    assert calls[-1] == f"docker rm --force {'c' * 64}"


@pytest.mark.parametrize(
    ("answers", "cosign", "words"),
    [
        (_right, Result(1, "", WRONG), "not that of Lakana's release workflow"),
        (lambda digest: _answer(_statement("ghcr.io/evil/x", digest)), None, "another image"),
        (lambda digest: _answer(_statement(LAKANA, "sha256:" + "f" * 64)), None, "another image"),
        (
            lambda digest: _answer({"dsseEnvelope": {"payload": "e30="}}),
            None,
            "another image",
        ),
        (
            lambda digest: _answer(
                _statement(LAKANA + ("-task" if "b" in digest else ""), digest, digest)
            ),
            None,
            "another commit",
        ),
    ],
)
def test_a_wrong_image_is_called_wrong(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answers: Callable[[str], bytes],
    cosign: Result | None,
    words: str,
) -> None:
    """Another signer, another name, another digest, and a task image of another commit."""
    with pytest.raises(CliError, match=words) as caught:
        _verified(tmp_path, monkeypatch, answers, cosign or FINE)
    assert (caught.value.kind, caught.value.exit_code) == ("VerificationFailed", 13)
    assert str(caught.value).startswith("DO NOT USE")


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ({"cosign": Result(1, "", OFFLINE)}, "cosign did not get that far"),
        ({"pulled": Result(1, "", "no route to host")}, "no route to host"),
        ({"digests": "[]"}, "not pulled from a registry"),
        ({"digests": "nonsense"}, "not pulled from a registry"),
        ({"answers": lambda digest: None}, "knows no signature"),
        ({"answers": lambda digest: _answer(None)}, "knows no signature"),
        ({"answers": lambda digest: b"[]"}, "cannot be read"),
    ],
)
def test_what_cannot_be_checked_is_not_called_wrong(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changes: dict[str, Any], words: str
) -> None:
    """It stops as well, and names the one way past it."""
    with pytest.raises(CliError, match=words) as caught:
        _verified(tmp_path, monkeypatch, changes.pop("answers", _right), **changes)
    assert caught.value.kind == "VerificationUnavailable"
    assert "--skip-verification" in str(caught.value.hint)


@pytest.mark.parametrize(
    ("status", "body", "words"),
    [
        (403, b"", "in an hour"),
        (302, b"", "status 302"),
        (200, b"x" * (_verify._MOST_BYTES + 1), "too large"),
        (0, b"", "ConnectError"),
    ],
)
def test_github_does_not_answer_as_it_should(status: int, body: bytes, words: str) -> None:
    """Refused, redirected, endless or not there."""

    def handle(request: httpx.Request) -> httpx.Response:
        """Answer.

        Parameters
        ----------
        request
            The request.

        Returns
        -------
        httpx.Response
            The answer.

        Raises
        ------
        httpx.ConnectError
            For status 0.
        """
        if not status:
            raise httpx.ConnectError("refused")
        return httpx.Response(status, content=body, headers={"Location": "https://x.example/"})

    client = httpx.Client(transport=httpx.MockTransport(handle))
    with pytest.raises(CliError, match=words):
        _verify.fetch_attestations(DIGEST, client)


def test_github_is_asked_for_the_digest_and_told_nothing_else() -> None:
    """One request without a token; 404 means that nothing is known."""
    asked: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        """Note the request.

        Parameters
        ----------
        request
            The request.

        Returns
        -------
        httpx.Response
            The answer.
        """
        asked.append(request)
        return httpx.Response(200 if len(asked) == 1 else 404, content=b"{}")

    transport = httpx.MockTransport(handle)
    answers = [_verify.fetch_attestations(DIGEST, httpx.Client(transport=transport)) for _ in "ab"]
    assert answers == [b"{}", None]
    assert str(asked[0].url) == (
        f"https://api.github.com/repos/lakana-labs/lakana/attestations/{DIGEST}"
    )
    assert asked[0].headers["user-agent"] == "lakana"
    assert "authorization" not in asked[0].headers


# Programs


def test_a_program_gets_its_input_and_its_output_comes_back(tmp_path: Path) -> None:
    """In pieces for a sink; bytes that are no text do no harm."""
    path = _program(tmp_path, "cat; printf 'a\\377' ; echo problem >&2; exit 3")
    env = dict(os.environ)
    assert _docker.run_program([path], cwd=tmp_path, env=env, stdin=b"in ") == Result(
        3, "in a\ufffd", "problem\n"
    )
    taken: list[bytes] = []
    ended = _docker.run_program([path], cwd=tmp_path, env=env, sink=taken.append)
    assert (b"".join(taken), ended) == (b"a\xff", Result(3, "", "problem\n"))


def test_a_sink_that_fails_ends_the_program(tmp_path: Path) -> None:
    """Such as a full disk: the program does not go on writing to nobody."""

    def full(chunk: bytes) -> None:
        """Fail.

        Parameters
        ----------
        chunk
            A piece.

        Raises
        ------
        OSError
            Always.
        """
        raise OSError(28, "No space left on device")

    path = _program(tmp_path, "echo start; exec sleep 60")
    with pytest.raises(OSError, match="No space"):
        _docker.run_program([path], cwd=tmp_path, env=dict(os.environ), sink=full)


def test_a_program_that_does_not_answer_is_not_waited_for(tmp_path: Path) -> None:
    """The message names the program."""
    path = _program(tmp_path, "exec sleep 60")
    with pytest.raises(CliError, match="docker did not answer") as caught:
        _docker.run_program([path], cwd=tmp_path, env=dict(os.environ), timeout=0.05)
    assert caught.value.exit_code == 14


@pytest.mark.parametrize(
    ("text", "words"),
    [
        (None, "not installed"),
        ("echo 'Cannot connect' >&2; exit 1", "Cannot connect"),
        ('[ "$1" = version ] || echo 2.23.9', "2.24"),
        ('[ "$1" = version ]', "2.24"),
        ("echo v5.7.2", None),
    ],
)
def test_docker_must_be_there_and_new_enough(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str | None, words: str | None
) -> None:
    """Exit 3, as for every missing program."""
    monkeypatch.setenv("PATH", str(tmp_path))
    if text is not None:
        _program(tmp_path, text)
    if words is None:
        assert _docker.docker_path() == str(tmp_path / "docker")
        return
    with pytest.raises(CliError, match=re.escape(words)) as caught:
        _docker.docker_path()
    assert caught.value.exit_code == 3


@pytest.mark.parametrize(
    "answer",
    [
        "",
        "[]",
        '{"name": "lakana"}',
        '{"name": "a b; rm", "services": {"x": {}}}',
        '{"name": 7, "services": {"x": {}}}',
    ],
)
def test_a_bundle_compose_cannot_read_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    """Also one whose project name could pass for something else in a command."""
    monkeypatch.setattr(_docker, "run_program", lambda *args, **kwargs: Result(0, answer, ""))
    with pytest.raises(CliError, match="cannot read the bundle"):
        Compose("docker", tmp_path, tmp_path / "no-pull").config()


@pytest.mark.parametrize("sink", [None, lambda _: None])
def test_what_a_killed_command_leaves_running_keeps_the_lock(
    tmp_path: Path, sink: Callable[[bytes], object] | None
) -> None:
    """The next upgrade must not look at the database while a migration may still start."""
    os.mkfifo(tmp_path / "end")
    path = _program(tmp_path, "(exec > left 2>&1; read x < end) &")
    lock = tmp_path / "lock"
    with try_lock(lock) as mine:
        docker = Compose(path, tmp_path, tmp_path / "no-pull", mine)
        assert docker.run("compose", "run", "migrate", sink=sink).code == 0
    with try_lock(lock) as second:
        assert second is None
    (tmp_path / "end").write_text("now\n")
    with locked(lock, timeout=5):
        pass


def test_odd_answers_about_containers_do_no_harm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing and mistyped parts count as absent, and only ids are given back to Docker."""
    calls: list[list[str]] = []

    def run(args: list[str], **kwargs: object) -> Result:
        """Stand in for Docker.

        Parameters
        ----------
        args
            The command line.
        **kwargs
            The rest.

        Returns
        -------
        Result
            Its end.
        """
        calls.append(args)
        if "ps" in args:
            return Result(0, f"{'a' * 64}\n--format\n", "")
        return Result(0, '[7, {"Config": {"Labels": []}, "NetworkSettings": {"Networks": 1}}]', "")

    monkeypatch.setattr(_docker, "run_program", run)
    found = Compose("docker", tmp_path, tmp_path / "no-pull").containers("lakana")
    assert [(one.service, one.running, one.addresses) for one in found] == [
        ("None", False, frozenset())
    ] * 2
    assert calls[1][1:] == ["container", "inspect", "a" * 64]


def test_the_override_file_counts_with_the_new_files_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Named files switch off Compose's own search for it."""
    calls: list[list[str]] = []
    monkeypatch.setattr(
        _docker, "run_program", lambda args, **kwargs: calls.append(args) or Result(0, "", "")
    )
    (tmp_path / "compose.override.yaml").touch()
    files = Files(tmp_path / "e", tmp_path / "c")
    Compose("docker", tmp_path, tmp_path / "no-pull").compose("ps", files=files)
    assert calls[0][-5:] == [
        *("-f", str(tmp_path / "c"), "-f", str(tmp_path / "compose.override.yaml")),
        "ps",
    ]


def test_nothing_is_pulled_or_built_by_a_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The file that forbids it comes after the override file, and `up` has options for it."""
    calls: list[str] = []
    monkeypatch.setattr(
        _docker,
        "run_program",
        lambda args, **kwargs: calls.append(" ".join(args)) or Result(0, "", ""),
    )
    (tmp_path / "compose.override.yaml").touch()
    docker = Compose("docker", tmp_path, tmp_path / "no-pull")
    docker.compose("run", "--rm", "migrate")
    docker.compose("up", "-d")
    docker.run("run", "--rm", "x")
    assert calls == [
        f"docker compose --progress quiet --project-directory {tmp_path} "
        f"--env-file {tmp_path}/.env "
        f"-f {tmp_path}/compose.yaml -f {tmp_path}/compose.override.yaml -f {tmp_path}/no-pull "
        "run --rm migrate",
        "docker compose --progress quiet up --pull never --no-build -d",
        "docker run --pull never --rm x",
    ]


@pytest.mark.parametrize(
    ("service", "limits"),
    [
        ({"mem_limit": "268435456", "deploy": {"replicas": 0, "resources": {}}}, ("268435456", 0)),
        (
            {"scale": 2, "deploy": {"replicas": 2, "resources": {"limits": {"memory": "7"}}}},
            ("7", 2),
        ),
        ({}, ("", 1)),
    ],
)
def test_the_memory_and_number_of_containers(
    service: dict[str, Any], limits: tuple[str, int]
) -> None:
    """As `docker compose config` 5.7 writes them."""
    assert _docker.Config("x", {"worker": service}).limits("worker") == limits
