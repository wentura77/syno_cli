"""Проверки сценария приёмки без подключения к NAS."""

import subprocess
from unittest.mock import patch

import pytest

from tests.check_nas import main

_ARGS = ["--profile", "lab", "--folder", "/documents"]


@pytest.mark.parametrize("has_downloads", [True, False])
def test_read_only_plan(has_downloads: bool, capsys: pytest.CaptureFixture[str]) -> None:
    """Сценарий запускает только выбранные чтения и скрывает вывод клиента."""
    args = [*_ARGS, "--downloads"] if has_downloads else _ARGS
    with patch("tests.check_nas.subprocess.run") as run:
        run.return_value.returncode = 0
        assert main(args) == 0
    expected = [["doctor"], ["status"], ["files", "ls", "/documents"]]
    if has_downloads:
        expected.append(["download", "list"])
    assert len(run.call_args_list) == len(expected)
    for call, command in zip(run.call_args_list, expected, strict=True):
        assert call.args[0][1:] == [
            "-I",
            "-m",
            "syno_cli",
            "--profile",
            "lab",
            "--non-interactive",
            "--retries",
            "0",
            "--output",
            "json",
            *command,
        ]
        for stream in ("stdin", "stdout", "stderr"):
            assert call.kwargs[stream] == subprocess.DEVNULL
        assert call.kwargs["timeout"] > 0
    assert "/documents" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "args", [["--profile", "default", "--folder", "/docs"], [*_ARGS[:2], "--folder", "../a"]]
)
def test_bad_plan_never_connects(args: list[str]) -> None:
    """Аргументы проверяются до обращения к серверу."""
    with patch("tests.check_nas.subprocess.run") as run, pytest.raises(SystemExit) as exc:
        main(args)
    assert exc.value.code == 2
    run.assert_not_called()


@pytest.mark.parametrize(
    "failure", [4, OSError("private"), subprocess.TimeoutExpired("private", 1)]
)
def test_stop_after_failed_diagnostics(
    failure: int | Exception, capsys: pytest.CaptureFixture[str]
) -> None:
    """Отказ проверки TLS или запуска не приводит к входу или раскрытию деталей."""
    with patch("tests.check_nas._run", side_effect=[failure]) as run:
        assert main(_ARGS) == (failure if isinstance(failure, int) else 1)
    run.assert_called_once()
    assert "private" not in capsys.readouterr().err
