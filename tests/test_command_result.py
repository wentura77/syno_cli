"""Контракт между асинхронными командами, Typer и функциями вывода."""

import json
from unittest.mock import AsyncMock, patch

import pytest
from typer.testing import CliRunner

from syno_cli.commands.common import CommandResult, cli_command
from syno_cli.commands.main import app
from syno_cli.constants import ExitCode
from syno_cli.exceptions import ConfigurationError


def test_command_preserves_arguments_and_defers_rendering(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Обёртка передаёт аргументы команде и вызывает обработчик только для текста."""
    rendered: list[list[str]] = []

    @cli_command()
    async def lookup(name: str, *, limit: int, json_output: bool = False) -> CommandResult:
        return CommandResult([name] * limit, rendered.append)

    lookup("alpha", limit=1)
    assert rendered == [["alpha"]]
    lookup("beta", limit=2, json_output=True)
    assert rendered == [["alpha"]]
    assert json.loads(capsys.readouterr().out) == ["beta", "beta"]


def test_renderer_error_uses_cli_exit_code(capsys: pytest.CaptureFixture[str]) -> None:
    """Ошибка отображения получает тот же код и канал, что и ошибка самой команды."""

    def reject(value: int) -> None:
        raise ConfigurationError(f"Недоступное значение {value}")

    @cli_command()
    async def report() -> CommandResult:
        return CommandResult(42, reject)

    with pytest.raises(SystemExit) as error:
        report()
    captured = capsys.readouterr()
    assert error.value.code == ExitCode.VALIDATION_ERROR
    assert not captured.out and "Недоступное значение 42" in captured.err


@pytest.mark.parametrize("output", ["text", "json", "jsonl"])
def test_download_report_formats(output: str) -> None:
    """Список задач и общая статистика сохраняют тип и порядок при выводе."""
    tasks = [{"id": "t1", "title": "alpha"}]
    stats = {"speed_download": 128}
    with (
        patch("syno_cli.commands.connection.SynoDSM") as client,
        patch("syno_cli.commands.download_cmd.render_downloads") as render,
    ):
        downloads = client.return_value.__aenter__.return_value.downloads
        downloads.list_tasks = AsyncMock(return_value=tasks)
        downloads.get_statistic = AsyncMock(return_value=stats)
        result = CliRunner().invoke(app, ["--output", output, "download", "list"])
    assert result.exit_code == ExitCode.SUCCESS and not result.stderr
    if output == "text":
        render.assert_called_once_with(tasks, stats)
        return
    render.assert_not_called()
    assert json.loads(result.stdout) == {"tasks": tasks, "stats": stats}
    if output == "jsonl":
        assert len(result.stdout.splitlines()) == 1
