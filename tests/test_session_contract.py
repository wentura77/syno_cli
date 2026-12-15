"""Общий контракт файла, связки ключей и пользовательского хранилища сессий."""

import json
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import create_autospec

import pytest
from keyring.errors import KeyringError

from syno_cli import BaseSynoClient, ConfigurationError
from syno_cli.models.base import ApiData
from syno_cli.session_storage import (
    BaseSessionStorage,
    EncryptedFileStorage,
    KeyringStorage,
    get_host_cipher,
)
from tests.dsm import mock_settings

_ENTRY = ("syno_cli", "dsm_session")


@pytest.mark.parametrize(
    "changes",
    [
        {"scope": ["https://nas", "op", 0, ""]},
        {"scope": ["https://nas", "op", False]},
        {"scope": ["https://nas", "op", False, "", None]},
        {"scope": None},
        {"api_map": {"SYNO.API.Auth": []}},
        {"sid": "bad;cookie"},
    ],
)
def test_invalid_cache_preserved(
    tmp_path: Path,
    ring: dict[tuple[str, str], str],
    changes: ApiData,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Нераспознанные записи нельзя автоматически стереть, заменить или вывести в лог."""
    secret = token_urlsafe()
    raw = json.dumps({"sid": secret, **changes})
    path = tmp_path / "session"
    original = get_host_cipher().encrypt(raw.encode())
    path.write_bytes(original)
    path.chmod(0o600)
    ring[_ENTRY] = raw
    file = EncryptedFileStorage(path)
    keys = KeyringStorage()
    assert file.load() == keys.load() == {}
    with pytest.raises(ConfigurationError):
        file.profile_version(None)
    file.clear()
    keys.clear()
    file.save({"sid": token_urlsafe()})
    with pytest.raises(KeyringError):
        keys.save({"sid": token_urlsafe()})
    assert path.read_bytes() == original and ring[_ENTRY] == raw
    assert secret not in caplog.text and raw not in caplog.text


def test_cache_round_trip(tmp_path: Path, ring: dict[tuple[str, str], str]) -> None:
    """Оба хранилища сохраняют расширения DSM и отвергают некорректное обновление."""
    data: ApiData = {
        "sid": token_urlsafe(),
        "scope": ["https://nas", "op", False, ""],
        "extra": {"tags": [1, "метка"]},
    }
    file = EncryptedFileStorage(tmp_path / "cache")
    keys = KeyringStorage()
    file.save(data)
    keys.save(data)
    invalid = {**data, "api_map": 42}
    file.save(invalid)
    with pytest.raises(KeyringError):
        keys.save(invalid)
    assert file.load() == keys.load() == data


@pytest.mark.parametrize("tls", [False, 0, "false"])
async def test_custom_storage_tls_type(tmp_path: Path, tls: bool | int | str) -> None:
    """Клиент принимает только настоящий логический флаг от внешнего хранилища."""
    settings = mock_settings(tmp_path / "cache")
    storage = create_autospec(BaseSessionStorage, instance=True)
    sid = token_urlsafe()
    storage.load.return_value = {"sid": sid, "scope": [settings.base_url, settings.user, tls, ""]}
    async with BaseSynoClient(config=settings, storage=storage) as client:
        assert client.sid == (sid if tls is False else None)
