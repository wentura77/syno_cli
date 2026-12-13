"""Клиент работы с системными журналами событий (Log Center) в Synology DSM."""

import logging
from typing import Any, Optional

from syno_cli.client.base import BaseSynoClient
from syno_cli.client.protocol import records
from syno_cli.constants import DEFAULT_LOG_LINES
from syno_cli.exceptions import DsmUnsupportedApiError

logger = logging.getLogger(__name__)


class SynoLogsClient:
    """Клиент для взаимодействия с API SYNO.Core.SyslogClient.*."""

    def __init__(self, base: BaseSynoClient) -> None:
        """Инициализирует клиент журналов.

        Args:
            base: Экземпляр базового клиента DSM.
        """
        self.base = base

    async def list_logs(
        self,
        level: Optional[str] = None,
        limit: int = DEFAULT_LOG_LINES,
        offset: int = 0,
        keyword: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """Запрашивает системные логи DSM.

        Args:
            level: Фильтр критичности (`info`, `warn`, `err`).
            limit: Количество записей.
            offset: Смещение выборки.
            keyword: Ключевое слово для поиска.

        Returns:
            list[dict[str, Any]]: Список записей системного журнала.
        """
        params: dict[str, Any] = {"limit": limit, "offset": offset}
        if level:
            params["level"] = level
        if keyword:
            params["keyword"] = keyword

        try:
            data = await self.base.request(
                "SYNO.Core.SyslogClient.Log",
                "list",
                version=1,
                params=params,
            )
            items = data.get("items", data.get("logs", []))
            if isinstance(items, list):
                return records(items)
        except DsmUnsupportedApiError:
            logger.debug("Журнал недоступен через основной API, используется резервный.")

        data = await self.base.request(
            "SYNO.Core.SyslogClient.Setting.Log",
            "list",
            version=1,
            params=params,
        )
        items = data.get("items", data.get("logs", []))
        return records(items) if isinstance(items, list) else []
