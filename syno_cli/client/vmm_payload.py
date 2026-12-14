"""Формирование параметров создания ВМ для двух протоколов Synology VMM."""

import json

from syno_cli.constants import BYTES_IN_KB, DEFAULT_VMM_DEV_WEIGHT
from syno_cli.exceptions import ConfigurationError
from syno_cli.models.base import ApiData
from syno_cli.models.vmm import GuestPlan, GuestSpec

_GIB_BYTES = int(BYTES_IN_KB) ** 3
_UNMOUNTED = "unmounted"


def _disk(spec: GuestSpec) -> ApiData:
    return {
        "type": "add",
        "vdisk_mode": 1,
        "name": "Виртуальный диск 1",
        "unmap": False,
        "iops_enable": False,
        "fua": True,
        "dev_limit": 0,
        "dev_reservation": 0,
        "dev_weight": DEFAULT_VMM_DEV_WEIGHT,
        "vdisk_size": spec.disk_size_gb,
        "idx": 0,
    }


def _adapters(plan: GuestPlan) -> list[ApiData]:
    if plan.network is None:
        return []
    adapter: ApiData = {
        "prefer_sriov": False,
        "vnic_type": plan.spec.vnic_type,
        "type": "add",
        "network_id": plan.network.id,
    }
    if plan.spec.mac:
        adapter["mac"] = plan.spec.mac
    return [adapter]


def _hardware(spec: GuestSpec) -> ApiData:
    return {
        "vcpu_num": str(spec.vcpu_num),
        "vram_size": str(spec.vram_size_mb),
        "boot_from": '"disk"',
        "bios": '"legacy"',
        "video_card": '"vmvga"',
        "machine_type": '"pc"',
        "cpu_weight": str(spec.cpu_weight),
        "cpu_passthru": json.dumps(spec.cpu_passthrough),
        "hyperv_enlighten": json.dumps(spec.hyperv),
        "cpu_pin_num": str(spec.cpu_pin),
        "serial_console": "true",
        "usb_version": "0",
        "is_windows_vm": json.dumps(spec.is_windows),
        "use_ovmf": "false",
        "is_general_vm": "true",
        "kb_layout": '"Default"',
        "vdisk_struct": "[]",
        "usbs": json.dumps([_UNMOUNTED] * 4),
        "iso_images": json.dumps([spec.iso_image_name or _UNMOUNTED, _UNMOUNTED]),
        "vdisks": json.dumps([_disk(spec)]),
    }


def guest_parameters(plan: GuestPlan) -> ApiData:
    """Кодирует план для Guest.create. Основной API принимает размер диска в ГиБ."""
    spec = plan.spec
    repository = plan.repository.name if plan.repository else spec.storage_name or ""
    return {
        **_hardware(spec),
        "name": json.dumps(spec.name),
        "repo_id": json.dumps(plan.repository.id if plan.repository else repository),
        "repo_name": json.dumps(repository),
        "host_id": json.dumps(plan.host.id if plan.host else ""),
        "repo_host_name": json.dumps(plan.host.name if plan.host else ""),
        "poweron_after_create": json.dumps(spec.auto_start),
        "auto_sync_guest_time": json.dumps(spec.sync_time),
        "autorun": "1" if spec.autorun else "0",
        "auto_switch": "0",
        "desc": json.dumps(spec.desc),
        "guest_privilege": "[]",
        "vnics": json.dumps(_adapters(plan)),
    }


def legacy_parameters(plan: GuestPlan) -> ApiData:
    """Кодирует диск в байтах для API.Guest.create или вызывает ConfigurationError.

    Запрещает повтор по старому протоколу, если он потеряет параметры пользователя.
    """
    spec = plan.spec
    supported = GuestSpec(
        name=spec.name,
        vcpu_num=spec.vcpu_num,
        vram_size_mb=spec.vram_size_mb,
        disk_size_gb=spec.disk_size_gb,
        storage_name=spec.storage_name,
        iso_image_name=spec.iso_image_name,
    )
    if spec != supported:
        raise ConfigurationError(
            "Резервный API VMM поддерживает только имя, CPU, память, диск, хранилище и ISO."
        )
    repository = plan.repository.name if plan.repository else spec.storage_name or ""
    if plan.repository and (not repository or plan.has_ambiguous_storage_name):
        raise ConfigurationError("Резервный API требует уникальное имя хранилища VMM.")
    params: ApiData = {
        "guest_name": spec.name,
        "vcpu_num": spec.vcpu_num,
        "vram_size": spec.vram_size_mb,
        "storage_name": repository,
        "vdisks": [{"create_type": 0, "vdisk_size": spec.disk_size_gb * _GIB_BYTES}],
    }
    if spec.iso_image_name:
        params["iso_images"] = [spec.iso_image_name, _UNMOUNTED]
    return params
