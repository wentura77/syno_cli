"""Проверка загруженного файла повторным чтением через File Station."""

import asyncio
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory

from syno_cli.client.file_station import SynoFileStationClient
from syno_cli.models.file_paths import file_name, remote_path
from syno_cli.models.integrity import FileIntegrity


def _checksum(path: Path) -> str:
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


async def verify_upload(files: SynoFileStationClient, source: Path, folder: str) -> str:
    """Сверяет локальный файл с копией в folder и возвращает SHA-256.

    Raises:
        TransferIntegrityError: NAS вернул другие данные.
        DsmApiError: DSM не разрешил повторное чтение.
        OSError: Невозможно прочитать файл или создать временную копию.
    """
    target = f"{remote_path(folder)}/{file_name(source.name)}"
    checksum = await asyncio.to_thread(_checksum, source)
    with TemporaryDirectory() as directory:
        await files.download_file(
            target, Path(directory) / "check", integrity=FileIntegrity(sha256=checksum)
        )
    return checksum
