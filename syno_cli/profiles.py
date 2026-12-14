"""Локальное хранилище профилей NAS и выбор настроек подключения."""

from pathlib import Path

from pydantic import ValidationError

from syno_cli import config
from syno_cli.config import ProfileSettings, SynoSettings
from syno_cli.exceptions import ConfigurationError
from syno_cli.models.profile import DEFAULT_PROFILE, ConnectionProfile, profile_name
from syno_cli.private_files import private_opener, replace_private
from syno_cli.profile_access import clear_access

_MAX_CONFIG_BYTES = 16_384


def _read(path: Path) -> str:
    with path.open("rb") as stream:
        data = stream.read(_MAX_CONFIG_BYTES + 1)
    if len(data) > _MAX_CONFIG_BYTES:
        raise ConfigurationError("Превышен допустимый размер файла профиля.")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ConfigurationError("Неверная кодировка файла профиля.") from None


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
            if path.is_file() and not path.is_symlink()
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
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            with open(
                self._path(profile.name), "x", encoding="utf-8", opener=private_opener
            ) as stream:
                stream.write(profile.model_dump_json(indent=2) + "\n")
        except FileExistsError:
            raise ConfigurationError("Профиль с таким именем уже существует.") from None

    def load(self, name: str) -> ConnectionProfile:
        """Возвращает профиль по имени или вызывает ConfigurationError при неверных данных."""
        path = self._path(name)
        if path.is_symlink():
            raise ConfigurationError("Символическая ссылка вместо профиля недопустима.")
        try:
            result = ConnectionProfile.model_validate_json(_read(path))
        except FileNotFoundError:
            raise ConfigurationError(
                "Профиль не найден. Проверьте syno_cli profile list."
            ) from None
        except ValidationError:
            raise ConfigurationError("Неверный формат профиля NAS.") from None
        if result.name != name:
            raise ConfigurationError("Имя в настройках профиля не совпадает с именем файла.")
        return result

    def active(self) -> str:
        """Возвращает сохранённое имя или default. Некорректный выбор вызывает ConfigurationError."""
        if self._active.is_symlink():
            raise ConfigurationError("Символическая ссылка вместо выбора профиля недопустима.")
        try:
            return profile_name(_read(self._active).rstrip("\r\n"))
        except FileNotFoundError:
            return DEFAULT_PROFILE

    def select(self, name: str) -> None:
        """Запоминает проверенный профиль для CLI. Неизвестное имя вызывает ConfigurationError."""
        if name == DEFAULT_PROFILE:
            self._active.unlink(missing_ok=True)
            return
        self.load(name)
        replace_private(self._active, name + "\n")

    def settings(self, name: str) -> ProfileSettings:
        """Строит изолированные настройки по имени или вызывает ConfigurationError."""
        profile = self.load(name)
        key = profile.storage_key
        return ProfileSettings(
            host=profile.host,
            port=profile.port,
            ca_cert=profile.ca_cert,
            session_backend=profile.backend,
            storage_key=key,
            credentials_file=self.directory / f"credentials-{key}.enc",
            session_file=self.cache / f"session-{key}.enc",
        )

    def remove(self, name: str) -> None:
        """Удаляет именованный профиль и его секреты. При ошибке очистки сохраняет настройки."""
        if name == DEFAULT_PROFILE:
            raise ConfigurationError("Настройки default нельзя удалить как именованный профиль.")
        settings = self.settings(name)
        is_active = self.active() == name
        clear_access(settings)
        self._path(name).unlink()
        if is_active:
            self.select(DEFAULT_PROFILE)


def resolve_settings(
    profile: str | None,
    settings: SynoSettings | None,
    overrides: dict[str, str | int | bool | Path],
) -> SynoSettings:
    """Выбирает настройки SDK без неявного переключения на последний профиль CLI.

    Args:
        profile: Имя явного профиля или None для прежней конфигурации.
        settings: Переданные приложением настройки.
        overrides: Аргументы подключения SDK без отсутствующих значений.

    Raises:
        ConfigurationError: Неизвестный профиль или несовместимые параметры.
    """
    if profile is not None and profile != DEFAULT_PROFILE:
        if settings is not None or overrides.keys() - {"user", "password", "otp_code", "ca_cert"}:
            raise ConfigurationError(
                "Профиль несовместим с явным адресом, настройками или путём сессии."
            )
        selected = ProfileStore().settings(profile)
        if not overrides:
            return selected
        return ProfileSettings.model_validate({**selected.model_dump(), **overrides})
    if settings is None:
        return SynoSettings.model_validate(overrides)
    if "ca_cert" in overrides:
        return settings.model_copy(update={"ca_cert": overrides["ca_cert"]})
    return settings
