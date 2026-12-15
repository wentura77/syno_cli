"""Клиент управления виртуальными машинами Synology Virtual Machine Manager (VMM)."""

import json
import logging
from typing import Optional

from syno_cli.client.base import BaseSynoClient
from syno_cli.client.vmm_payload import guest_parameters, legacy_parameters
from syno_cli.constants import (
    DEFAULT_VMM_CPU_WEIGHT,
    DEFAULT_VMM_DISK_GB,
    DEFAULT_VMM_RAM_MB,
    DEFAULT_VMM_VNIC_VIRTIO,
    DSM_ERR_UNKNOWN,
)
from syno_cli.exceptions import DsmApiError, DsmUnsupportedApiError
from syno_cli.models.base import ApiData
from syno_cli.models.vmm import (
    ClusterResource,
    ClusterResources,
    Guest,
    GuestPlan,
    GuestSpec,
    Host,
    Network,
    Repository,
    ResourceRef,
    VirtualImage,
)
from syno_cli.vm_planning import plan_guest

logger = logging.getLogger(__name__)
_GUEST_API = "SYNO.Virtualization.Guest"
_LEGACY_GUEST_API = "SYNO.Virtualization.API.Guest"


class SynoVmmClient:
    """Клиент для работы с API виртуализации `SYNO.Virtualization.*`."""

    def __init__(self, base: BaseSynoClient) -> None:
        """Инициализирует клиент Virtual Machine Manager.

        Args:
            base: Экземпляр базового клиента DSM.
        """
        self.base = base

    async def list_guests(self) -> list[ApiData]:
        """Получает список всех виртуальных машин в кластере VMM.

        Returns:
            list[ApiData]: Список словарей с характеристиками и статусом ВМ.
        """
        return [item.as_data() for item in await self.guests()]

    async def guests(self) -> list[Guest]:
        """Возвращает виртуальные машины. При отказе или неверном ответе вызывает DsmApiError."""
        try:
            data = await self.base.request(
                _GUEST_API,
                "list",
                version=1,
                params={"additional": "true"},
            )
            guests = Guest.read_many(data.get("guests", []))
            if guests:
                return guests
        except DsmUnsupportedApiError:
            logger.debug("Не удалось запросить список ВМ, используется резервный API.")

        data = await self.base.request(
            _LEGACY_GUEST_API,
            "list",
            version=1,
            params={"additional": "true"},
        )
        return Guest.read_many(data.get("guests", []))

    async def guest_power_action(self, guest_name: str, action: str) -> ApiData:
        """Выполняет действие над питанием виртуальной машины.

        Args:
            guest_name: Имя виртуальной машины.
            action: Действие (`poweron`, `shutdown`, `poweroff`, `restart`).

        Returns:
            ApiData: Ответ сервера о выполнении операции.
        """
        try:
            return await self.base.request(
                "SYNO.Virtualization.Guest.Action",
                action,
                version=1,
                params={"guest_name": json.dumps(guest_name)},
                http_method="POST",
            )
        except DsmUnsupportedApiError:
            return await self.base.request(
                "SYNO.Virtualization.API.Guest.Action",
                action,
                version=1,
                params={"guest_name": guest_name},
                http_method="POST",
            )

    async def list_images(self) -> list[ApiData]:
        """Возвращает список зарегистрированных ISO-образов и шаблонов дисков в VMM.

        Returns:
            list[ApiData]: Список образов в хранилище VMM.
        """
        return [item.as_data() for item in await self.images()]

    async def images(self) -> list[VirtualImage]:
        """Возвращает образы VMM. При отказе или неверном ответе вызывает DsmApiError."""
        try:
            data = await self.base.request("SYNO.Virtualization.Guest.Image", "list", version=1)
            images = VirtualImage.read_many(data.get("images", []))
            if images:
                return images
        except DsmUnsupportedApiError:
            logger.debug("Не удалось запросить образы, используется резервный API.")

        data = await self.base.request("SYNO.Virtualization.API.Guest.Image", "list", version=1)
        return VirtualImage.read_many(data.get("images", []))

    async def import_image(
        self,
        image_name: str,
        ds_file_path: str,
        image_type: str = "iso",
        storage_names: Optional[list[str]] = None,
    ) -> ApiData:
        """Создает/импортирует новый образ (ISO или диск/OVA) в репозиторий VMM из папки NAS.

        Args:
            image_name: Имя создаваемого образа в VMM.
            ds_file_path: Путь к файлу образа на томе Synology (например, `/isos/ubuntu.iso`).
            image_type: Тип образа (`iso`, `vdisk`, `ova`).
            storage_names: Список имен хранилищ VMM для размещения образа.

        Returns:
            ApiData: Данные созданной задачи импорта образа.
        """
        storages = storage_names or ["default_storage"]
        try:
            return await self.base.request(
                "SYNO.Virtualization.Guest.Image",
                "create",
                version=1,
                params={
                    "image_name": json.dumps(image_name),
                    "ds_file_path": json.dumps(ds_file_path),
                    "type": json.dumps(image_type.lower()),
                    "storage_names": json.dumps(storages),
                },
                http_method="POST",
            )
        except DsmUnsupportedApiError:
            return await self.base.request(
                "SYNO.Virtualization.API.Guest.Image",
                "create",
                version=1,
                params={
                    "image_name": image_name,
                    "ds_file_path": ds_file_path,
                    "type": image_type.lower(),
                    "storage_names": [*storages],
                },
                http_method="POST",
            )

    async def _resources(
        self,
        api: str,
        key: str,
        model: type[ClusterResource],
    ) -> tuple[ResourceRef, ...] | None:
        try:
            response = await self.base.request(api, "list", version=1, http_method="POST")
        except DsmUnsupportedApiError as error:
            if error.api_name != api:
                raise
            return None
        # На старых DSM пустой объект означает, что каталог не предоставлен.
        if not response:
            return None
        items = model.read_many(response.get(key))
        if len({item.id.casefold() for item in items}) != len(items):
            raise DsmApiError(DSM_ERR_UNKNOWN, api, "Повтор ID ресурса VMM")
        return tuple(ResourceRef(id=item.id, name=item.name) for item in items)

    async def resources(self) -> ClusterResources:
        """Получает хосты, хранилища и сети VMM без служебных полей DSM.

        Для недоступных списков возвращает None. При отказе в доступе или повреждении
        ответа вызывает DsmApiError.
        """
        return ClusterResources(
            hosts=await self._resources("SYNO.Virtualization.Host", "hosts", Host),
            repositories=await self._resources("SYNO.Virtualization.Repo", "repos", Repository),
            networks=await self._resources("SYNO.Virtualization.Network", "networks", Network),
        )

    async def plan_guest(self, spec: GuestSpec) -> GuestPlan:
        """Возвращает план без создания ВМ. Некорректная спецификация вызывает ValidationError.

        Ошибки выбора ресурсов вызывают ConfigurationError, отказ DSM — DsmApiError.
        """
        checked = GuestSpec.model_validate(spec)
        return plan_guest(checked, await self.resources())

    async def create_guest(
        self,
        name: str,
        vcpu_num: int = 1,
        vram_size_mb: int = DEFAULT_VMM_RAM_MB,
        storage_name: Optional[str] = None,
        disk_size_gb: int = DEFAULT_VMM_DISK_GB,
        iso_image_name: Optional[str] = None,
        auto_start: bool = False,
        autorun: bool = False,
        sync_time: bool = True,
        is_windows: bool = False,
        desc: str = "",
        network: Optional[str] = None,
        mac: Optional[str] = None,
        vnic_type: int = DEFAULT_VMM_VNIC_VIRTIO,
        cpu_passthrough: bool = True,
        hyperv: bool = True,
        cpu_weight: int = DEFAULT_VMM_CPU_WEIGHT,
        cpu_pin: int = 0,
        *,
        host: str | None = None,
    ) -> ApiData:
        """Создает новую виртуальную машину в Synology Virtual Machine Manager.

        Args:
            name: Имя создаваемой виртуальной машины.
            host: Имя или ID хоста кластера.
            vcpu_num: Количество виртуальных вычислительных ядер (vCPU).
            vram_size_mb: Объем выделяемой оперативной памяти в МиБ.
            storage_name: Название хранилища VMM (Repo) или его подстрока.
            disk_size_gb: Размер первичного виртуального диска в ГиБ.
            iso_image_name: Путь к установочному ISO-образу или его имя в VMM.
            auto_start: Запустить ли виртуальную машину сразу после создания.
            autorun: Автоматически запускать ВМ при загрузке или перезапуске NAS.
            sync_time: Синхронизировать ли системные часы гостевой ОС с хостом DSM.
            is_windows: Применять ли системные оптимизации профиля Microsoft Windows.
            desc: Пользовательское описание и заметки к виртуальной машине.
            network: Название или UUID виртуальной сети VMM для подключения интерфейса.
            mac: Статический аппаратный MAC-адрес виртуальной сетевой карты.
            vnic_type: Числовой идентификатор модели сетевого адаптера (1 — VirtIO).
            cpu_passthrough: Передавать ли процессорные флаги хоста гостевой ОС.
            hyperv: Включить ли расширения просвещения Hyper-V.
            cpu_weight: Относительный вес приоритета планировщика CPU.
            cpu_pin: Номер или маска привязки к физическим ядрам процессора (0 — отключено).

        Returns:
            ApiData: Ответ сервера с метаданными созданной виртуальной машины.

        Raises:
            ValidationError: Некорректные параметры ВМ.
            ConfigurationError: Невозможно однозначно определить размещение.
            DsmApiError: Отказ DSM при запросе ресурсов или создании ВМ.
        """
        spec = GuestSpec(
            name=name,
            vcpu_num=vcpu_num,
            vram_size_mb=vram_size_mb,
            storage_name=storage_name,
            disk_size_gb=disk_size_gb,
            iso_image_name=iso_image_name,
            auto_start=auto_start,
            autorun=autorun,
            sync_time=sync_time,
            is_windows=is_windows,
            desc=desc,
            network=network,
            mac=mac,
            vnic_type=vnic_type,
            cpu_passthrough=cpu_passthrough,
            hyperv=hyperv,
            cpu_weight=cpu_weight,
            cpu_pin=cpu_pin,
            host=host,
        )
        return await self.provision_guest(spec)

    async def provision_guest(self, spec: GuestSpec) -> ApiData:
        """Проверяет размещение и создаёт ВМ по спецификации, возвращая ответ DSM.

        Некорректные параметры вызывают ValidationError, неоднозначное размещение
        или потеря настроек — ConfigurationError. Отказ DSM вызывает DsmApiError.
        """
        plan = await self.plan_guest(spec)
        try:
            return await self._submit_guest(_GUEST_API, guest_parameters(plan))
        except DsmUnsupportedApiError as error:
            # Отказ другого API не подтверждает, что сервер отклонил именно Guest.create.
            if error.api_name != _GUEST_API:
                raise
        return await self._submit_guest(_LEGACY_GUEST_API, legacy_parameters(plan))

    async def _submit_guest(self, api: str, params: ApiData) -> ApiData:
        return await self.base.request(api, "create", version=1, params=params, http_method="POST")

    async def create_snapshot(self, guest_name: str, description: str = "") -> ApiData:
        """Создает мгновенный снимок (snapshot) состояния виртуальной машины.

        Args:
            guest_name: Имя виртуальной машины.
            description: Описание снимка.

        Returns:
            ApiData: Информация о созданном снимке.
        """
        try:
            return await self.base.request(
                "SYNO.Virtualization.Snapshot",
                "create",
                version=1,
                params={
                    "guest_name": json.dumps(guest_name),
                    "description": json.dumps(description),
                },
                http_method="POST",
            )
        except DsmUnsupportedApiError:
            return await self.base.request(
                "SYNO.Virtualization.API.Snapshot",
                "create",
                version=1,
                params={"guest_name": guest_name, "description": description},
                http_method="POST",
            )
