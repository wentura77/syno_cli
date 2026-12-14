"""Таблицы размещения ВМ без описаний и дополнительных полей NAS."""

from rich.console import Console
from rich.table import Table
from rich.text import Text

from syno_cli.models.vmm import ClusterResources, GuestPlan, GuestSpec, ResourceRef

_LABELS = {"hosts": "Хост", "repositories": "Хранилище", "networks": "Сеть"}


def render_resources(resources: ClusterResources, console: Console) -> None:
    """Выводит имена и ID ресурсов, различая пустой и недоступный списки."""
    table = Table("Ресурс", "Имя", "ID", title="Ресурсы VMM")
    for label, items in (
        ("Хост", resources.hosts),
        ("Хранилище", resources.repositories),
        ("Сеть", resources.networks),
    ):
        if not items:
            table.add_row(label, "Список недоступен" if items is None else "Нет ресурсов", "—")
            continue
        for item in items:
            table.add_row(label, Text(item.name or "—"), Text(item.id))
    console.print(table)


def _selection(item: ResourceRef | None, query: str | None, is_checked: bool) -> Text:
    if item is not None:
        return Text(f"{item.name} ({item.id})" if item.name else item.id)
    if is_checked:
        return Text(f"{query} (не проверено)" if query else "Не выбрано")
    return Text(query or "Автовыбор")


def render_guest(spec: GuestSpec, console: Console, plan: GuestPlan | None = None) -> None:
    """Показывает параметры локального запроса или результат проверки размещения."""
    title = "Проверка размещения" if plan else "Локальный план без обращения к NAS"
    table = Table("Параметр", "Значение", title=title)
    table.add_row("ВМ", Text(spec.name))
    table.add_row(
        "Ресурсы", f"{spec.vcpu_num} vCPU, {spec.vram_size_mb} МиБ, {spec.disk_size_gb} ГиБ"
    )
    table.add_row("Хост", _selection(plan.host if plan else None, spec.host, plan is not None))
    table.add_row(
        "Хранилище",
        _selection(plan.repository if plan else None, spec.storage_name, plan is not None),
    )
    table.add_row(
        "Сеть", _selection(plan.network if plan else None, spec.network, plan is not None)
    )
    table.add_row("MAC", Text(spec.mac or "—"))
    table.add_row("ISO", Text(spec.iso_image_name or "—"))
    table.add_row("Запуск после создания", "Да" if spec.auto_start else "Нет")
    table.add_row("Автозапуск", "Да" if spec.autorun else "Нет")
    console.print(table)
    if plan and plan.unavailable:
        missing = ", ".join(_LABELS[key] for key in plan.unavailable)
        console.print(f"Недоступны списки VMM — {missing}", style="yellow")
    console.print("Виртуальная машина не создавалась.")
