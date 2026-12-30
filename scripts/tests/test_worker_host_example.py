"""The Compose file for a second machine stays in step with the bundle it copies from.

`docs/examples/workers-on-another-host.yaml` repeats services of the bundle's `compose.yaml`. A
change there, such as another volume of the launcher, would leave the example starting and then
failing on somebody's second machine.
"""

from __future__ import annotations

import ipaddress
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from lakana_worker.launcher.egress import forbidden
from lakana_worker.launcher.settings import load_settings

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "docs/examples/workers-on-another-host.yaml"
ENV = ROOT / "docs/examples/workers-on-another-host.env"
FIRST = ROOT / "docs/examples/workers-on-another-host-first.yaml"
BUNDLE = ROOT / "packages/lakana/src/lakana/cli/deploy/compose.yaml"

SHARED = {"LAKANA_DATABASE__URL", "LAKANA_SECRETS__MASTER_KEY"}
"""What every service of the example that opens the database gets."""


def _services(path: Path) -> dict[str, dict[str, Any]]:
    """Read the services of a Compose file.

    Parameters
    ----------
    path
        The file.

    Returns
    -------
    dict of str to dict
        Each service's definition by its name, with YAML merges applied.
    """
    return yaml.safe_load(path.read_text())["services"]


def _plain(value: object) -> str:
    """Write a definition without the messages and defaults of its variables.

    Parameters
    ----------
    value
        A part of a service's definition.

    Returns
    -------
    str
        The same text for `${NAME}`, `${NAME:-default}` and `${NAME:?message}`.
    """
    return re.sub(r"\$\{(\w+):[-?][^}]*\}", r"${\1}", repr(value))


@pytest.mark.parametrize("name", ["launcher", "egress"])
def test_the_launcher_and_the_proxy_are_the_bundles(name: str) -> None:
    example = _services(EXAMPLE)[name]
    assert example.pop("profiles") == ["pipelines"]
    assert _plain(example) == _plain(_services(BUNDLE)[name])


@pytest.mark.parametrize(
    ("name", "bundled"), [("worker", "worker-interactive"), ("worker-pipeline", "worker-pipeline")]
)
def test_a_worker_has_the_limits_settings_and_volumes_of_the_bundles(
    name: str, bundled: str
) -> None:
    example, bundle = _services(EXAMPLE)[name], _services(BUNDLE)[bundled]
    for key in ("command", "stop_grace_period", "mem_limit", "memswap_limit", "healthcheck"):
        assert _plain(example[key]) == _plain(bundle[key])
    settings = {k: v for k, v in example["environment"].items() if k not in SHARED}
    assert settings.pop("LAKANA_RUN__RUNNER", "docker") == "docker"
    assert settings.items() <= bundle["environment"].items()
    assert set(example["volumes"]) - {"./certs:/certs:ro"} <= set(bundle["volumes"])
    if name == "worker-pipeline":
        assert set(bundle["volumes"]) - set(example["volumes"]) == {"./repos:/repos:ro"}


def test_the_server_beside_the_launcher_is_reachable_from_nowhere_else() -> None:
    server = _services(EXAMPLE)["server"]
    assert "ports" not in server and "network_mode" not in server
    assert server["environment"]["LAKANA_UI__ENABLED"] == "false"


def test_the_env_file_fills_every_variable_that_must_be_set() -> None:
    text = EXAMPLE.read_text()
    given = set(re.findall(r"^([A-Z_]+)='", ENV.read_text(), flags=re.MULTILINE))
    assert set(re.findall(r"\$\{([A-Z_]+):\?", text)) <= given
    assert "LAKANA_TASK_IMAGE" in given
    assert given <= set(re.findall(r"\$\{([A-Z_]+)", text))


def _reached(refused: str, addresses: list[str]) -> list[str]:
    """Ask the launcher's own check which addresses a build or a task may still reach.

    Parameters
    ----------
    refused
        The value of `LAKANA_LAUNCHER__EGRESS_REFUSED`.
    addresses
        The addresses to try.

    Returns
    -------
    list of str
        Those that are not refused.
    """
    settings = load_settings(
        {
            "LAKANA_LAUNCHER__STACK": "lakana",
            "LAKANA_LAUNCHER__IMAGES": '{"3.14": "lakana-task:1-py3.14"}',
            "LAKANA_LAUNCHER__EGRESS_REFUSED": refused,
        }
    )
    ranges = frozenset(ipaddress.ip_network(text) for text in settings.egress_refused)
    none: frozenset[Any] = frozenset()
    return [
        a for a in addresses if not forbidden(ipaddress.ip_address(a), none, none, refused=ranges)
    ]


def test_builds_and_tasks_of_the_second_machine_reach_neither_database_nor_store() -> None:
    value = re.search(r"^LAKANA_LAUNCHER__EGRESS_REFUSED='(.*)'$", ENV.read_text(), re.MULTILINE)
    assert value is not None
    machines = [f"10.0.0.{n}" for n in (4, 5, 6, 7)] + ["10.8.0.1", "10.8.0.2"]
    assert _reached(value[1], [*machines, "10.0.0.8"]) == ["10.0.0.8"]


@pytest.mark.parametrize("own", ["", "192.168.1.0/24"])
def test_the_first_machine_refuses_the_vpn_it_publishes_on_whatever_its_env_lists(own: str) -> None:
    services = _services(FIRST)
    value = services["launcher"]["environment"]["LAKANA_LAUNCHER__EGRESS_REFUSED"]
    assert value.count("${") == 1
    value = value.replace("${LAKANA_LAUNCHER__EGRESS_REFUSED:-}", own)
    published = [p.split(":")[0] for s in services.values() for p in s.get("ports", [])]
    assert len(published) == 2
    assert _reached(value, [*published, "10.8.0.2"]) == []


def test_a_second_machine_does_not_start_without_the_list_of_refused_addresses() -> None:
    launcher = _services(EXAMPLE)["launcher"]["environment"]
    assert launcher["LAKANA_LAUNCHER__EGRESS_REFUSED"].startswith(
        "${LAKANA_LAUNCHER__EGRESS_REFUSED:?"
    )
