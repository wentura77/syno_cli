"""Автономная проверка установленного пакета вне рабочего дерева, запускается с python -I."""

import json
import subprocess
import sys
import sysconfig
from importlib.metadata import version
from importlib.resources import files
from pathlib import Path
from tempfile import TemporaryDirectory

from rich.text import Text

from syno_cli import SynoDSM, __version__

_TIMEOUT_SECONDS = 30


def _check_sdk(expected: str) -> None:
    if not version("syno-cli") == __version__ == expected:
        raise RuntimeError("Версии SDK, дистрибутива и проекта расходятся.")
    if not files("syno_cli").joinpath("py.typed").is_file():
        raise RuntimeError("В установленном SDK отсутствует маркер py.typed.")
    if not hasattr(SynoDSM, "__aenter__"):
        raise RuntimeError("Недоступен асинхронный интерфейс SynoDSM.")


def _run(command: list[str], cwd: Path) -> str:
    # Исполняемые файлы берутся только из текущего виртуального окружения.
    result = subprocess.run(  # noqa: S603
        command,
        cwd=cwd,
        capture_output=True,
        check=True,
        timeout=_TIMEOUT_SECONDS,
        encoding="utf-8",
    )
    return result.stdout.strip()


def _check_cli(expected: str, cwd: Path) -> None:
    executable = "syno_cli.exe" if sys.platform == "win32" else "syno_cli"
    cli = str(Path(sysconfig.get_path("scripts")) / executable)
    for entry in ([cli], [sys.executable, "-I", "-m", "syno_cli"]):
        if _run([*entry, "--version"], cwd) != f"syno_cli {expected}":
            raise RuntimeError("Версия CLI расходится с версией проекта.")
    # В GitHub Actions Typer может вставлять ANSI-коды между дефисами одной опции.
    help_text = Text.from_ansi(_run([cli, "--help"], cwd)).plain
    if "--version" not in help_text.split():
        raise RuntimeError("В справке CLI отсутствует --version.")
    args = [cli, "--profile", "default", "--non-interactive", "--output", "json"]
    if json.loads(_run([*args, "profile", "current"], cwd)) != {"selected": "default"}:
        raise RuntimeError("Неверный результат локальной команды в JSON.")


def verify_distribution(expected: str) -> None:
    """Проверяет SDK и CLI для заданной версии. Несовпадение или сбой процесса прерывает CI."""
    _check_sdk(expected)
    with TemporaryDirectory() as directory:
        _check_cli(expected, Path(directory))


if __name__ == "__main__":
    verify_distribution(sys.argv[1])
