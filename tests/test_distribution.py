"""Регрессии проверки установленного CLI в терминале и GitHub Actions."""

from pathlib import Path
from unittest.mock import patch

import pytest

from tests.check_distribution import _check_cli

_VERSION = "1.2.3"
_BANNER = f"syno_cli {_VERSION}"
_PROFILE = '{"selected":"default"}'
# Typer в GitHub Actions оформляет первый дефис отдельно от остальной части опции.
_COLORED_OPTION = "\x1b[1;36m-\x1b[0m\x1b[1;36m-version\x1b[0m"


@pytest.mark.parametrize("option", ["--version", _COLORED_OPTION], ids=["plain", "actions"])
def test_help_rendering(tmp_path: Path, option: str) -> None:
    """Проверка распознаёт опцию независимо от оформления справки."""
    replies = [_BANNER, _BANNER, f"│ {option}  Показать версию │", _PROFILE]
    with patch("tests.check_distribution._run", side_effect=replies):
        _check_cli(_VERSION, tmp_path)


@pytest.mark.parametrize("option", ["--help", "--version-info", "--no--version"])
def test_missing_version_option(tmp_path: Path, option: str) -> None:
    """Часть другого флага не заменяет самостоятельный --version."""
    replies = [_BANNER, _BANNER, f"│ {option} │", _PROFILE]
    with patch("tests.check_distribution._run", side_effect=replies):
        with pytest.raises(RuntimeError, match="отсутствует --version"):
            _check_cli(_VERSION, tmp_path)


def test_version_output_must_be_plain(tmp_path: Path) -> None:
    """Оформление допустимо только в справке, вывод версии сверяется точно."""
    replies = [f"\x1b[1m{_BANNER}\x1b[0m", _BANNER, "--version", _PROFILE]
    with patch("tests.check_distribution._run", side_effect=replies):
        with pytest.raises(RuntimeError, match="Версия CLI"):
            _check_cli(_VERSION, tmp_path)
