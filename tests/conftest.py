"""Защищает пользовательские профили от чтения и записи при запуске тестов."""

from pathlib import Path

import pytest

from syno_cli import config


@pytest.fixture(autouse=True)
def isolate_profiles(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Выделяет отдельные каталоги профилей каждому тесту и сбрасывает выбор CLI."""
    monkeypatch.delenv("SYNO_PROFILE", raising=False)
    monkeypatch.setattr(config, "USER_CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(config, "USER_CACHE_DIR", tmp_path / "cache")
