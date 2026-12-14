"""Правила запуска Docker без обращения к сети, файловой системе или окружению ОС."""

import re
from collections.abc import Iterable
from io import StringIO
from pathlib import PurePosixPath

from dotenv.parser import parse_stream

from syno_cli.exceptions import ConfigurationError
from syno_cli.models.deployment import (
    MAX_FILE_BYTES,
    ContainerPlan,
    ImageReference,
    PortBinding,
    Variable,
    VolumeBinding,
)

_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*")
_KEY = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")
_PORTS = re.compile(r"([0-9]{1,5}):([0-9]{1,5})(?:/(tcp|udp))?")
_TAG = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}")
_COMPONENT = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
_REPOSITORY = re.compile(
    rf"(?:(?:[A-Za-z0-9.-]+|\[[0-9a-fA-F:]+\]):([0-9]{{1,5}})/)?{_COMPONENT}(?:/{_COMPONENT})*"
)
_MAX_PORT = 65535


def parse_image(image: str) -> ImageReference:
    """Отделяет тег после последнего слеша. Неверный формат вызывает ConfigurationError."""
    prefix, _, suffix = image.rpartition("/")
    name, separator, tag = suffix.partition(":")
    repository = f"{prefix}/{name}" if "/" in image else name
    return image_reference(repository, tag if separator else "latest")


def image_reference(repository: str, tag: str) -> ImageReference:
    """Проверяет раздельные поля pull в SDK. Ошибка даёт ConfigurationError."""
    match = _REPOSITORY.fullmatch(repository)
    if not match or not _TAG.fullmatch(tag):
        raise ConfigurationError("Ожидается имя образа с необязательным тегом.")
    if match[1] and not 1 <= int(match[1]) <= _MAX_PORT:
        raise ConfigurationError("Порт реестра должен быть от 1 до 65535.")
    return ImageReference(repository=repository, tag=tag)


def _check_run_image(image: str) -> None:
    name, separator, digest = image.partition("@")
    if separator and not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise ConfigurationError("После @ ожидается sha256 и 64 шестнадцатеричные цифры.")
    parse_image(name)


def absolute_path(path: str) -> str:
    """Проверяет абсолютный путь NAS или контейнера. Ошибка даёт ConfigurationError."""
    if not path.startswith("/") or not path.isprintable() or ".." in path.split("/"):
        raise ConfigurationError("Укажите абсолютный путь без переходов в родительский каталог.")
    return path


def check_text(text: str) -> None:
    """Проверяет размер и отсутствие NUL в тексте SDK. Ошибка даёт ConfigurationError."""
    try:
        if (
            "\x00" not in text
            and len(text) <= MAX_FILE_BYTES
            and len(text.encode()) <= MAX_FILE_BYTES
        ):
            return
    except UnicodeEncodeError:
        raise ConfigurationError("Ожидается текст UTF-8.") from None
    raise ConfigurationError("Ожидается текст без NUL размером до 1 МиБ.")


def _variable(key: str, value: str) -> Variable:
    if not _KEY.fullmatch(key) or "\x00" in value:
        raise ConfigurationError("Недопустимое имя переменной или символ NUL в значении.")
    return Variable(key=key, value=value)


def environment(text: str | None) -> dict[str, Variable]:
    """Читает пары .env без интерполяции. Ошибки и повторы вызывают ConfigurationError."""
    result: dict[str, Variable] = {}
    if text is None:
        return result
    check_text(text)
    with StringIO(text) as stream:
        for entry in parse_stream(stream):
            if entry.error or (entry.key is not None and entry.value is None):
                raise ConfigurationError(
                    f"Ожидается KEY=VALUE в .env, строка {entry.original.line}."
                )
            if entry.key is None or entry.value is None:
                continue
            if entry.key in result:
                raise ConfigurationError(f"Повтор переменной в .env, строка {entry.original.line}.")
            result[entry.key] = _variable(entry.key, entry.value)
    return result


def _variables(items: Iterable[str], text: str | None) -> tuple[Variable, ...]:
    values = environment(text)
    for item in items:
        key, separator, value = item.partition("=")
        if not separator:
            raise ConfigurationError("Укажите переменную в формате KEY=VALUE.")
        values[key] = _variable(key, value)
    return tuple(values.values())


def _port(item: str) -> PortBinding:
    parts = _PORTS.fullmatch(item)
    if not parts or not all(1 <= int(port) <= _MAX_PORT for port in parts.group(1, 2)):
        raise ConfigurationError("Ожидается HOST:CONTAINER[/tcp|/udp], порты от 1 до 65535.")
    return PortBinding(
        host_port=int(parts[1]),
        container_port=int(parts[2]),
        protocol="udp" if parts[3] == "udp" else "tcp",
    )


def _volume(item: str) -> VolumeBinding:
    if item.count(":") != 1:
        raise ConfigurationError("Ожидается привязка /путь-на-NAS:/путь-в-контейнере.")
    source, target = item.split(":")
    return VolumeBinding(host_volume_file=absolute_path(source), mount_point=absolute_path(target))


def prepare_container(
    name: str,
    image: str,
    ports: Iterable[str] = (),
    volumes: Iterable[str] = (),
    env_vars: Iterable[str] = (),
    *,
    env_content: str | None = None,
    auto_start: bool = True,
) -> ContainerPlan:
    """Возвращает план запуска. Ошибки и конфликты привязок вызывают ConfigurationError.

    Аргументы env_vars перекрывают одноимённые значения из текста env_content.
    """
    if not _NAME.fullmatch(name):
        raise ConfigurationError("Недопустимое имя контейнера.")
    _check_run_image(image)
    bindings = tuple(_port(item) for item in ports)
    mounts = tuple(_volume(item) for item in volumes)
    if len({(port.host_port, port.protocol) for port in bindings}) != len(bindings):
        raise ConfigurationError("Порт NAS повторяется для одного протокола.")
    if len({PurePosixPath("/", mount.mount_point.lstrip("/")) for mount in mounts}) != len(mounts):
        raise ConfigurationError("Повтор точки монтирования в контейнере.")
    return ContainerPlan(
        name=name,
        image=image,
        is_auto_start=auto_start,
        port_bindings=bindings,
        volume_bindings=mounts,
        env_variables=_variables(env_vars, env_content),
    )
