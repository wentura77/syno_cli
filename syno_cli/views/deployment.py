"""Безопасное представление запросов запуска без содержимого YAML и значений окружения."""

from rich.console import Console
from rich.text import Text

from syno_cli.models.base import ApiData
from syno_cli.models.deployment import ComposePlan, ContainerPlan, ImageReference

Plan = ContainerPlan | ComposePlan | ImageReference


def _lines(plan: Plan) -> list[str]:
    if isinstance(plan, ImageReference):
        return [f"Загрузка образа {plan.repository}:{plan.tag}"]
    if isinstance(plan, ComposePlan):
        rows = [f"Проект {plan.name}", f"Сервисы: {', '.join(plan.services)}"]
        if plan.share_path:
            rows.append(f"Путь NAS: {plan.share_path}")
        keys = plan.env_keys
    else:
        rows = [f"Контейнер {plan.name}", f"Образ: {plan.image}"]
        rows.extend(
            f"Порт: {p.host_port}:{p.container_port}/{p.protocol}" for p in plan.port_bindings
        )
        rows.extend(f"Том: {v.host_volume_file}:{v.mount_point}" for v in plan.volume_bindings)
        keys = tuple(item.key for item in plan.env_variables)
    if keys:
        rows.append(f"Переменные: {', '.join(keys)}")
    return rows


def render_preview(plan: Plan, console: Console) -> None:
    """Выводит в консоль параметры плана без интерпретации разметки из путей NAS."""
    console.print("Предварительный просмотр без подключения к NAS", style="bold cyan")
    console.print(Text("\n".join(_lines(plan))))


def deployment_result(data: ApiData) -> ApiData:
    """Оставляет в выводе CLI только идентификаторы и статус без эха конфигурации DSM."""
    return {
        key: value
        for key, value in data.items()
        if key in {"id", "name", "status", "task_id", "taskid", "job_id"}
        and isinstance(value, (str, int))
    }
