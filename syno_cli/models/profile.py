"""Имена и параметры именованных HTTPS-подключений DSM."""

import re
from hashlib import sha256
from ipaddress import IPv4Address, IPv6Address
from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from syno_cli.constants import DEFAULT_HTTPS_PORT
from syno_cli.exceptions import ConfigurationError

DEFAULT_PROFILE: Final = "default"
_NUMERIC_LABEL = re.compile(r"(?:[0-9]+|0[xX][0-9a-fA-F]+)")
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
    return _parse_dns_or_ipv4(host)


class _AmbiguousAddress(ValueError):
    """Числовая запись, которую старая версия принимала как DNS-имя."""


def _parse_dns_or_ipv4(host: str) -> str:
    """Отделяет DNS-имена от числовых адресов после преобразования IDNA."""
    name = host.encode("idna").decode("ascii")
    if not re.fullmatch(r"[a-zA-Z0-9._-]+", name) or not name.strip("."):
        raise ValueError("Укажите только DNS-имя или IP-адрес NAS.")

    # Системный резолвер может трактовать 127.1 как 127.0.0.1, а 010 как восьмеричное 8.
    labels = name.removesuffix(".").split(".")
    if not all(_NUMERIC_LABEL.fullmatch(label) for label in labels):
        return name
    try:
        # Проверяем исходное значение, чтобы IDNA не превратил похожие символы в адрес.
        return str(IPv4Address(host))
    except ValueError:
        raise _AmbiguousAddress(
            "Укажите IPv4 в виде четырёх десятичных чисел без ведущих нулей."
        ) from None


class _ProfileFields(BaseModel):
    """Общие поля профиля. Порядок сериализации определяет ключ хранилища."""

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


class ConnectionProfile(_ProfileFields):
    """Публичные настройки подключения к NAS без пароля, OTP и SID."""

    @field_validator("host")
    @classmethod
    def _host(cls, value: str) -> str:
        host = parse_host(value)
        if not host:
            raise ValueError("Укажите адрес NAS.")
        return host


class LegacyNumericProfile(_ProfileFields):
    """Старый профиль только для локального удаления по исходному ключу."""

    @field_validator("host")
    @classmethod
    def _legacy_host(cls, value: str) -> str:
        # Старый CLI сохранял ASCII после IDNA и удаления краевых пробелов.
        if value.isascii() and value == value.strip():
            try:
                parse_host(value)
            except _AmbiguousAddress:
                return value
        raise ValueError("Ожидался старый неоднозначный числовой адрес.")
