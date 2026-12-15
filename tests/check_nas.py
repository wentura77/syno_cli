"""Явная проверка установленного CLI с тестовым NAS без вывода ответов DSM."""

import argparse
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass

from syno_cli.exceptions import ConfigurationError
from syno_cli.models.file_paths import remote_path
from syno_cli.models.profile import DEFAULT_PROFILE, profile_name

_TIMEOUT_SECONDS = 45


@dataclass(frozen=True, slots=True)
class _Step:
    """Название этапа и аргументы одной команды чтения."""

    label: str
    args: tuple[str, ...]


def _plan(folder: str, include_downloads: bool) -> list[_Step]:
    steps = [
        _Step("HTTPS и карта API", ("doctor",)),
        _Step("Состояние NAS", ("status",)),
        _Step("File Station", ("files", "ls", remote_path(folder))),
    ]
    if include_downloads:
        steps.append(_Step("Download Station", ("download", "list")))
    return steps


def _run(profile: str, step: _Step) -> int:
    command = [
        sys.executable,
        "-I",
        "-m",
        "syno_cli",
        "--profile",
        profile,
        "--non-interactive",
        "--retries",
        "0",
        "--output",
        "json",
        *step.args,
    ]
    # Даже stderr может включать адрес NAS или путь к файлу.
    result = subprocess.run(  # noqa: S603
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=_TIMEOUT_SECONDS,
        check=False,
    )
    return result.returncode


def _parse_args(argv: Sequence[str]) -> tuple[str, list[_Step]]:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--profile", required=True, help="Именованный профиль тестового NAS")
    parser.add_argument("--folder", required=True, help="Тестовый каталог File Station")
    parser.add_argument("--downloads", action="store_true", help="Также проверить Download Station")
    args = parser.parse_args(argv)
    try:
        profile = profile_name(args.profile)
        steps = _plan(args.folder, args.downloads)
    except ConfigurationError as exc:
        parser.error(str(exc))
    if profile == DEFAULT_PROFILE:
        parser.error("Укажите отдельный именованный профиль тестового NAS.")
    return profile, steps


def main(argv: Sequence[str]) -> int:
    """Проверяет профиль и каталог из argv. Возвращает код первого сбоя или 0.

    Raises:
        SystemExit: Не указаны обязательные аргументы или неверно задан путь либо профиль.
    """
    profile, steps = _parse_args(argv)
    for step in steps:
        try:
            code = _run(profile, step)
        except (OSError, subprocess.TimeoutExpired):
            print(f"{step.label} — ошибка запуска или таймаут", file=sys.stderr)
            return 1
        if code:
            print(f"{step.label} — код {code}", file=sys.stderr)
            return code
        print(f"{step.label} — OK")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
