"""Модуль конфигурации подключения к Synology NAS с поддержкой platformdirs и шифрования."""

from pathlib import Path
from typing import Literal, Optional

from platformdirs import user_cache_dir, user_config_dir
from pydantic import Field, PrivateAttr, field_validator
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from syno_cli.constants import DEFAULT_HTTPS_PORT
from syno_cli.exceptions import ConfigurationError
from syno_cli.models.profile import parse_host

APP_NAME: str = "syno-cli"

USER_CONFIG_DIR: Path = Path(user_config_dir(APP_NAME))
USER_CONFIG_FILE: Path = USER_CONFIG_DIR / "config.env"
DEFAULT_CREDENTIALS_FILE: Path = USER_CONFIG_DIR / "credentials.enc"
LOCAL_ENV_FILE: Path = Path(".env")

USER_CACHE_DIR: Path = Path(user_cache_dir(APP_NAME))
DEFAULT_SESSION_FILE: Path = USER_CACHE_DIR / ".syno_session.json"


class SynoSettings(BaseSettings):
    """Конфигурация подключения и безопасности для Synology DSM Web API.

    Загружает параметры в следующем порядке приоритета:
    1. Переменные окружения (`SYNO_*`).
    2. Локальный файл `.env` в текущей папке.
    3. Пользовательский конфиг в `user_config_dir("syno-cli") / "config.env"`
       (например, `~/.config/syno-cli/config.env`).
    4. Зашифрованное хранилище учетных данных (`keyring` или `credentials.enc`).

    Attributes:
        host: IP-адрес или доменное имя Synology NAS.
        port: Порт DSM Web API (5000 для HTTP, 5001 для HTTPS).
        user: Имя пользователя DSM.
        password: Пароль пользователя DSM.
        ca_cert: Дополнительные доверенные сертификаты CA в формате PEM.
        secure: Использовать ли HTTPS соединение.
        otp_code: Одноразовый код 2FA (при необходимости).
        session_backend: Бэкенд хранения сессии и пароля (`'auto'`, `'file'` или `'keyring'`).
        session_file: Путь к зашифрованному файлу сессии в пользовательском кэше (`user_cache_dir`).
        credentials_file: Путь к зашифрованному файлу логина и пароля в `user_config_dir`.
    """

    host: str = ""
    port: int = Field(default=DEFAULT_HTTPS_PORT, ge=1, le=65535)
    user: str = Field(default="", repr=False)
    password: str = Field(default="", repr=False, exclude=True)
    secure: bool = True
    otp_code: Optional[str] = Field(default=None, repr=False, exclude=True)
    ca_cert: Path | None = None

    session_backend: Literal["auto", "keyring", "file"] = "file"
    session_file: Path = DEFAULT_SESSION_FILE
    credentials_file: Path = DEFAULT_CREDENTIALS_FILE

    model_config = SettingsConfigDict(
        env_prefix="SYNO_",
        env_file=(USER_CONFIG_FILE, LOCAL_ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
        validate_assignment=True,
    )

    _parse_host = field_validator("host")(parse_host)

    @property
    def profile_key(self) -> str | None:
        """Возвращает None для прежнего общего хранилища."""
        return None

    def require_host(self) -> None:
        """Проверяет наличие адреса до чтения реквизитов. При отсутствии вызывает ConfigurationError."""
        if not self.host:
            raise ConfigurationError("Укажите адрес NAS в SYNO_HOST или выполните syno_cli init.")

    def require_connection(self) -> None:
        """Проверяет параметры до обращения к сети.

        Raises:
            ConfigurationError: Адрес или учетные данные отсутствуют.
        """
        self.require_host()
        if not self.user.strip() or not self.password:
            if self.profile_key:
                raise ConfigurationError(
                    "Сохраните учётные данные выбранного профиля через auth store."
                )
            raise ConfigurationError(
                "Укажите SYNO_USER и SYNO_PASSWORD или выполните syno_cli auth store."
            )

    @property
    def base_url(self) -> str:
        """Формирует базовый URL для обращения к DSM Web API.

        Returns:
            str: Строка вида `http(s)://<host>:<port>`.
        """
        if not self.host:
            return ""
        scheme = "https" if self.secure else "http"
        return f"{scheme}://{self.host}:{self.port}"

    def load_secured_credentials(self) -> None:
        """Подгружает расшифрованные логин и пароль из хранилища, если они не заданы в `.env`."""
        if self.password:
            return
        from syno_cli.credential_storage import get_credentials

        if self.profile_key:
            creds = get_credentials(
                self.session_backend, self.credentials_file, profile_key=self.profile_key
            )
        else:
            creds = get_credentials(self.session_backend, self.credentials_file)
        if creds and (not self.user or self.user == creds[0]):
            self.user, self.password = creds


class _ExplicitSettings(SynoSettings):
    """Настройки из готового снимка без повторного чтения окружения и файлов."""

    model_config = SettingsConfigDict(env_file=None)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Исключает глобальные источники, чтобы не передать пароль другого NAS."""
        return (init_settings,)


_ProfileBinding = tuple[str, int, bool, str, Path, Path, str]


class ProfileSettings(_ExplicitSettings):
    """Настройки именованного NAS только из параметров профиля и аргументов SDK."""

    storage_key: str = Field(pattern=r"^[0-9a-f]{64}$", repr=False)

    _original: _ProfileBinding = PrivateAttr()

    def model_post_init(self, context: object) -> None:
        """Фиксирует адрес и хранилища профиля после первой проверки полей."""
        self._original = self._binding()

    def _binding(self) -> _ProfileBinding:
        # CA и реквизиты можно переопределять для одного подключения.
        return (
            self.host,
            self.port,
            self.secure,
            self.session_backend,
            self.credentials_file,
            self.session_file,
            self.storage_key,
        )

    @property
    def profile_key(self) -> str:
        """Возвращает ключ профиля. При подмене адреса или путей вызывает ConfigurationError."""
        if self._original != self._binding():
            raise ConfigurationError(
                "Адрес или хранилище профиля изменены. Загрузите профиль заново."
            )
        return self.storage_key


def connection_snapshot(settings: SynoSettings) -> SynoSettings:
    """Проверяет параметры без повторного чтения источников и возвращает независимую копию.

    Неверные поля вызывают ValidationError, изменение привязки профиля — ConfigurationError.
    """
    key = settings.profile_key
    model = ProfileSettings if isinstance(settings, ProfileSettings) else _ExplicitSettings
    # model_copy(update=...) пропускает валидацию, а model_dump() исключает пароль и OTP.
    fields = {name: value for name, value in settings if name in model.model_fields}
    snapshot = model.model_validate(fields)
    if snapshot.profile_key != key:
        raise ConfigurationError("Не удалось сохранить привязку к профилю.")
    return snapshot


def __getattr__(name: str) -> SynoSettings:
    """Возвращает настройки при явном импорте settings для совместимости с SDK."""
    if name != "settings":
        raise AttributeError(name)
    config = SynoSettings()
    config.load_secured_credentials()
    return config
