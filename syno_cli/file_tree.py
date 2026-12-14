"""Поиск и последовательная передача деревьев File Station с ограничением глубины."""

import os
from collections.abc import AsyncGenerator
from contextlib import aclosing
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

from syno_cli.client.file_station import SynoFileStationClient
from syno_cli.exceptions import ConfigurationError
from syno_cli.models.file_paths import file_name, local_name, remote_path
from syno_cli.models.files import DirectoryEntry, TransferSummary
from syno_cli.models.integrity import FileIntegrity

_MAX_DEPTH = 64


def _check_depth(depth: int) -> None:
    if depth > _MAX_DEPTH:
        raise ConfigurationError("Превышена допустимая глубина дерева File Station.")


async def _walk(
    files: SynoFileStationClient, root: str, relative: PurePosixPath = PurePosixPath()
) -> AsyncGenerator[tuple[PurePosixPath, DirectoryEntry], None]:
    _check_depth(len(relative.parts))
    folder = str(PurePosixPath(root) / relative)
    async with aclosing(files.iter_entries(folder)) as entries:
        async for entry in entries:
            # Строим путь только из одиночных имён. Поле path ответа DSM не задаёт путь записи.
            child = relative / file_name(entry.name)
            yield child, entry
            if entry.is_dir:
                async with aclosing(_walk(files, root, child)) as children:
                    async for record in children:
                        yield record


async def search_files(
    files: SynoFileStationClient, folder: str, pattern: str, limit: int
) -> list[str]:
    """Возвращает до limit путей по маске имени внутри folder, включая подпапки.

    Raises:
        ConfigurationError: Неверный путь, маска, лимит или глубина обхода.
        DsmApiError: DSM отклонил запрос каталога.
    """
    if not pattern or "/" in pattern or limit < 1:
        raise ConfigurationError("Укажите маску имени и положительный лимит поиска.")
    root = remote_path(folder)
    matches: list[str] = []
    async with aclosing(_walk(files, root)) as entries:
        async for relative, _ in entries:
            if fnmatchcase(relative.name, pattern):
                matches.append(f"{root}/{relative}")
                if len(matches) == limit:
                    break
    return matches


def _new_local_path(root: Path, relative: PurePosixPath) -> Path:
    path = root.joinpath(*relative.parts[:-1], local_name(relative.name))
    if path.is_symlink() or path.exists() or path.parent.resolve() != path.parent:
        raise ConfigurationError("Путь уже существует или содержит символическую ссылку.")
    return path


async def download_directory(
    files: SynoFileStationClient, folder: str, destination: Path
) -> TransferSummary:
    """Скачивает folder в новую подпапку destination и возвращает счётчики передачи.

    Raises:
        ConfigurationError: Опасный путь или совпадение имён.
        OSError: Ошибка записи, существующий каталог или несовпадение размера.
        DsmApiError: Отказ File Station.
    """
    source = remote_path(folder)
    root = destination.expanduser().resolve() / local_name(PurePosixPath(source).name)
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    summary = TransferSummary(destination=str(root))
    async with aclosing(_walk(files, source)) as entries:
        async for relative, item in entries:
            path = _new_local_path(root, relative)
            if item.is_dir:
                path.mkdir(mode=0o700)
                summary.directories += 1
                continue
            size = int(item.additional.size) if "size" in item.additional.model_fields_set else None
            await files.download_file(
                f"{source}/{relative}", path, integrity=FileIntegrity(size=size)
            )
            summary.files += 1
    return summary


async def _upload(
    files: SynoFileStationClient, source: Path, parent: str, depth: int, summary: TransferSummary
) -> None:
    _check_depth(depth)
    if source.is_symlink() or not source.is_dir():
        raise ConfigurationError("Для передачи нужен обычный каталог без символических ссылок.")
    name = file_name(source.name)
    await files.mkdir(parent, name)
    folder = f"{parent}/{name}"
    with os.scandir(source) as entries:
        for entry in entries:
            path = Path(entry.path)
            file_name(entry.name)
            if entry.is_dir(follow_symlinks=False):
                await _upload(files, path, folder, depth + 1, summary)
                summary.directories += 1
            elif entry.is_file(follow_symlinks=False):
                await files.upload_file(path, folder, overwrite=False)
                summary.files += 1
            else:
                raise ConfigurationError("Передача ссылок и специальных файлов запрещена.")


async def upload_directory(
    files: SynoFileStationClient, source: Path, destination: str
) -> TransferSummary:
    """Загружает каталог source в destination без перезаписи файлов и возвращает счётчики.

    Raises:
        ConfigurationError: Путь содержит ссылку или специальный файл.
        OSError: Ошибка чтения диска.
        DsmApiError: Отказ File Station.
    """
    folder = remote_path(destination)
    local = source.expanduser().absolute()
    summary = TransferSummary(destination=f"{folder}/{file_name(local.name)}")
    await _upload(files, local, folder, 0, summary)
    return summary
