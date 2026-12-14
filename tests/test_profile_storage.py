"""Изоляция кэша и учётных данных без доступа к NAS и системной связке ключей."""

import os
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import patch

import httpx
import keyring
import pytest
from keyring.errors import KeyringError
from typer.testing import CliRunner

from syno_cli import (
    BaseSynoClient,
    ConfigurationError,
    ConnectionProfile,
    ExitCode,
    ProfileStore,
    SynoDSM,
)
from syno_cli.commands.main import app
from syno_cli.credential_storage import get_credentials, save_credentials_to_keyring
from syno_cli.profile_access import store_access
from syno_cli.session_storage import KeyringStorage
from tests.dsm import request_params

runner = CliRunner()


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

    monkeypatch.setattr(keyring, "set_password", put)
    monkeypatch.setattr(keyring, "get_password", get)
    monkeypatch.setattr(keyring, "delete_password", delete)
    return items


def _save(name: str, password: str) -> None:
    result = runner.invoke(
        app,
        ["--profile", name, "auth", "store", "-u", "operator"],
        input=f"{password}\n{password}\n",
    )
    assert result.exit_code == ExitCode.SUCCESS, result.output
    assert password not in result.output


async def _login(name: str, password: str, sid: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        fields = request_params(request)
        if fields["api"] == "SYNO.API.Info":
            return httpx.Response(200, json={"success": True, "data": {}})
        assert fields["passwd"] == password
        assert request.url.host == "same.invalid"
        return httpx.Response(200, json={"success": True, "data": {"sid": sid}})

    async with SynoDSM(profile=name, transport=httpx.MockTransport(handler)) as nas:
        assert nas.base.sid is None
        assert await nas.base.login() == sid


@pytest.mark.parametrize("backend", ["file", "keyring"])
async def test_two_profiles_same_host_and_user(
    backend: str, ring: dict[tuple[str, str], str]
) -> None:
    """Отдельные пароли и SID при одинаковых NAS и логине, очистка только одного профиля."""
    store = ProfileStore()
    passwords = {name: token_urlsafe() for name in ("first", "second")}
    sids = {name: token_urlsafe() for name in passwords}
    for name in passwords:
        store.create(name, "same.invalid", 5001, backend, None)
        _save(name, passwords[name])
        await _login(name, passwords[name], sids[name])
    assert len(ring) == (4 if backend == "keyring" else 0)
    for name in passwords:
        async with BaseSynoClient(profile=name) as client:
            assert client.sid == sids[name]
            assert client.config.password == passwords[name]
            assert client.config.credentials_file.exists() == (backend == "file")
            assert client.config.session_file.exists() == (backend == "file")
    store.select("first")
    assert runner.invoke(app, ["auth", "clear"]).exit_code == 0
    with pytest.raises(ConfigurationError):
        SynoDSM(profile="first")
    async with SynoDSM(profile="second") as nas:
        assert nas.base.sid == sids["second"]
    assert runner.invoke(app, ["profile", "remove", "second", "--yes"]).exit_code == 0
    assert store.active() == "first" and store.names() == ["first"]
    assert not ring


async def test_swapping_encrypted_files_does_not_transfer_access() -> None:
    """Подмена пароля и кэша файлами другого профиля не авторизует пользователя."""
    store = ProfileStore()
    secret, sid = token_urlsafe(), token_urlsafe()
    for name in ("home", "work"):
        store.add(ConnectionProfile(name=name, host="same.invalid"))
        _save(name, secret)
    await _login("home", secret, sid)
    home, work = store.settings("home"), store.settings("work")
    for path in (home.credentials_file, home.session_file):
        if os.name == "posix":
            assert path.stat().st_mode & 0o777 == 0o600
        assert sid not in path.read_text() and secret not in path.read_text()
    work.session_file.write_bytes(home.session_file.read_bytes())
    async with SynoDSM(profile="work") as nas:
        assert nas.base.sid is None
    work.credentials_file.write_bytes(home.credentials_file.read_bytes())
    with pytest.raises(ConfigurationError):
        SynoDSM(profile="work")
    assert get_credentials("file", home.credentials_file) is None


async def test_changing_password_invalidates_cached_session() -> None:
    """Повторный auth store требует свежего входа даже при прежнем логине."""
    store = ProfileStore()
    store.add(ConnectionProfile(name="home", host="same.invalid"))
    secret = token_urlsafe()
    _save("home", secret)
    await _login("home", secret, token_urlsafe())
    updated = token_urlsafe()
    _save("home", updated)
    async with SynoDSM(profile="home") as nas:
        assert nas.base.sid is None
        assert nas.base.config.password == updated
    reply = runner.invoke(app, ["--profile", "home", "auth", "status"])
    assert "same.invalid" in reply.stdout and updated not in reply.output
    assert "operator" not in reply.output


def test_keyring_default_survives_profile_removal(
    ring: dict[tuple[str, str], str], tmp_path: Path
) -> None:
    """Общие ключи прежнего режима независимы от именованного keyring."""
    password = token_urlsafe()
    save_credentials_to_keyring("legacy", password)
    KeyringStorage().save({"sid": token_urlsafe()})
    previous = ring.copy()
    store = ProfileStore()
    store.create("home", "demo.invalid", 5001, "keyring", None)
    _save("home", token_urlsafe())
    store.remove("home")
    assert ring == previous
    assert get_credentials("keyring", tmp_path / "unused") == ("legacy", password)


def test_failed_keyring_cannot_claim_success(ring: dict[tuple[str, str], str]) -> None:
    """Ошибка службы или неверный бэкенд не приводят к скрытой записи в файл."""
    store = ProfileStore()
    store.create("home", "demo.invalid", 5001, "keyring", None)
    settings = store.settings("home")
    secret = token_urlsafe()
    with pytest.raises(ConfigurationError):
        store_access(settings, "operator", secret, "file")
    with patch("keyring.set_password"):
        with pytest.raises(ConfigurationError):
            store_access(settings, "operator", secret, None)
    assert not settings.credentials_file.exists() and not ring
    _save("home", secret)
    with patch("keyring.delete_password", side_effect=KeyringError(secret)):
        result = runner.invoke(app, ["profile", "remove", "home", "--yes"])
    assert result.exit_code == ExitCode.VALIDATION_ERROR
    assert "keyring" in result.output
    assert secret not in result.output
    assert store.names() == ["home"]


def test_changed_host_needs_its_own_credentials() -> None:
    """Изменение адреса в JSON не переносит сохранённый пароль на новый NAS."""
    store = ProfileStore()
    store.add(ConnectionProfile(name="home", host="original.invalid"))
    _save("home", token_urlsafe())
    path = store.directory / "nas-home.json"
    path.write_text(path.read_text().replace("original.invalid", "new.invalid"))
    with pytest.raises(ConfigurationError):
        SynoDSM(profile="home")


def test_keyring_empty_profile_can_be_removed(ring: dict[tuple[str, str], str]) -> None:
    """Удаление профиля до первого входа не обращается к общим ключам."""
    store = ProfileStore()
    store.create("home", "same.invalid", 5001, "keyring", None)
    store.remove("home")
    assert not store.names() and not ring
