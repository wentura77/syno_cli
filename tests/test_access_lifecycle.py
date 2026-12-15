"""Проверка смены реквизитов и отказов локальных хранилищ без реального NAS."""

import json
from pathlib import Path
from secrets import token_urlsafe
from unittest.mock import Mock, patch

import keyring
import pytest
from keyring.backends.null import Keyring as NullKeyring
from keyring.errors import KeyringError
from typer.testing import CliRunner

from syno_cli import ConfigurationError, ExitCode, ProfileStore, SynoSettings
from syno_cli import credential_storage as credentials
from syno_cli.commands.main import app
from syno_cli.credential_storage import KEYRING_AUTH_ACCOUNT, KEYRING_AUTH_SERVICE, get_credentials
from syno_cli.session_storage import EncryptedFileStorage, KeyringStorage

runner = CliRunner()
_STORE = ["auth", "store", "-u", "operator", "--password-stdin", "-j"]
_CLEAR = ["auth", "clear", "-j"]
_STATUS = ["auth", "status", "-j"]
_PASSWORD = (KEYRING_AUTH_SERVICE, KEYRING_AUTH_ACCOUNT)
_SID = ("syno_cli", "dsm_session")


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SynoSettings:
    """Изолирует оба стандартных пути и отключает чтение внешних конфигов."""
    monkeypatch.setitem(SynoSettings.model_config, "env_file", ())
    config = SynoSettings(
        credentials_file=tmp_path / "password.enc",
        session_file=tmp_path / "session.enc",
        session_backend="file",
    )
    monkeypatch.setattr("syno_cli.commands.auth_cmd.SynoSettings", lambda: config)
    return config


@pytest.mark.parametrize("backend", ["keyring", "auto"])
def test_default_uses_configured_keyring(
    settings: SynoSettings, ring: dict[tuple[str, str], str], backend: str
) -> None:
    """При сохранении без --backend CLI учитывает настройки и сбрасывает старый SID."""
    settings.session_backend = "auto" if backend == "auto" else "keyring"
    KeyringStorage().save({"sid": token_urlsafe()})
    secret = token_urlsafe()
    stored = runner.invoke(app, _STORE, input=secret)
    assert stored.exit_code == 0 and not stored.stderr and secret not in stored.output
    assert set(ring) == {_PASSWORD}
    assert not settings.credentials_file.exists()
    assert get_credentials(backend, settings.credentials_file) == ("operator", secret)
    assert json.loads(runner.invoke(app, _STATUS).stdout)["has_credentials"] is True
    KeyringStorage().save({"sid": token_urlsafe()})
    for _ in range(2):
        cleared = runner.invoke(app, _CLEAR)
        assert cleared.exit_code == 0 and json.loads(cleared.stdout)["cleared"]
        assert not ring


def test_file_rotation(settings: SynoSettings) -> None:
    """Смена пароля без смены имени пользователя исключает повторное использование SID."""
    EncryptedFileStorage(settings.session_file).save({"sid": token_urlsafe()})
    stored = runner.invoke(app, _STORE, input=token_urlsafe())
    assert stored.exit_code == 0 and settings.credentials_file.exists()
    assert not settings.session_file.exists()


def test_refuse_unrelated_session_path(settings: SynoSettings) -> None:
    """Ошибочное указание файла в конфигурации не должно уничтожить его при смене пароля."""
    settings.session_file.write_bytes(b"unrelated")
    result = runner.invoke(app, _STORE, input=token_urlsafe())
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    assert settings.session_file.read_bytes() == b"unrelated"
    assert not settings.credentials_file.exists()


def test_auto_without_keyring(settings: SynoSettings) -> None:
    """Отключённое хранилище в режиме auto оставляет рабочим файловый вариант."""
    settings.session_backend = "auto"
    with patch.object(keyring, "get_keyring", return_value=Mock(spec=NullKeyring)):
        result = runner.invoke(app, _STORE, input=token_urlsafe())
        assert result.exit_code == 0 and settings.credentials_file.exists()
        assert runner.invoke(app, _CLEAR).exit_code == 0
    assert not settings.credentials_file.exists()


@pytest.mark.parametrize("args", [_STORE, _CLEAR, _STATUS])
def test_unavailable_keyring(
    settings: SynoSettings, args: list[str], ring: dict[tuple[str, str], str]
) -> None:
    """Сбой службы не подменяется успешным ответом или незаметным переходом к файлу."""
    settings.session_backend = "keyring"
    secret = token_urlsafe()
    with patch.object(keyring, "get_password", side_effect=KeyringError(secret)):
        result = runner.invoke(app, args, input=secret)
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    assert json.loads(result.stderr)["error"] == "ConfigurationError"
    assert secret not in result.output and not settings.credentials_file.exists()


def test_silent_write(settings: SynoSettings, ring: dict[tuple[str, str], str]) -> None:
    """Неподтверждённая запись в системное хранилище должна завершиться ошибкой."""
    settings.session_backend = "keyring"
    with patch.object(keyring, "set_password"):
        result = runner.invoke(app, [*_STORE, "--backend", "keyring"], input=token_urlsafe())
    assert result.exit_code == 3 and not result.stdout
    assert not ring and not settings.credentials_file.exists()


@pytest.mark.parametrize("entry", [_PASSWORD, _SID])
def test_silent_delete(
    settings: SynoSettings, ring: dict[tuple[str, str], str], entry: tuple[str, str]
) -> None:
    """Молчаливый отказ удаления пароля или SID обнаруживается повторным чтением."""
    settings.session_backend = "keyring"
    secret = token_urlsafe()
    ring[entry] = secret
    with patch.object(keyring, "delete_password"):
        result = runner.invoke(app, _CLEAR)
    assert result.exit_code == 3 and not result.stdout and secret not in result.stderr
    assert json.loads(result.stderr)["error"] == "ConfigurationError"
    assert runner.invoke(app, _CLEAR).exit_code == 0 and not ring


def test_file_delete_error(settings: SynoSettings, ring: dict[tuple[str, str], str]) -> None:
    """Ошибку удаления файла получает вызывающий скрипт без раскрытия пути."""
    assert runner.invoke(app, _STORE, input=token_urlsafe()).exit_code == 0
    with patch(
        "syno_cli.credential_storage.remove_version",
        side_effect=PermissionError(str(settings.credentials_file)),
    ):
        result = runner.invoke(app, _CLEAR)
    assert settings.credentials_file.exists()
    assert result.exit_code == ExitCode.NETWORK_ERROR and not result.stdout
    assert json.loads(result.stderr)["error"] == "NetworkError"
    assert str(settings.credentials_file) not in result.output


def test_bad_password_status(settings: SynoSettings) -> None:
    """Отсутствие файла отличается от невозможности прочитать существующую запись."""
    assert json.loads(runner.invoke(app, _STATUS).stdout)["has_credentials"] is False
    secret = token_urlsafe()
    settings.credentials_file.write_text(secret, encoding="utf-8")
    result = runner.invoke(app, _STATUS)
    assert result.exit_code == 3 and not result.stdout and secret not in result.output
    assert json.loads(result.stderr)["error"] == "ConfigurationError"


def test_failed_profile_removal_preserves_selection(ring: dict[tuple[str, str], str]) -> None:
    """При неподтверждённом удалении имя и конфигурация остаются для повтора."""
    store = ProfileStore()
    store.create("lab", "lab.invalid", 5001, "keyring", None)
    store.select("lab")
    assert runner.invoke(app, _STORE, input=token_urlsafe()).exit_code == 0
    with patch.object(keyring, "delete_password"):
        result = runner.invoke(app, ["profile", "remove", "lab", "-y", "-j"])
    assert result.exit_code == 3 and not result.stdout and ring
    assert store.active() == "lab" and store.names() == ["lab"]


@pytest.mark.parametrize("args", [_STORE, _CLEAR, _STATUS])
def test_keyring_init_error_is_not_an_empty_store(settings: SynoSettings, args: list[str]) -> None:
    """Неожиданная ошибка инициализации в auto не разрешает скрытое сохранение в файл."""
    settings.session_backend = "auto"
    secret = token_urlsafe()
    with patch.object(keyring, "get_keyring", side_effect=RuntimeError(secret)):
        result = runner.invoke(app, args, input=secret)
    assert result.exit_code == 3 and not result.stdout
    assert secret not in result.stderr and not settings.credentials_file.exists()


def test_clear_after_switch_to_file(
    settings: SynoSettings, ring: dict[tuple[str, str], str]
) -> None:
    """Очистка default удаляет и прежнюю пару ключей после смены хранилища."""
    ring[_PASSWORD] = token_urlsafe()
    ring[_SID] = token_urlsafe()
    assert runner.invoke(app, _STORE, input=token_urlsafe()).exit_code == 0
    EncryptedFileStorage(settings.session_file).save({"sid": token_urlsafe()})
    result = runner.invoke(app, _CLEAR)
    assert result.exit_code == 0 and not ring
    assert not settings.credentials_file.exists() and not settings.session_file.exists()


def test_explicit_disabled_keyring(settings: SynoSettings) -> None:
    """Явный выбор отключённого keyring не допускает сохранения в файл."""
    settings.session_backend = "keyring"
    with patch.object(keyring, "get_keyring", return_value=Mock(spec=NullKeyring)):
        result = runner.invoke(app, _STORE, input=token_urlsafe())
    assert result.exit_code == 3 and not settings.credentials_file.exists()


def test_write_error_is_sanitized(settings: SynoSettings, ring: dict[tuple[str, str], str]) -> None:
    """Ошибка плагина с секретом не должна попасть в JSON или журнал."""
    settings.session_backend = "keyring"
    secret = token_urlsafe()
    with patch.object(keyring, "set_password", side_effect=RuntimeError(secret)):
        result = runner.invoke(app, _STORE, input=secret)
    assert result.exit_code == 3 and not result.stdout and not ring
    assert (
        secret not in result.stderr and json.loads(result.stderr)["error"] == "ConfigurationError"
    )


def test_invalid_backend_preserves_session(settings: SynoSettings) -> None:
    """Проверка имени хранилища выполняется раньше сброса кэша."""
    EncryptedFileStorage(settings.session_file).save({"sid": token_urlsafe()})
    result = runner.invoke(app, [*_STORE, "--backend", "invalid"], input=token_urlsafe())
    assert result.exit_code == 3 and settings.session_file.exists()


def test_oversized_password_file(settings: SynoSettings) -> None:
    """Проверка статуса ограничивает размер входных данных до расшифровки."""
    settings.credentials_file.touch(mode=0o600, exist_ok=False)
    with settings.credentials_file.open("wb") as stream:
        stream.truncate(2 * 1024 * 1024)
    result = runner.invoke(app, _STATUS)
    assert result.exit_code == 3 and not result.stdout
    assert "размер" in json.loads(result.stderr)["detail"]


@pytest.mark.parametrize("args", [_STORE, _CLEAR])
@pytest.mark.parametrize("content", [b"", b"document", b'{"user":"operator","password":"value"}'])
def test_unrecognized_password_file_preserves_access(
    settings: SynoSettings, ring: dict[tuple[str, str], str], args: list[str], content: bytes
) -> None:
    """Отказ проверки пароля предшествует удалению SID и очистке связки."""
    settings.credentials_file.write_bytes(content)
    settings.credentials_file.chmod(0o600)
    EncryptedFileStorage(settings.session_file).save({"sid": token_urlsafe()})
    session = settings.session_file.read_bytes()
    ring[_SID] = token_urlsafe()
    ring[_PASSWORD] = token_urlsafe()
    previous = ring.copy()
    result = runner.invoke(app, args, input=token_urlsafe())
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    assert json.loads(result.stderr)["error"] == "ConfigurationError"
    assert settings.credentials_file.read_bytes() == content
    assert settings.session_file.read_bytes() == session
    assert ring == previous


@pytest.mark.parametrize("content", [b"", b"document", b'{"sid":"legacy"}'])
def test_clear_rejects_unverified_session(
    settings: SynoSettings, ring: dict[tuple[str, str], str], content: bytes
) -> None:
    """Чужой кэш блокирует очистку до изменения сохранённого пароля или keyring."""
    assert runner.invoke(app, _STORE, input=token_urlsafe()).exit_code == 0
    original = settings.credentials_file.read_bytes()
    settings.session_file.write_bytes(content)
    settings.session_file.chmod(0o600)
    ring[_SID] = token_urlsafe()
    previous = ring.copy()
    result = runner.invoke(app, _CLEAR)
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    assert settings.credentials_file.read_bytes() == original
    assert settings.session_file.read_bytes() == content and ring == previous


def test_same_password_and_session_path(settings: SynoSettings) -> None:
    """Конфликт путей обнаруживается ещё до создания первого файла."""
    settings.session_file = settings.credentials_file
    result = runner.invoke(app, _STORE, input=token_urlsafe())
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not settings.credentials_file.exists()


@pytest.mark.parametrize("args", [_STORE, _CLEAR, _STATUS])
def test_trailing_bytes_in_password_file(
    settings: SynoSettings, args: list[str], ring: dict[tuple[str, str], str]
) -> None:
    """Данные после подписанной записи исключают чтение, замену и удаление."""
    secret = token_urlsafe()
    assert runner.invoke(app, _STORE, input=secret).exit_code == 0
    path = settings.credentials_file
    original = path.read_bytes() + b"\x00\xff"
    path.write_bytes(original)
    assert get_credentials("file", path) is None
    result = runner.invoke(app, args, input=token_urlsafe())
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    assert path.read_bytes() == original and secret not in result.output


@pytest.mark.parametrize("artifact", ["password", "session"])
def test_profile_removal_preserves_mismatched_files(artifact: str) -> None:
    """При подмене файла данными другого профиля выбор и оба файла сохраняются."""
    store = ProfileStore()
    for name in ("work", "home"):
        store.create(name, "same.invalid", 5001, "file", None)
        store.select(name)
        assert runner.invoke(app, _STORE, input=token_urlsafe()).exit_code == 0
        settings = store.settings(name)
        scope = [settings.base_url, "operator", False, "", settings.profile_key]
        EncryptedFileStorage(settings.session_file).save({"sid": token_urlsafe(), "scope": scope})
    work, home = store.settings("work"), store.settings("home")
    if artifact == "password":
        home.credentials_file.write_bytes(work.credentials_file.read_bytes())
    else:
        home.session_file.write_bytes(work.session_file.read_bytes())
    password = home.credentials_file.read_bytes()
    session = home.session_file.read_bytes()
    result = runner.invoke(app, ["profile", "remove", "home", "-y", "-j"])
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    assert store.active() == "home" and "home" in store.names()
    assert home.credentials_file.read_bytes() == password
    assert home.session_file.read_bytes() == session


@pytest.mark.parametrize("should_remove", [False, True])
def test_file_replaced_after_check(settings: SynoSettings, should_remove: bool) -> None:
    """Подготовленная операция не меняет чужой файл, появившийся во время сброса SID."""
    path = settings.credentials_file
    credentials.save_credentials_to_file("operator", token_urlsafe(), path)
    if should_remove:
        change = credentials.prepare_credential_removal(path, None)
    else:
        change = credentials.prepare_credential_write("operator", token_urlsafe(), path)
    replacement = path.with_suffix(".new")
    original = token_urlsafe().encode()
    replacement.write_bytes(original)
    replacement.replace(path)
    with pytest.raises(ConfigurationError):
        change.apply()
    assert path.read_bytes() == original


def test_sdk_refuses_credential_symlink(
    settings: SynoSettings, ring: dict[tuple[str, str], str]
) -> None:
    """SDK отклоняет ссылку даже при правильных реквизитах в целевом файле."""
    link = settings.credentials_file
    target = link.with_suffix(".original")
    credentials.save_credentials_to_file("operator", token_urlsafe(), target)
    original = target.read_bytes()
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("ОС запрещает создание символических ссылок")
    ring[_PASSWORD] = token_urlsafe()
    assert credentials.load_credentials_from_file(link) is None
    with pytest.raises(ConfigurationError):
        credentials.save_credentials_to_file("operator", token_urlsafe(), link)
    with pytest.raises(ConfigurationError):
        credentials.clear_stored_credentials(link)
    assert link.is_symlink() and target.read_bytes() == original and _PASSWORD in ring


def test_sdk_rotate_and_clear_credentials(
    settings: SynoSettings, ring: dict[tuple[str, str], str]
) -> None:
    """Прямые вызовы SDK поддерживают повторное сохранение и идемпотентную очистку."""
    path = settings.credentials_file
    for _ in range(2):
        secret = token_urlsafe()
        credentials.save_credentials_to_file("operator", secret, path)
        assert credentials.load_credentials_from_file(path) == ("operator", secret)
    ring[_PASSWORD] = token_urlsafe()
    for _ in range(2):
        credentials.clear_stored_credentials(path)
        assert not path.exists() and not ring


@pytest.mark.parametrize("args", [_STORE, _CLEAR])
def test_directory_is_not_a_credential_file(
    settings: SynoSettings, ring: dict[tuple[str, str], str], args: list[str]
) -> None:
    """Некорректный тип пути — ошибка конфигурации до попытки удаления."""
    settings.credentials_file.mkdir()
    result = runner.invoke(app, args, input=token_urlsafe())
    assert result.exit_code == ExitCode.VALIDATION_ERROR and not result.stdout
    assert settings.credentials_file.is_dir()
    assert str(settings.credentials_file) not in result.output


def test_keyring_rotation_checks_session_file_first(
    settings: SynoSettings, ring: dict[tuple[str, str], str]
) -> None:
    """Ошибка пути кэша не должна сбрасывать SID в keyring при смене пароля."""
    settings.session_backend = "keyring"
    settings.session_file.write_bytes(b"other document")
    ring[_SID] = token_urlsafe()
    previous = ring.copy()
    result = runner.invoke(app, _STORE, input=token_urlsafe())
    assert result.exit_code == ExitCode.VALIDATION_ERROR and ring == previous
