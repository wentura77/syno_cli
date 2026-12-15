"""Защищает пользовательские профили от чтения и записи при запуске тестов."""

from pathlib import Path

import keyring
import pytest

from syno_cli import config


@pytest.fixture(autouse=True)
def isolate_profiles(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Выделяет отдельные каталоги профилей каждому тесту и сбрасывает выбор CLI."""
    monkeypatch.delenv("SYNO_FILE_KEY_PATH", raising=False)
    monkeypatch.delenv("SYNO_PROFILE", raising=False)
    monkeypatch.setattr(config, "USER_CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(config, "USER_CACHE_DIR", tmp_path / "cache")


@pytest.fixture
def ring(monkeypatch: pytest.MonkeyPatch) -> dict[tuple[str, str], str]:
    """Подменяет keyring хранилищем в памяти с адресацией по сервису и записи."""
    items: dict[tuple[str, str], str] = {}

    def put(service: str, account: str, value: str) -> None:
        items[service, account] = value

    def get(service: str, account: str) -> str | None:
        return items.get((service, account))

    def delete(service: str, account: str) -> None:
        del items[service, account]

    monkeypatch.setattr(keyring, "get_keyring", lambda: items)
    monkeypatch.setattr(keyring, "set_password", put)
    monkeypatch.setattr(keyring, "get_password", get)
    monkeypatch.setattr(keyring, "delete_password", delete)
    return items
