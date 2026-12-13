"""Записи системных журналов DSM."""

from syno_cli.models.base import DsmModel


class LogEntry(DsmModel):
    """Событие Log Center с вариантами полей основного и резервного API."""

    time: str | int | None = None
    date: str | int | None = None
    level: str | int | None = None
    user: str | None = None
    who: str | None = None
    descr: str | None = None
    msg: str | None = None
    text: str | None = None
