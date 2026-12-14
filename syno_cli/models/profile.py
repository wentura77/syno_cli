"""Имена и параметры именованных HTTPS-подключений DSM."""

import re
from hashlib import sha256
from ipaddress import IPv6Address
from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from syno_cli.constants import DEFAULT_HTTPS_PORT
from syno_cli.exceptions import ConfigurationError

DEFAULT_PROFILE: Final = "default"
_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")


def profile_name(value: str) -> str:
    """Возвращает безопасное имя профиля или вызывает ConfigurationError."""
    if not _NAME.fullmatch(value):
        raise ConfigurationError(
            "Имя профиля должно начинаться с буквы или цифры. "
            "Допустимы a–z, 0–9, дефис и подчёркивание, до 63 символов."
        )
    return value


def parse_host(value: str) -> str:
    """Нормализует DNS-имя или IP-адрес. При неверном формате вызывает ValueError."""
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


class ConnectionProfile(BaseModel):
    """Публичные настройки NAS без пароля, OTP, SID и путей к секретам."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, hide_input_in_errors=True)
    name: str
    host: str
    port: int = Field(default=DEFAULT_HTTPS_PORT, ge=1, le=65535)
    backend: Literal["file", "keyring"] = "file"
    ca_cert: Path | None = None

    @field_validator("name")
    @classmethod
    def _named(cls, value: str) -> str:
        if profile_name(value) == DEFAULT_PROFILE:
            raise ConfigurationError("Имя default зарезервировано для настроек config.env.")
        return value

    @field_validator("host")
    @classmethod
    def _host(cls, value: str) -> str:
        host = parse_host(value)
        if not host:
            raise ValueError("Укажите адрес NAS.")
        return host

    @field_validator("ca_cert")
    @classmethod
    def _absolute_ca(cls, value: Path | None) -> Path | None:
        if value is not None and not value.is_absolute():
            raise ValueError("Укажите абсолютный путь к сертификату CA.")
        return value

    @property
    def storage_key(self) -> str:
        """Возвращает ключ для изоляции секретов по имени и параметрам подключения."""
        return sha256(self.model_dump_json().encode("utf-8")).hexdigest()
