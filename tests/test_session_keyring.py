"""Жизненный цикл кэша сессии при сбоях и конкурентных изменениях связки ключей."""

import json
import logging
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch

import httpx
import keyring
import pytest
from keyring.errors import KeyringError

from syno_cli import BaseSynoClient
from syno_cli import session_storage as sessions
from tests.dsm import mock_settings, request_params

_ENTRY = ("syno_cli", "dsm_session")


@pytest.mark.parametrize("has_cache", [False, True])
def test_stale_session_preserves_newer_entry(
    ring: dict[tuple[str, str], str], has_cache: bool
) -> None:
    """Сохранение и выход старого клиента оставляют новую сессию в связке."""
    first = sessions.KeyringStorage()
    second = sessions.KeyringStorage()
    if has_cache:
        first.save({"sid": token_urlsafe()})
    first.load()
    current = {"sid": token_urlsafe()}
    second.save(current)
    with pytest.raises(KeyringError):
        first.save({"sid": token_urlsafe()})
    first.clear()
    assert first.load() == current
    first.clear()
    assert not ring


@pytest.mark.parametrize("value", ["", "invalid", "[]", "{}", '{"sid": 42}', '{"sid":"  "}'])
def test_unrecognized_entries_are_preserved(ring: dict[tuple[str, str], str], value: str) -> None:
    """Автоматическая очистка и запись не меняют нераспознанный секрет."""
    ring[_ENTRY] = value
    storage = sessions.KeyringStorage()
    assert storage.load() == {}
    with pytest.raises(KeyringError):
        storage.save({"sid": token_urlsafe()})
    storage.clear()
    assert ring[_ENTRY] == value


def test_temporary_read_failure(
    ring: dict[tuple[str, str], str], caplog: pytest.LogCaptureFixture
) -> None:
    """После разовой ошибки чтения клиент не приобретает права менять запись."""
    original = json.dumps({"sid": token_urlsafe()})
    ring[_ENTRY] = original
    storage = sessions.KeyringStorage()
    caplog.set_level(logging.DEBUG)
    with patch.object(keyring, "get_password", side_effect=RuntimeError(original)):
        assert storage.load() == {}
    storage.clear()
    with pytest.raises(KeyringError) as error:
        storage.save({"sid": token_urlsafe()})
    assert ring[_ENTRY] == original
    assert original not in caplog.text + str(error.value)


def test_failed_keyring_mutations_are_detected(
    ring: dict[tuple[str, str], str], caplog: pytest.LogCaptureFixture
) -> None:
    """Молчаливый отказ службы при записи и удалении не выдаётся за успех."""
    storage = sessions.KeyringStorage()
    secret = token_urlsafe()
    with patch.object(keyring, "set_password"), pytest.raises(KeyringError) as error:
        storage.save({"sid": secret})
    assert not ring
    storage.save({"sid": secret})
    caplog.clear()
    with patch.object(keyring, "delete_password"):
        storage.clear()
    assert _ENTRY in ring and any(record.levelno == logging.WARNING for record in caplog.records)
    assert secret not in caplog.text + str(error.value)
    storage.clear()
    assert not ring


def test_session_limits_in_keyring(ring: dict[tuple[str, str], str]) -> None:
    """Лимит учитывает байты UTF-8 и применяется до разбора JSON или записи."""
    storage = sessions.KeyringStorage()
    raw = json.dumps({"sid": "old", "label": "кэш"}, ensure_ascii=False)
    ring[_ENTRY] = raw
    with patch.object(sessions, "_MAX_SESSION_BYTES", len(raw)):
        with patch.object(json, "loads") as loads:
            assert storage.load() == {}
            loads.assert_not_called()
        storage.clear()
        assert ring[_ENTRY] == raw
        with pytest.raises(KeyringError):
            sessions.KeyringStorage("other").save({"sid": token_urlsafe(len(raw))})
    assert ring == {_ENTRY: raw}


async def test_failed_keyring_save_keeps_session_in_memory(
    tmp_path: Path, ring: dict[tuple[str, str], str], caplog: pytest.LogCaptureFixture
) -> None:
    """Без подтверждения keyring вход и выход работают без записи SID в файл."""
    path = tmp_path / "session"
    sid = token_urlsafe()

    def handler(request: httpx.Request) -> httpx.Response:
        data = {"sid": sid} if request_params(request)["method"] == "login" else {}
        return httpx.Response(200, json={"success": True, "data": data})

    with patch.object(keyring, "set_password"):
        async with BaseSynoClient(
            mock_settings(path), httpx.MockTransport(handler), storage=sessions.KeyringStorage()
        ) as client:
            assert await client.login() == sid
            assert client.sid == sid
            await client.logout()
            assert client.sid is None
    assert not path.exists() and not ring
    assert "Не удалось сохранить кэш сессии" in caplog.text
    assert sid not in caplog.text


def test_password_rotation_prevents_stale_session_restore(
    ring: dict[tuple[str, str], str], tmp_path: Path
) -> None:
    """Старый клиент после смены пароля не возвращает отозванный локальный SID."""
    from syno_cli.profile_access import store_access

    settings = mock_settings(tmp_path / "session")
    settings.session_backend = "keyring"
    old = sessions.KeyringStorage()
    data = {"sid": token_urlsafe()}
    old.save(data)
    store_access(settings, settings.user, token_urlsafe(), "keyring")
    assert _ENTRY not in ring
    old.clear()
    with pytest.raises(KeyringError):
        old.save(data)
    assert _ENTRY not in ring


def test_bad_backend_response_is_not_a_missing_entry(
    ring: dict[tuple[str, str], str],
) -> None:
    """Неожиданный тип ответа провайдера не даёт разрешения изменить запись."""
    storage = sessions.KeyringStorage()
    with (
        patch.object(keyring, "get_password", return_value=b"unexpected"),
        patch.object(keyring, "delete_password") as delete,
    ):
        assert storage.load() == {}
        storage.clear()
        with pytest.raises(KeyringError):
            storage.save({"sid": token_urlsafe()})
        delete.assert_not_called()
    assert not ring


def test_legacy_keyring_record_updates_without_prior_load(
    ring: dict[tuple[str, str], str],
) -> None:
    """Рабочая запись предыдущей версии доступна для прямого обновления SDK."""
    ring[_ENTRY] = json.dumps({"sid": token_urlsafe(), "api_map": {}})
    current = {"sid": token_urlsafe()}
    sessions.KeyringStorage().save(current)
    assert sessions.KeyringStorage().load() == current
    sessions.KeyringStorage().clear()
    assert not ring
