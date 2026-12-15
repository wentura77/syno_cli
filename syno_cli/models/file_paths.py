"""Проверка путей File Station независимо от ОС, на которой запущен клиент."""

import re
from pathlib import PurePosixPath

from syno_cli.exceptions import ConfigurationError

_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])", re.IGNORECASE)
_VOLUME = re.compile(r"volume(?:usb)?[0-9]+", re.IGNORECASE)


def file_name(value: str) -> str:
    """Возвращает один компонент пути или вызывает ConfigurationError при неоднозначном имени."""
    if not value or value != value.strip() or value in {".", ".."}:
        raise ConfigurationError("Укажите непустое имя без пробелов по краям, отличное от . и ..")
    if not value.isprintable() or "/" in value or "\\" in value:
        raise ConfigurationError("Имя не должно содержать разделители пути и управляющие символы.")
    return value


def local_name(value: str) -> str:
    """Исключает пути, устройства и потоки Windows до записи на диск. Ошибка — ConfigurationError."""
    name = file_name(value)
    if ":" in name or name.endswith(".") or _DEVICE.fullmatch(name.partition(".")[0].rstrip()):
        raise ConfigurationError("Небезопасное имя для локальной файловой системы.")
    return name


def remote_path(value: str, *, allow_root: bool = True) -> str:
    """Нормализует путь NAS. Недопустимый путь или защищённый корень вызывает ConfigurationError."""
    parts = [file_name(part) for part in value.removeprefix("/").rstrip("/").split("/")]
    # Физический путь /volume1/share и виртуальный /share могут обозначать одну общую папку.
    depth = 2 if _VOLUME.fullmatch(parts[0]) else 1
    if not allow_root and len(parts) <= depth:
        raise ConfigurationError("Операция с корнем тома или общей папки запрещена.")
    return "/" + "/".join(parts)


def _comparison_paths(source: str, folder: str) -> tuple[PurePosixPath, PurePosixPath]:
    origin = PurePosixPath(source.casefold())
    target = PurePosixPath(folder.casefold())
    has_source_volume = bool(_VOLUME.fullmatch(origin.parts[1]))
    has_target_volume = bool(_VOLUME.fullmatch(target.parts[1]))
    # Виртуальный путь не сообщает номер тома. Два явно указанных тома различимы.
    if has_source_volume and not has_target_volume:
        origin = PurePosixPath("/", *origin.parts[2:])
    if has_target_volume and not has_source_volume:
        target = PurePosixPath("/", *target.parts[2:])
    return origin, target


def transfer_paths(source: str, destination: str, *, is_move: bool) -> tuple[str, str]:
    """Возвращает источник и папку. Пересечение исходного и итогового путей вызывает ConfigurationError."""
    path = remote_path(source, allow_root=not is_move)
    folder = remote_path(destination)
    origin, target = _comparison_paths(path, folder)
    # DSM дописывает имя источника к папке. Итоговый путь может совпасть с его предком.
    result = target / origin.name
    if origin == result or origin in result.parents or result in origin.parents:
        raise ConfigurationError("Исходный и итоговый пути пересекаются. Выберите другую папку.")
    return path, folder


def rename_target(path: str, new_name: str) -> tuple[str, str]:
    """Возвращает путь и новое имя. Корень, неверное или прежнее имя вызывают ConfigurationError."""
    source = remote_path(path, allow_root=False)
    name = file_name(new_name)
    if PurePosixPath(source).name == name:
        raise ConfigurationError("Новое имя совпадает с текущим.")
    return source, name


def sharing_id(value: str) -> str:
    """Возвращает один ID ссылки. Недопустимый формат вызывает ConfigurationError."""
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+", value):
        raise ConfigurationError("Укажите один идентификатор ссылки File Station.")
    return value
