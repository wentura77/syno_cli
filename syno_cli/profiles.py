"""Локальное хранилище профилей NAS и выбор настроек подключения."""

from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Generic, TypeVar

from pydantic import ValidationError

from syno_cli import config
from syno_cli.config import ProfileSettings, SynoSettings
from syno_cli.exceptions import ConfigurationError
from syno_cli.models.profile import (
    DEFAULT_PROFILE,
    ConnectionProfile,
    LegacyNumericProfile,
    profile_name,
)
from syno_cli.private_files import (
    FileVersion,
    locked_version,
    read_private,
    remove_version,
    unlink_locked,
    write_version,
)
from syno_cli.profile_access import clear_access

_RemovalProfile = ConnectionProfile | LegacyNumericProfile
_Profile = TypeVar("_Profile", bound=_RemovalProfile, covariant=True)
_MAX_CONFIG_BYTES: Final = 16_384


@dataclass(frozen=True, slots=True)
class ProfileSnapshot(Generic[_Profile]):
    """Проверенные настройки NAS и версия файла на момент чтения."""

    profile: _Profile
    version: FileVersion


class ProfileStore:
    """Управляет профилями одного пользователя независимо от текущего каталога."""

    def __init__(self, config_dir: Path | None = None, cache_dir: Path | None = None) -> None:
        self.directory = (config_dir or config.USER_CONFIG_DIR) / "profiles"
        self.cache = (cache_dir or config.USER_CACHE_DIR) / "profiles"
        self._active = self.directory / "active"

    def _path(self, name: str) -> Path:
        # Префикс также исключает зарезервированные имена устройств Windows.
        return self.directory / f"nas-{profile_name(name)}.json"

    def names(self) -> list[str]:
        """Возвращает отсортированные имена без чтения секретов. Ошибки ОС передаются выше."""
        return sorted(
            profile_name(path.stem.removeprefix("nas-"))
            for path in self.directory.glob("nas-*.json")
            if not path.is_symlink() and path.is_file()
        )

    def create(self, name: str, host: str, port: int, backend: str, ca_cert: Path | None) -> None:
        """Создаёт профиль HTTPS. Некорректные данные вызывают ConfigurationError."""
        ca_path = ca_cert.expanduser().resolve() if ca_cert is not None else None
        if ca_path is not None and not ca_path.is_file():
            raise ConfigurationError("Файл сертификата CA не найден.")
        try:
            profile = ConnectionProfile.model_validate(
                {"name": name, "host": host, "port": port, "backend": backend, "ca_cert": ca_path}
            )
        except ValidationError:
            raise ConfigurationError(
                "Проверьте имя профиля, адрес NAS, порт и хранилище file или keyring."
            ) from None
        self.add(profile)

    def add(self, profile: ConnectionProfile) -> None:
        """Создаёт профиль без перезаписи. Дубликат вызывает ConfigurationError."""
        if not isinstance(profile, ConnectionProfile):
            raise ConfigurationError("Для добавления нужен профиль подключения.")
        content = profile.model_dump_json(indent=2) + "\n"
        if len(content.encode("utf-8")) > _MAX_CONFIG_BYTES:
            raise ConfigurationError("Превышен допустимый размер файла профиля.")
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            write_version(self._path(profile.name), content, None)
        except FileExistsError:
            raise ConfigurationError("Профиль с таким именем уже существует.") from None

    def snapshot(self, name: str) -> ProfileSnapshot[ConnectionProfile]:
        """Читает профиль подключения или вызывает ConfigurationError при неверных данных."""
        return self._snapshot(name, ConnectionProfile.model_validate_json)

    def removal_snapshot(
        self, name: str, *, has_legacy_address: bool
    ) -> ProfileSnapshot[_RemovalProfile]:
        """Проверяет профиль для удаления. Несовпадение формата вызывает ConfigurationError."""
        if has_legacy_address:
            return self._snapshot(name, LegacyNumericProfile.model_validate_json)
        return self.snapshot(name)

    def _snapshot(self, name: str, parse: Callable[[bytes], _Profile]) -> ProfileSnapshot[_Profile]:
        """Читает профиль и версию одного файла для последующего подтверждения.

        Raises:
            ConfigurationError: Профиль отсутствует или некорректен.
            OSError: Файл недоступен.
        """
        try:
            record = read_private(self._path(name), _MAX_CONFIG_BYTES)
            result = parse(record.content)
        except FileNotFoundError:
            raise ConfigurationError(
                "Профиль не найден. Проверьте syno_cli profile list."
            ) from None
        except ValidationError:
            raise ConfigurationError("Неверный формат профиля NAS.") from None
        if result.name != name:
            raise ConfigurationError("Имя в настройках профиля не совпадает с именем файла.")
        return ProfileSnapshot(result, record.version)

    def load(self, name: str) -> ConnectionProfile:
        """Возвращает профиль по имени или вызывает ConfigurationError при неверных данных."""
        return self.snapshot(name).profile

    def _selection(self) -> tuple[str, FileVersion | None]:
        try:
            record = read_private(self._active, _MAX_CONFIG_BYTES)
        except FileNotFoundError:
            return DEFAULT_PROFILE, None
        try:
            text = record.content.decode("utf-8")
            name = text.removesuffix("\r\n") if text.endswith("\r\n") else text.removesuffix("\n")
            return profile_name(name), record.version
        except ValueError:
            raise ConfigurationError("Повреждён файл выбора профиля active.") from None

    def active(self) -> str:
        """Возвращает сохранённое имя или default. Некорректный выбор вызывает ConfigurationError."""
        name, _ = self._selection()
        return name

    def select(self, name: str) -> None:
        """Сохраняет выбор CLI. Повреждение или конфликт версии вызывает ConfigurationError."""
        current, version = self._selection()
        if name == DEFAULT_PROFILE:
            if version is not None:
                remove_version(self._active, version)
            return
        target = self.snapshot(name)
        # Удаление этого профиля и выбор его другим клиентом несовместимы.
        with locked_version(self._path(name), target.version):
            if current != name:
                write_version(self._active, name + "\n", version)

    def settings(self, name: str) -> ProfileSettings:
        """Строит изолированные настройки по имени или вызывает ConfigurationError."""
        return self._settings_for(self.load(name))

    def _settings_for(self, profile: _RemovalProfile) -> ProfileSettings:
        key = profile.storage_key
        return ProfileSettings(
            # Для очистки нужен только исходный ключ. Подключение без адреса запрещено.
            host=profile.host if isinstance(profile, ConnectionProfile) else "",
            port=profile.port,
            ca_cert=profile.ca_cert,
            session_backend=profile.backend,
            storage_key=key,
            credentials_file=self.directory / f"credentials-{key}.enc",
            session_file=self.cache / f"session-{key}.enc",
        )

    def remove(
        self,
        name: str,
        *,
        expected: ProfileSnapshot[_RemovalProfile] | None = None,
        has_legacy_address: bool = False,
    ) -> None:
        """Удаляет профиль и его секреты при совпадении с подтверждённым снимком.

        Raises:
            ConfigurationError: Профиль изменён, повреждён или защищён от удаления.
            OSError: Файл недоступен или занят.
            KeyringError: Не удалось очистить системную связку.
        """
        if name == DEFAULT_PROFILE:
            raise ConfigurationError("Настройки default нельзя удалить как именованный профиль.")
        target = self.removal_snapshot(name, has_legacy_address=has_legacy_address)
        if expected is not None and target != expected:
            raise ConfigurationError(
                "Профиль изменился после запроса подтверждения. Повторите команду."
            )
        path = self._path(name)
        with ExitStack() as locks:
            locks.enter_context(locked_version(path, target.version))
            current, version = self._selection()
            selected_version = version if current == name else None
            if selected_version is not None:
                locks.enter_context(locked_version(self._active, selected_version))
            clear_access(self._settings_for(target.profile))
            unlink_locked(path, target.version)
            # Старые клиенты не учитывают блокировки и могут сменить выбор во время очистки.
            if selected_version is not None and self._selection() == (name, selected_version):
                unlink_locked(self._active, selected_version)


def resolve_settings(
    profile: str | None,
    settings: SynoSettings | None = None,
    *,
    host: str | None = None,
    port: int | None = None,
    user: str | None = None,
    password: str | None = None,
    secure: bool | None = None,
    otp_code: str | None = None,
    session_file: Path | None = None,
    session_backend: str | None = None,
    ca_cert: Path | None = None,
) -> SynoSettings:
    """Выбирает настройки подключения без чтения пароля из защищённого хранилища.

    Именованный профиль допускает разовые реквизиты и CA. Готовые настройки имеют
    приоритет над аргументами адреса и входа. Для обычного подключения явно заданные
    параметры имеют приоритет над окружением. Конфликт вызывает ConfigurationError,
    неверные значения вызывают ValidationError.
    """
    if settings is not None:
        return _provided_settings(profile, settings, ca_cert)

    access = {"user": user, "password": password, "otp_code": otp_code, "ca_cert": ca_cert}
    target = {
        "host": host,
        "port": port,
        "secure": secure,
        "session_file": session_file,
        "session_backend": session_backend,
    }
    if profile is None or profile == DEFAULT_PROFILE:
        values = {key: value for key, value in (target | access).items() if value is not None}
        return SynoSettings.model_validate(values)
    if any(value is not None for value in target.values()):
        raise ConfigurationError("Профиль несовместим с явным адресом или путём сессии.")
    selected = ProfileStore().settings(profile)
    overrides = {key: value for key, value in access.items() if value is not None}
    if not overrides:
        return selected
    return ProfileSettings.model_validate({**selected.model_dump(), **overrides})


def _provided_settings(
    profile: str | None, settings: SynoSettings, ca_cert: Path | None
) -> SynoSettings:
    if profile not in (None, DEFAULT_PROFILE):
        raise ConfigurationError("Профиль несовместим с явными настройками.")
    if ca_cert is None:
        return settings
    selected = settings.model_copy()
    selected.ca_cert = ca_cert
    return selected
