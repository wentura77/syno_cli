"""Клиент мониторинга системных ресурсов, хранилища и питания Synology DSM."""

from syno_cli.client.base import BaseSynoClient
from syno_cli.models.base import ApiData
from syno_cli.models.core import StorageInfo, SystemInfo, Utilization


class SynoCoreClient:
    """
    Клиент для работы с системными интерфейсами `SYNO.Core.*` и `SYNO.Storage.*`.

    Позволяет получать информацию о системе, загрузке CPU/RAM, состоянии RAID-пулов,
    физических дисков и управлять питанием NAS.
    """

    def __init__(self, base: BaseSynoClient) -> None:
        """
        Инициализирует клиент системного мониторинга.

        Args:
            base (BaseSynoClient): Экземпляр базового клиента DSM.
        """
        self.base = base

    async def get_system_info(self) -> ApiData:
        """
        Получает общую информацию об устройстве (модель, версия DSM, температура, аптайм).

        Returns:
            ApiData: Словарь с системными характеристиками NAS.
        """
        return (await self.system_info()).as_data()

    async def system_info(self) -> SystemInfo:
        """Возвращает SystemInfo из SYNO.Core.System или вызывает DsmApiError при ошибке DSM."""
        data = await self.base.request("SYNO.Core.System", "info", version=1)
        return SystemInfo.read(data)

    async def get_system_status(self) -> ApiData:
        """
        Алиас для получения общей информации об устройстве (для обратной совместимости SDK).

        Returns:
            ApiData: Словарь с системными характеристиками NAS.
        """
        return await self.get_system_info()

    async def get_utilization(self) -> ApiData:
        """Получает текущие показатели загрузки CPU, использования памяти и сети.

        Returns:
            ApiData: Метрики утилизации ресурсов (`cpu`, `memory`, `network`).
        """
        return (await self.utilization()).as_data()

    async def utilization(self) -> Utilization:
        """Возвращает Utilization из SYNO.Core.System.Utilization или вызывает DsmApiError при ошибке DSM."""
        data = await self.base.request("SYNO.Core.System.Utilization", "get", version=1)
        return Utilization.read(data)

    async def get_storage_info(self) -> ApiData:
        """Запрашивает состояние дисковой подсистемы: томов, пулов хранения и физических дисков.

        Returns:
            ApiData: Структура с полями `disks`, `storagePools` и `volumes`.
        """
        return (await self.storage_info()).as_data()

    async def storage_info(self) -> StorageInfo:
        """Возвращает StorageInfo из SYNO.Storage.CGI.Storage или вызывает DsmApiError при ошибке DSM."""
        data = await self.base.request("SYNO.Storage.CGI.Storage", "load_info", version=1)
        return StorageInfo.read(data)

    async def reboot(self) -> ApiData:
        """
        Отправляет команду безопасной перезагрузки Synology NAS.

        Returns:
            ApiData: Ответ сервера о запуске перезагрузки.
        """
        return await self.base.request("SYNO.Core.System", "reboot", version=1, http_method="POST")

    async def shutdown(self) -> ApiData:
        """
        Отправляет команду безопасного выключения Synology NAS.

        Returns:
            ApiData: Ответ сервера о запуске завершения работы.
        """
        return await self.base.request(
            "SYNO.Core.System", "shutdown", version=1, http_method="POST"
        )
