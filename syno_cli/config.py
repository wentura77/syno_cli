"""Модуль конфигурации подключения к Synology NAS с поддержкой platformdirs и шифрования."""

import re
from ipaddress import IPv6Address
from pathlib import Path
from typing import Literal, Optional

from platformdirs import user_cache_dir, user_config_dir
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from syno_cli.constants import DEFAULT_HTTPS_PORT
from syno_cli.exceptions import ConfigurationError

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

    @field_validator("host")
    @classmethod
    def _parse_host(cls, value: str) -> str:
        host = value.strip()
        if not host:
            return ""
        if ":" in host:
            try:
                address = host[1:-1] if host.startswith("[") and host.endswith("]") else host
                if "%" in address:
                    raise ValueError
                return f"[{IPv6Address(address)}]"
            except ValueError:
                raise ValueError("Укажите IPv6 без схемы, порта или зоны.") from None
        name = host.encode("idna").decode("ascii")
        if not re.fullmatch(r"[a-zA-Z0-9._-]+", name) or not name.strip("."):
            raise ValueError("Укажите только DNS-имя или IP-адрес NAS.")
        return name

    def require_connection(self) -> None:
        """Проверяет параметры до обращения к сети.

        Raises:
            ConfigurationError: Адрес или учетные данные отсутствуют.
        """
        if not self.host:
            raise ConfigurationError("Укажите адрес NAS в SYNO_HOST.")
        if not self.user.strip() or not self.password:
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

        creds = get_credentials(self.session_backend, self.credentials_file)
        if creds and (not self.user or self.user == creds[0]):
            self.user, self.password = creds


def __getattr__(name: str) -> SynoSettings:
    """Возвращает настройки при явном импорте settings для совместимости с SDK."""
    if name != "settings":
        raise AttributeError(name)
    config = SynoSettings()
    config.load_secured_credentials()
    return config
