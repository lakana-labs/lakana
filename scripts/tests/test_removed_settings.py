"""The three copies of the refused setting names agree, and no settings model reads one."""

import inspect

import pytest

import lakana.cli._removed_settings as cli
import lakana_core.removed_settings as core
import lakana_worker.launcher.removed_settings as launcher
from lakana_core.config import Settings as WorkerSettings
from lakana_server.configuration import setting_names
from lakana_server.settings import Settings as ServerSettings


def test_the_three_tables_and_their_messages_agree() -> None:
    """No package may import another here, so the copies are held together by this test."""
    assert dict(cli.REMOVED_SETTINGS) == dict(core.REMOVED_SETTINGS)
    assert dict(launcher.REMOVED_SETTINGS) == dict(core.REMOVED_SETTINGS)
    assert dict(cli.REMOVED_GROUPS) == dict(core.REMOVED_GROUPS)
    assert dict(launcher.REMOVED_GROUPS) == dict(core.REMOVED_GROUPS)
    texts = {inspect.getsource(module.removed_settings_problem) for module in (cli, core, launcher)}
    assert len(texts) == 1


def test_no_old_name_is_read_and_every_new_name_is_a_setting() -> None:
    """The message must not send anyone to a name nothing reads."""
    read = {*setting_names(ServerSettings), *setting_names(WorkerSettings)}
    elsewhere = {
        "LAKANA_PUBLISHED_ADDRESS",
        "LAKANA_LAUNCHER__EGRESS_REFUSED",
        "LAKANA_LAUNCHER__INGESTION_ROOTS",
        "LAKANA_EGRESS__UPSTREAM_PROXY",
    }
    assert not read & set(core.REMOVED_SETTINGS)
    assert set(core.REMOVED_SETTINGS.values()) - read == elsewhere
    assert {new for text in core.REMOVED_GROUPS.values() for new in text.split(" and ")} <= read


def test_every_group_of_an_old_name_is_refused_as_a_whole() -> None:
    """A group that is gone was read as one JSON value too; one that is left still is."""
    read = {name.split("__")[0] for name in setting_names(ServerSettings)}
    groups = {name.split("__")[0] for name in core.REMOVED_SETTINGS if "__" in name}
    assert groups - read == set(core.REMOVED_GROUPS)


@pytest.mark.parametrize("group", sorted(core.REMOVED_GROUPS))
def test_a_group_is_refused_as_json_and_with_any_name_below_it(group: str) -> None:
    for name in (group, group.lower(), f"{group}__ANYTHING"):
        problem = core.removed_settings_problem({name: '{"a": "a-secret-value"}'})
        assert problem is not None
        assert f"set each value on its own, as {core.REMOVED_GROUPS[group]}." in problem
        assert "same value" not in problem
        assert "a-secret-value" not in problem
