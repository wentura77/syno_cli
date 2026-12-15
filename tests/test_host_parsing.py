"""Однозначные адреса подключения в SDK, настройках default и именованных профилях."""

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from syno_cli import ConnectionProfile, ExitCode, ProfileStore, SynoSettings
from syno_cli.commands.main import app
from syno_cli.models.profile import parse_host

_AMBIGUOUS = (
    "127.1",
    "10.0.1",
    "2130706433",
    "0127.0.0.1",
    "192.168.01.10",
    "0x7f000001",
    "0X7F.0.0.1",
    "10.0.0.256",
    "127.0.0.1.",
    "127。0。0。1",
    "１２７.0.0.1",
)


@pytest.mark.parametrize("host", _AMBIGUOUS)
def test_ambiguous_ipv4_rejected(host: str) -> None:
    """Числовая запись не должна зависеть от системного способа разбора IPv4."""
    with pytest.raises(ValidationError):
        SynoSettings(host=host)
    with pytest.raises(ValidationError):
        ConnectionProfile(name="lab", host=host)


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        (" 192.168.0.1 ", "192.168.0.1"),
        ("10.0.0.0", "10.0.0.0"),
        ("255.255.255.255", "255.255.255.255"),
        ("[2001:db8::1]", "[2001:db8::1]"),
        ("2001:0db8:0:0::2", "[2001:db8::2]"),
        ("123.office.local.", "123.office.local."),
        ("NAS_01.local", "NAS_01.local"),
        ("0x7f.example", "0x7f.example"),
        ("сервер.рф", "xn--b1afb6bcb.xn--p1ai"),
    ],
)
def test_valid_addresses_are_stable(host: str, expected: str) -> None:
    """Сохраняются DNS-имена, интернациональные домены и обычные IP-адреса."""
    assert parse_host(host) == expected
    assert parse_host(expected) == expected


@pytest.mark.parametrize("profile", ["default", "office"])
def test_init_refuses_ambiguous_host(tmp_path: Path, profile: str) -> None:
    """Отклонение адреса предшествует созданию любых настроек."""
    target = tmp_path / "config.env"
    with patch("syno_cli.commands.auth_cmd.USER_CONFIG_FILE", target):
        result = CliRunner().invoke(app, ["--profile", profile, "init", "--host", "127.1", "-j"])
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    assert not target.exists() and not ProfileStore().names()


def test_environment_rejected_before_credentials_and_transport(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Команда останавливается до доступа к паролю и создания HTTP-клиента."""
    monkeypatch.setitem(SynoSettings.model_config, "env_file", ())
    with (
        patch("syno_cli.credential_storage.get_credentials") as credentials,
        patch("syno_cli.client.base.httpx.AsyncClient") as transport,
    ):
        result = CliRunner().invoke(
            app, ["--profile", "default", "status", "-j"], env={"SYNO_HOST": "0127.0.0.1"}
        )
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    assert json.loads(result.stderr)["error"] == "ValidationError"
    credentials.assert_not_called()
    transport.assert_not_called()


def test_existing_profile_refused_without_modification() -> None:
    """Старый профиль с неоднозначным адресом остаётся на диске до переезда на новый."""
    store = ProfileStore()
    store.directory.mkdir(parents=True)
    path = store.directory / "nas-lab.json"
    original = b'{"name":"lab","host":"10.01.0.1"}'
    path.write_bytes(original)
    with patch("syno_cli.profiles.clear_access") as clear:
        result = CliRunner().invoke(app, ["profile", "remove", "lab", "-y", "-j"])
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    clear.assert_not_called()
    assert path.read_bytes() == original
