"""Проверки целостности выбора NAS и файлов профиля при локальных изменениях."""

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from syno_cli import ConfigurationError, ConnectionProfile, ExitCode, ProfileStore
from syno_cli.commands.main import app
from syno_cli.config import ProfileSettings
from syno_cli.private_files import locked_version, read_private

runner = CliRunner()


@pytest.fixture
def store() -> ProfileStore:
    """Создаёт два изолированных профиля с сохранённым выбором home."""
    profiles = ProfileStore()
    for name in ("home", "work"):
        profiles.add(ConnectionProfile(name=name, host=f"{name}.invalid"))
    profiles.select("home")
    return profiles


@pytest.mark.parametrize("name", ["work", "default"])
@pytest.mark.parametrize("content", [b"", b"\xff", b"private data", b"x" * 17000, b"home\n\n"])
def test_use_preserves_malformed_selection(store: ProfileStore, name: str, content: bytes) -> None:
    """Смена и сброс выбора не перезаписывают посторонние или повреждённые данные."""
    active = store.directory / "active"
    active.write_bytes(content)
    result = runner.invoke(app, ["profile", "use", name, "-j"])
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    assert json.loads(result.stderr)["error"] == "ConfigurationError"
    assert "private data" not in result.stderr and active.read_bytes() == content


@pytest.mark.parametrize("name", ["work", "default"])
def test_use_rejects_selection_symlink(store: ProfileStore, tmp_path: Path, name: str) -> None:
    """Операции с выбором не заменяют ссылку и не изменяют её цель."""
    active = store.directory / "active"
    target = tmp_path / "other"
    active.rename(target)
    try:
        active.symlink_to(target)
    except OSError:
        pytest.skip("ОС запрещает создание символических ссылок")
    with pytest.raises(ConfigurationError):
        store.select(name)
    assert active.is_symlink() and target.read_text(encoding="utf-8") == "home\n"


def test_invalid_selection_stops_removal_before_cleanup(store: ProfileStore) -> None:
    """При отказе чтения выбора нельзя начинать очистку реквизитов."""
    (store.directory / "active").write_bytes(b"bad selection")
    with patch("syno_cli.profiles.clear_access") as clear, pytest.raises(ConfigurationError):
        store.remove("home")
    clear.assert_not_called()
    assert store.load("home").host == "home.invalid"


def test_new_selection_survives_removal(store: ProfileStore, tmp_path: Path) -> None:
    """Выбор NAS старым клиентом без блокировок сохраняется при удалении другого профиля."""
    selection = tmp_path / "next"
    selection.write_bytes(b"work\n")

    def switch_profile(_: ProfileSettings) -> None:
        selection.replace(store.directory / "active")

    with patch("syno_cli.profiles.clear_access", side_effect=switch_profile):
        store.remove("home")
    assert store.active() == "work" and store.names() == ["work"]


def test_replaced_profile_survives_cleanup(store: ProfileStore, tmp_path: Path) -> None:
    """Изменившийся во время очистки файл остаётся на месте вместе с выбором."""
    path = store.directory / "nas-home.json"
    replacement = tmp_path / "new.json"
    replacement.write_text(ConnectionProfile(name="home", host="new.invalid").model_dump_json())

    def replace_profile(_: ProfileSettings) -> None:
        replacement.replace(path)

    with patch("syno_cli.profiles.clear_access", side_effect=replace_profile):
        with pytest.raises(ConfigurationError):
            store.remove("home")
    assert store.load("home").host == "new.invalid" and store.active() == "home"


def test_changed_target_requires_new_confirmation(store: ProfileStore) -> None:
    """Подтверждение относится к настройкам, показанным до ответа пользователя."""
    path = store.directory / "nas-home.json"

    def change_target(prompt: str) -> bool:
        path.write_text(ConnectionProfile(name="home", host="switched.invalid").model_dump_json())
        return True

    with (
        patch("typer.confirm", side_effect=change_target) as confirm,
        patch("syno_cli.profiles.clear_access") as clear,
    ):
        result = runner.invoke(app, ["profile", "remove", "home"])
    assert result.exit_code == ExitCode.VALIDATION_ERROR
    assert "home.invalid" in confirm.call_args.args[0]
    clear.assert_not_called()
    assert store.active() == "home" and store.load("home").host == "switched.invalid"


def test_add_rejects_oversized_utf8_before_creation(tmp_path: Path) -> None:
    """Лимит учитывает байты многобайтового пути CA до публикации JSON."""
    store = ProfileStore()
    profile = ConnectionProfile(name="big", host="nas.invalid", ca_cert=tmp_path / ("я" * 8300))
    with pytest.raises(ConfigurationError):
        store.add(profile)
    assert store.names() == []


@pytest.mark.parametrize("name", ["active", "nas-home.json"])
def test_directory_in_place_of_profile_or_selection(store: ProfileStore, name: str) -> None:
    """Специальные пути отклоняются до попытки читать их как файлы."""
    path = store.directory / name
    path.rename(path.with_suffix(".backup"))
    path.mkdir()
    with pytest.raises(ConfigurationError):
        if name == "active":
            store.active()
        else:
            store.load("home")


def test_legacy_selection_with_crlf(store: ProfileStore) -> None:
    """Чтение поддерживает старые записи Windows, перезапись сохраняет закрытые права."""
    active = store.directory / "active"
    active.write_bytes(b"home\r\n")
    assert store.active() == "home"
    store.select("work")
    assert store.active() == "work"
    if os.name == "posix":
        assert active.stat().st_mode & 0o777 == 0o600


def test_interrupted_creation_leaves_no_profile(tmp_path: Path) -> None:
    """Сбой перед публикацией не оставляет пустого профиля и не мешает повтору."""
    store = ProfileStore()
    profile = ConnectionProfile(name="lab", host="nas.invalid")
    publication = "rename" if os.name == "nt" else "hardlink_to"
    with (
        patch.object(Path, publication, side_effect=PermissionError),
        pytest.raises(PermissionError),
    ):
        store.add(profile)
    assert not list(store.directory.iterdir())
    store.add(profile)
    assert store.load("lab") == profile


def test_busy_selection_keeps_profile(store: ProfileStore) -> None:
    """При занятом выборе CLI не оставляет ссылку на удалённый профиль."""
    active = store.directory / "active"
    version = read_private(active, 128).version
    with (
        locked_version(active, version),
        patch("syno_cli.profiles.clear_access") as clear,
        pytest.raises(OSError),
    ):
        store.remove("home")
    clear.assert_not_called()
    assert store.active() == "home" and store.load("home").host == "home.invalid"
    store.remove("home")
    assert store.active() == "default"


def test_busy_target_prevents_selection_and_cleanup(store: ProfileStore) -> None:
    """Конкурирующие операции не выбирают занятый профиль и не сбрасывают его секреты."""
    path = store.directory / "nas-work.json"
    version = store.snapshot("work").version
    with locked_version(path, version), patch("syno_cli.profiles.clear_access") as clear:
        with pytest.raises(OSError):
            store.select("work")
        with pytest.raises(OSError):
            store.remove("work")
    clear.assert_not_called()
    assert store.active() == "home"
    store.select("work")
    assert store.active() == "work"


def test_lost_selection_during_read_is_not_default(store: ProfileStore) -> None:
    """Исчезновение уже обнаруженного active прерывает выбор до обращения к другому NAS."""
    active = store.directory / "active"
    original = Path.lstat

    def change_after_stat(path: Path) -> os.stat_result:
        info = original(path)
        if path == active:
            path.rename(path.with_suffix(".backup"))
        return info

    with patch.object(Path, "lstat", change_after_stat), pytest.raises(ConfigurationError):
        store.active()


def test_selection_during_removal_is_rejected(store: ProfileStore) -> None:
    """Клиент видит отказ записи во время удаления и может повторить выбор после него."""
    other = ProfileStore()

    def try_selection(_: ProfileSettings) -> None:
        with pytest.raises(OSError):
            other.select("work")
        assert other.active() == "home"

    with patch("syno_cli.profiles.clear_access", side_effect=try_selection) as clear:
        store.remove("home")
    clear.assert_called_once()
    assert store.active() == "default"
    other.select("work")
    assert store.active() == "work"
