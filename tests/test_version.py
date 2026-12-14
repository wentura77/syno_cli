"""Проверка версии и точек входа без доступа к профилям и NAS."""

import runpy
import tomllib
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

import syno_cli
from syno_cli._version import _resolve_version
from syno_cli.commands.main import app


def test_version_without_connection() -> None:
    """Версии CLI и SDK совпадают с проектом даже без корректных настроек подключения."""
    project = Path(__file__).resolve().parents[1] / "pyproject.toml"
    with project.open("rb") as stream:
        expected = tomllib.load(stream)["project"]["version"]
    assert syno_cli.__version__ == expected
    with (
        patch("syno_cli.commands.connection.SynoDSM") as client,
        patch("syno_cli.commands.connection.ProfileStore") as store,
        patch("typer.prompt") as prompt,
    ):
        result = CliRunner().invoke(
            app, ["--otp", "--version"], env={"SYNO_PROFILE": "!", "SYNO_PORT": "invalid"}
        )
    assert result.exit_code == 0 and not result.stderr
    assert result.stdout == f"syno_cli {expected}\n"
    client.assert_not_called()
    store.assert_not_called()
    prompt.assert_not_called()


def test_source_before_editable_metadata(tmp_path: Path) -> None:
    """В рабочем дереве приоритет у версии проекта после переключения ветки."""
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "syno-cli"\nversion = "1.2.3"\n', encoding="utf-8"
    )
    with patch("syno_cli._version.version", return_value="0.1.0") as metadata:
        assert _resolve_version(tmp_path) == "1.2.3"
    metadata.assert_not_called()


@pytest.mark.parametrize(
    "content",
    [
        None,
        "[project",
        '[project]\nname = "other"\nversion = "4.5.6"',
        '[project]\nname = "syno-cli"\nversion = 1',
        '[project]\nname = "syno-cli"\nversion = "bad\\nvalue"',
    ],
)
def test_installed_version(tmp_path: Path, content: str | None) -> None:
    """Посторонние или повреждённые настройки не меняют версию дистрибутива."""
    if content is not None:
        (tmp_path / "pyproject.toml").write_text(content, encoding="utf-8")
    with patch("syno_cli._version.version", return_value="2.1.0") as metadata:
        assert _resolve_version(tmp_path) == "2.1.0"
    metadata.assert_called_once_with("syno-cli")


def test_unpacked_without_metadata(tmp_path: Path) -> None:
    """Копия исходников без метаданных остаётся доступной для импорта."""
    with patch("syno_cli._version.version", side_effect=PackageNotFoundError):
        assert _resolve_version(tmp_path) == "unknown"


def test_module_entry_point() -> None:
    """Команда python -m syno_cli делегирует выполнение обычной точке входа."""
    with patch("syno_cli.commands.main.run") as run:
        runpy.run_module("syno_cli", run_name="__main__")
    run.assert_called_once_with()
