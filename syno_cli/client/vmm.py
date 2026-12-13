"""Клиент управления виртуальными машинами Synology Virtual Machine Manager (VMM)."""

import json
import logging
from collections.abc import Sequence
from typing import Optional

from syno_cli.client.base import BaseSynoClient
from syno_cli.constants import (
    BYTES_IN_KB,
    DEFAULT_VMM_CPU_WEIGHT,
    DEFAULT_VMM_DEV_WEIGHT,
    DEFAULT_VMM_DISK_GB,
    DEFAULT_VMM_RAM_MB,
    DEFAULT_VMM_VNIC_VIRTIO,
)
from syno_cli.exceptions import DsmUnsupportedApiError
from syno_cli.models.base import ApiData
from syno_cli.models.vmm import ClusterResource, Guest, Host, Network, Repository, VirtualImage

logger = logging.getLogger(__name__)


def _match_cluster_item(items: Sequence[ClusterResource], query: str | None) -> ClusterResource:
    """Выбирает ресурс по части имени или ID из непустого списка VMM."""
    if query:
        key = query.casefold()
        for item in items:
            if key in item.name.casefold() or key == item.id.casefold():
                return item
    return items[0]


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
                "SYNO.Virtualization.Guest",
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
            "SYNO.Virtualization.API.Guest",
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
        clean_name = guest_name.strip("\"'")
        try:
            return await self.base.request(
                "SYNO.Virtualization.Guest.Action",
                action,
                version=1,
                params={"guest_name": f'"{clean_name}"'},
                http_method="POST",
            )
        except DsmUnsupportedApiError:
            return await self.base.request(
                "SYNO.Virtualization.API.Guest.Action",
                action,
                version=1,
                params={"guest_name": clean_name},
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
                    "image_name": f'"{image_name}"',
                    "ds_file_path": f'"{ds_file_path}"',
                    "type": f'"{image_type.lower()}"',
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

    async def _resolve_primary_host(self) -> tuple[str, str]:
        """Определяет идентификатор и имя основного хоста кластера VMM.

        Returns:
            tuple[str, str]: Кортеж `(host_id, host_name)`.
        """
        try:
            res = await self.base.request(
                "SYNO.Virtualization.Host", "list", version=1, http_method="POST"
            )
            hosts = Host.read_many(res.get("hosts", []))
            if hosts:
                return hosts[0].id, hosts[0].name
        except DsmUnsupportedApiError:
            logger.debug("Не удалось определить основной хост VMM.")
        return "", ""

    async def _resolve_storage_repo(self, storage_name: Optional[str]) -> tuple[str, str]:
        """Определяет UUID и имя хранилища VMM (Repo).

        Args:
            storage_name: Искомое имя или подстрока имени хранилища.

        Returns:
            tuple[str, str]: Кортеж `(repo_id, repo_name)`.
        """
        try:
            res = await self.base.request(
                "SYNO.Virtualization.Repo", "list", version=1, http_method="POST"
            )
            repos = Repository.read_many(res.get("repos", []))
            if repos:
                target = _match_cluster_item(repos, storage_name)
                return target.id, target.name
        except DsmUnsupportedApiError:
            logger.debug("Не удалось определить хранилище VMM.")
        return "", storage_name or ""

    async def _resolve_network_id(self, network: Optional[str]) -> str:
        """Определяет UUID виртуальной сети VMM.

        Args:
            network: Искомое имя или UUID виртуальной сети.

        Returns:
            str: Идентификатор `network_id` или пустая строка.
        """
        try:
            res = await self.base.request(
                "SYNO.Virtualization.Network", "list", version=1, http_method="POST"
            )
            networks = Network.read_many(res.get("networks", []))
            if networks:
                target = _match_cluster_item(networks, network)
                return target.id
        except DsmUnsupportedApiError:
            logger.debug("Не удалось определить сеть VMM.")
        return ""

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
    ) -> ApiData:
        """Создает новую виртуальную машину в Synology Virtual Machine Manager.

        Args:
            name: Имя создаваемой виртуальной машины.
            vcpu_num: Количество виртуальных вычислительных ядер (vCPU).
            vram_size_mb: Объем выделяемой оперативной памяти в мегабайтах.
            storage_name: Название хранилища VMM (Repo) или его подстрока.
            disk_size_gb: Размер первичного виртуального диска в гигабайтах.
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
        """
        host_id, host_name = await self._resolve_primary_host()
        repo_id, repo_name = await self._resolve_storage_repo(storage_name)
        net_id = await self._resolve_network_id(network)

        vdisks_data = [
            {
                "type": "add",
                "vdisk_mode": 1,
                "name": "Виртуальный диск 1",
                "unmap": False,
                "iops_enable": False,
                "fua": True,
                "dev_limit": 0,
                "dev_reservation": 0,
                "dev_weight": DEFAULT_VMM_DEV_WEIGHT,
                "vdisk_size": disk_size_gb,
                "idx": 0,
            }
        ]

        vnics_data: list[ApiData] = []
        if net_id:
            vnic_entry: ApiData = {
                "prefer_sriov": False,
                "vnic_type": vnic_type,
                "type": "add",
                "network_id": net_id,
            }
            if mac:
                vnic_entry["mac"] = mac
            vnics_data.append(vnic_entry)

        iso_data = [iso_image_name, "unmounted"] if iso_image_name else ["unmounted", "unmounted"]
        clean_name = name.strip("\"'")

        params: ApiData = {
            "name": f'"{clean_name}"',
            "vcpu_num": str(vcpu_num),
            "vram_size": str(vram_size_mb),
            "repo_id": f'"{repo_id or repo_name}"',
            "repo_name": f'"{repo_name}"',
            "host_id": f'"{host_id}"',
            "repo_host_name": f'"{host_name}"',
            "boot_from": '"disk"',
            "bios": '"legacy"',
            "video_card": '"vmvga"',
            "machine_type": '"pc"',
            "cpu_weight": str(cpu_weight),
            "cpu_passthru": "true" if cpu_passthrough else "false",
            "hyperv_enlighten": "true" if hyperv else "false",
            "cpu_pin_num": str(cpu_pin),
            "poweron_after_create": "true" if auto_start else "false",
            "auto_sync_guest_time": "true" if sync_time else "false",
            "serial_console": "true",
            "usb_version": "0",
            "is_windows_vm": "true" if is_windows else "false",
            "use_ovmf": "false",
            "is_general_vm": "true",
            "autorun": "1" if autorun else "0",
            "auto_switch": "0",
            "kb_layout": '"Default"',
            "desc": f'"{desc}"',
            "guest_privilege": "[]",
            "vdisk_struct": "[]",
            "usbs": '["unmounted","unmounted","unmounted","unmounted"]',
            "iso_images": json.dumps(iso_data),
            "vdisks": json.dumps(vdisks_data),
            "vnics": json.dumps(vnics_data),
        }

        try:
            return await self.base.request(
                "SYNO.Virtualization.Guest",
                "create",
                version=1,
                params=params,
                http_method="POST",
            )
        except DsmUnsupportedApiError:
            disk_bytes = int(disk_size_gb * (BYTES_IN_KB**3))
            fallback_params: ApiData = {
                "guest_name": clean_name,
                "vcpu_num": vcpu_num,
                "vram_size": vram_size_mb,
                "storage_name": storage_name or repo_name,
                "vdisks": [{"create_type": 0, "vdisk_size": disk_bytes}],
            }
            if iso_image_name:
                fallback_params["iso_images"] = [iso_image_name, "unmounted"]
            return await self.base.request(
                "SYNO.Virtualization.API.Guest",
                "create",
                version=1,
                params=fallback_params,
                http_method="POST",
            )

    async def create_snapshot(self, guest_name: str, description: str = "") -> ApiData:
        """Создает мгновенный снимок (snapshot) состояния виртуальной машины.

        Args:
            guest_name: Имя виртуальной машины.
            description: Описание снимка.

        Returns:
            ApiData: Информация о созданном снимке.
        """
        clean_name = guest_name.strip("\"'")
        try:
            return await self.base.request(
                "SYNO.Virtualization.Snapshot",
                "create",
                version=1,
                params={"guest_name": f'"{clean_name}"', "description": f'"{description}"'},
                http_method="POST",
            )
        except DsmUnsupportedApiError:
            return await self.base.request(
                "SYNO.Virtualization.API.Snapshot",
                "create",
                version=1,
                params={"guest_name": clean_name, "description": description},
                http_method="POST",
            )
