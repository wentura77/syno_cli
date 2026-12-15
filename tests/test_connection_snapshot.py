"""Изоляция подключений SDK и жизненный цикл транспорта без сетевых обращений."""

import asyncio
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import create_autospec, patch

import httpx
import pytest
from pydantic import ValidationError

from syno_cli import BaseSynoClient, ConfigurationError, ConnectionProfile, ProfileStore, SynoDSM
from syno_cli.config import SynoSettings
from syno_cli.session_storage import BaseSessionStorage
from tests.dsm import mock_settings


@pytest.mark.parametrize("use_facade", [False, True])
def test_invalid_copy_rejected_before_credentials(tmp_path: Path, use_facade: bool) -> None:
    """Обновление через model_copy не позволяет передать сокращённый IPv4 клиенту."""
    config = mock_settings(tmp_path / "session").model_copy(update={"host": "127.1"})
    with (
        patch("syno_cli.config.SynoSettings.load_secured_credentials") as credentials,
        patch("syno_cli.client.base.create_client") as transport,
        pytest.raises(ValidationError),
    ):
        if use_facade:
            SynoDSM(settings=config)
        else:
            BaseSynoClient(config=config)
    credentials.assert_not_called()
    transport.assert_not_called()


@pytest.mark.parametrize(
    "field,value",
    [
        ("host", "other.invalid"),
        ("port", 8443),
        ("secure", False),
        ("session_backend", "keyring"),
        ("credentials_file", Path("other.enc")),
        ("session_file", Path("other-session.enc")),
        ("storage_key", "a" * 64),
    ],
)
def test_profile_copy_keeps_original_binding(field: str, value: str | int | Path) -> None:
    """Изменённый адрес или путь не должен получить реквизиты исходного профиля."""
    store = ProfileStore()
    store.add(ConnectionProfile(name="office", host="office.invalid"))
    original = store.settings("office")
    changed = original.model_copy(update={field: value})
    with (
        patch("syno_cli.credential_storage.get_credentials") as credentials,
        pytest.raises(ConfigurationError, match="профиля"),
    ):
        SynoDSM(settings=changed)
    credentials.assert_not_called()
    assert original.profile_key == store.settings("office").profile_key


async def test_ready_config_is_independent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Снимок сохраняет секреты, приоритет settings и разовый CA без повторного чтения .env."""
    config = mock_settings(tmp_path / "session")
    config.otp_code = token_urlsafe()
    ca = tmp_path / "trusted.pem"
    monkeypatch.setenv("SYNO_PORT", "invalid")
    monkeypatch.setitem(SynoSettings.model_config, "env_file", (tmp_path / "invalid.env",))
    (tmp_path / "invalid.env").write_bytes(b"\xff")
    with patch("syno_cli.client.transport.create_ssl_context") as context:
        async with SynoDSM(
            settings=config,
            host="ignored.invalid",
            ca_cert=ca,
            transport=httpx.MockTransport(lambda _: httpx.Response(200)),
        ) as nas:
            copy = nas.base.config
            assert copy is not config and copy.host == config.host
            assert copy.otp_code == config.otp_code and copy.password == config.password
            assert copy.ca_cert == ca and config.ca_cert is None
            context.assert_called_once_with(is_secure=True, ca_cert=ca, is_insecure=False)
            copy.user = "another"
            assert copy.user != config.user


def test_storage_failure_precedes_transport(tmp_path: Path) -> None:
    """Если стороннее хранилище прервало сборку, HTTP-клиент ещё не создан."""
    storage = create_autospec(BaseSessionStorage, instance=True)
    storage.load.side_effect = RuntimeError("unavailable")
    with patch("syno_cli.client.base.create_client") as transport, pytest.raises(RuntimeError):
        SynoDSM(settings=mock_settings(tmp_path / "session"), storage=storage)
    transport.assert_not_called()


@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
async def test_exception_closes_shared_transport(
    tmp_path: Path, failure: type[BaseException]
) -> None:
    """Исключение и отмена внутри async with закрывают общий транспорт ровно один раз."""
    transport = create_autospec(httpx.AsyncBaseTransport, instance=True)
    with pytest.raises(failure):
        async with SynoDSM(
            settings=mock_settings(tmp_path / "session"), transport=transport
        ) as nas:
            raise failure()
    assert nas.base.client.is_closed
    transport.aclose.assert_awaited_once()


def test_missing_host_does_not_read_secrets(tmp_path: Path) -> None:
    """Без адреса NAS незачем обращаться к хранилищам пароля и SID."""
    settings = SynoSettings(host="", password="", session_file=tmp_path / "cache")
    storage = create_autospec(BaseSessionStorage, instance=True)
    with (
        patch("syno_cli.credential_storage.get_credentials") as credentials,
        pytest.raises(ConfigurationError, match="SYNO_HOST"),
    ):
        SynoDSM(settings=settings, storage=storage)
    credentials.assert_not_called()
    storage.load.assert_not_called()
