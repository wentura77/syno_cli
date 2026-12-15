"""CLI-команды управления Docker и Container Manager в Synology DSM."""

from pathlib import Path
from typing import Optional

import typer

from syno_cli.commands.common import CommandResult, cli_command, console
from syno_cli.commands.completion import complete_container_names
from syno_cli.commands.confirmation import ConfirmOption, DryRunOption
from syno_cli.commands.connection import create_client
from syno_cli.commands.deletion import run_deletion
from syno_cli.compose import prepare_project, validate_compose
from syno_cli.constants import DEFAULT_DOCKER_LOG_TAIL
from syno_cli.deployment import parse_image, prepare_container
from syno_cli.deployment_files import read_compose, read_environment
from syno_cli.models.deletion import Deletion
from syno_cli.views.deployment import Plan, deployment_result, render_preview
from syno_cli.views.inspection import inspection_output
from syno_cli.views.tables import (
    render_docker_containers,
    render_docker_images,
    render_docker_inspect,
    render_docker_logs,
    render_docker_projects,
    render_docker_stats,
)

docker_app = typer.Typer(help="Управление контейнерами, образами и ресурсами Docker.")


@docker_app.command("ps")
@cli_command(spinner_message="Получение списка контейнеров Docker...")
async def docker_ps(
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Вывести список всех контейнеров Docker и их текущие статусы.

    Args:
        json_output: Флаг вывода в формате JSON.

    Returns:
        CommandResult: Список контейнеров и функция отрисовки.
    """
    _ = json_output
    async with create_client() as nas:
        containers = await nas.docker.list_containers()
        return CommandResult(containers, render_docker_containers)


@docker_app.command("stats")
@cli_command(spinner_message="Опрос утилизации ресурсов контейнерами...")
async def docker_stats(
    name: Optional[str] = typer.Argument(
        None,
        autocompletion=complete_container_names,
        help="Имя конкретного контейнера (опционально)",
    ),
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Отобразить утилизацию CPU, RAM, диска и сети контейнерами в реальном времени.

    Args:
        name: Имя контейнера (опционально).
        json_output: Флаг вывода в формате JSON.

    Returns:
        CommandResult: Список метрик и функция отрисовки.
    """
    _ = json_output
    async with create_client() as nas:
        stats = await nas.docker.get_container_stats(name)
        return CommandResult(stats, render_docker_stats)


@docker_app.command("logs")
@cli_command(spinner_message="Запрос логов контейнера...")
async def docker_logs(
    name: str = typer.Argument(
        ..., autocompletion=complete_container_names, help="Имя контейнера для чтения логов"
    ),
    lines: int = typer.Option(
        DEFAULT_DOCKER_LOG_TAIL, "--lines", "-n", help="Количество выводимых строк журнала"
    ),
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Вывести последние строки журнала событий (логов) контейнера.

    Args:
        name: Имя контейнера.
        lines: Количество последних строк.
        json_output: Флаг вывода в формате JSON.

    Returns:
        CommandResult: Строки лога и функция отрисовки.
    """
    _ = json_output
    async with create_client() as nas:
        logs = await nas.docker.get_container_logs(name=name, tail=lines)
        return CommandResult(logs, render_docker_logs)


@docker_app.command("images")
@cli_command(spinner_message="Запрос локальных образов Docker...")
async def docker_images(
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Вывести список загруженных локальных Docker-образов.

    Args:
        json_output: Флаг вывода в формате JSON.

    Returns:
        CommandResult: Список образов и функция отрисовки.
    """
    _ = json_output
    async with create_client() as nas:
        images = await nas.docker.list_images()
        return CommandResult(images, render_docker_images)


def _preview(plan: Plan) -> CommandResult:
    return CommandResult(
        {"dry_run": True, **plan.model_dump(mode="json")}, lambda _: render_preview(plan, console)
    )


@docker_app.command("pull")
@cli_command()
async def docker_pull(
    image: str = typer.Argument(..., help="Образ с необязательным тегом и адресом реестра"),
    is_dry_run: DryRunOption = False,
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Проверить имя образа и запросить загрузку в DSM. Для проверки используйте --dry-run."""
    reference = parse_image(image)
    if is_dry_run:
        return _preview(reference)
    async with create_client() as nas:
        result = await nas.docker.pull_image(reference.repository, reference.tag)
    return CommandResult(
        result,
        lambda _: console.print(
            f"Запрошена загрузка образа {reference.repository}:{reference.tag}", markup=False
        ),
    )


@docker_app.command("run")
@cli_command()
async def docker_run(
    name: str = typer.Option(..., "--name", "-n", help="Имя создаваемого контейнера"),
    image: str = typer.Option(..., "--image", "-i", help="Образ (например, redis:alpine)"),
    port: Optional[list[str]] = typer.Option(
        None, "--port", "-p", help="HOST:CONTAINER[/tcp|/udp]"
    ),
    volume: Optional[list[str]] = typer.Option(None, "--volume", "-v", help="Тома /host:/cont"),
    env: Optional[list[str]] = typer.Option(
        None, "--env", "-e", help="KEY=VALUE, приоритет над файлом"
    ),
    env_file: Path | None = typer.Option(None, "--env-file", help="Локальный файл .env"),
    is_dry_run: DryRunOption = False,
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Создать и запустить контейнер или показать локальный план без значений переменных."""
    plan = prepare_container(
        name, image, port or (), volume or (), env or (), env_content=read_environment(env_file)
    )
    if is_dry_run:
        return _preview(plan)
    async with create_client() as nas:
        result = await nas.docker.deploy_container(plan)
    return CommandResult(
        deployment_result(result), lambda _: console.print(f"Запрошен запуск контейнера {name}")
    )


@docker_app.command("start")
@cli_command(spinner_message="Запуск контейнера...")
async def docker_start(
    name: str = typer.Argument(..., autocompletion=complete_container_names, help="Имя контейнера"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Запустить остановленный Docker-контейнер.

    Args:
        name: Имя контейнера.
        json_output: Флаг вывода в формате JSON.

    Returns:
        CommandResult: Ответ DSM и колбэк подтверждения.
    """
    _ = json_output
    async with create_client() as nas:
        result = await nas.docker.start_container(name)
        return CommandResult(
            result,
            lambda _: console.print(f"[bold green]✓ Контейнер '{name}' запущен[/bold green]"),
        )


@docker_app.command("stop")
@cli_command(spinner_message="Остановка контейнера...")
async def docker_stop(
    name: str = typer.Argument(..., autocompletion=complete_container_names, help="Имя контейнера"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Остановить работающий Docker-контейнер.

    Args:
        name: Имя контейнера.
        json_output: Флаг вывода в формате JSON.

    Returns:
        CommandResult: Ответ DSM и колбэк подтверждения.
    """
    _ = json_output
    async with create_client() as nas:
        result = await nas.docker.stop_container(name)
        return CommandResult(
            result,
            lambda _: console.print(f"[bold yellow]✓ Контейнер '{name}' остановлен[/bold yellow]"),
        )


@docker_app.command("restart")
@cli_command(spinner_message="Перезапуск контейнера...")
async def docker_restart(
    name: str = typer.Argument(..., autocompletion=complete_container_names, help="Имя контейнера"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Перезапустить работающий или остановленный Docker-контейнер.

    Args:
        name: Имя контейнера.
        json_output: Флаг вывода в формате JSON.

    Returns:
        CommandResult: Ответ DSM и колбэк подтверждения.
    """
    _ = json_output
    async with create_client() as nas:
        result = await nas.docker.restart_container(name)
        return CommandResult(
            result,
            lambda _: console.print(f"[bold green]✓ Контейнер '{name}' перезапущен[/bold green]"),
        )


@docker_app.command("rm", help="Удалить контейнер Docker. Для скриптов укажите --yes.")
@cli_command()
async def docker_rm(
    name: str = typer.Argument(
        ..., autocompletion=complete_container_names, help="Имя удаляемого контейнера"
    ),
    force: bool = typer.Option(
        False, "--force", "-f", help="Принудительно удалить работающий контейнер"
    ),
    is_confirmed: ConfirmOption = False,
    is_dry_run: DryRunOption = False,
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Удалить контейнер с Synology NAS.

    Args:
        name: Имя контейнера.
        force: Принудительное удаление.
        is_confirmed: Подтверждение удаления через --yes.
        is_dry_run: Предварительный просмотр без обращения к NAS.
        json_output: Флаг вывода в формате JSON.

    Returns:
        CommandResult: План или ответ DSM и функция вывода.
    """
    return await run_deletion(
        Deletion.container(name, force),
        is_confirmed=is_confirmed,
        is_dry_run=is_dry_run,
        is_json=json_output,
    )


@docker_app.command("inspect")
@cli_command(spinner_message="Запрос детальной информации о контейнере...")
async def docker_inspect(
    name: str = typer.Argument(
        ..., autocompletion=complete_container_names, help="Имя контейнера для инспекции"
    ),
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Отобразить детальные параметры конфигурации контейнера (эквивалент docker inspect)."""
    _ = json_output
    async with create_client() as nas:
        data = inspection_output(await nas.docker.inspection(name))
        return CommandResult(data, render_docker_inspect)


compose_app = typer.Typer(help="Управление мультиконтейнерными проектами Docker Compose.")
docker_app.add_typer(compose_app, name="compose")


@compose_app.command("list")
@cli_command(spinner_message="Запрос проектов Docker Compose...")
async def compose_list(
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Вывести список всех проектов Docker Compose.

    Args:
        json_output: Флаг вывода в формате JSON.

    Returns:
        CommandResult: Список проектов и функция отрисовки.
    """
    _ = json_output
    async with create_client() as nas:
        projects = await nas.docker.list_projects()
        return CommandResult(projects, render_docker_projects)


@compose_app.command("validate")
@cli_command()
async def compose_validate(
    file_path: Path = typer.Argument(..., help="Локальный путь к docker-compose.yml"),
    env_file: Path | None = typer.Option(None, "--env-file", "-e", help="Файл окружения"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Проверить структуру YAML и .env локально и показать список сервисов."""
    summary = validate_compose(read_compose(file_path), read_environment(env_file))
    return CommandResult(
        summary,
        lambda _: console.print(
            f"Структура проверена. Сервисы: {', '.join(summary.services)}", markup=False
        ),
    )


@compose_app.command("up")
@cli_command()
async def compose_up(
    name: str = typer.Argument(..., help="Имя проекта Compose"),
    file_path: Path = typer.Argument(..., help="Локальный путь к docker-compose.yml"),
    env_file: Path | None = typer.Option(None, "--env-file", "-e", help="Путь к файлу .env"),
    share_path: str | None = typer.Option(None, "--path", "-p", help="Целевой путь на томе NAS"),
    is_dry_run: DryRunOption = False,
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Проверить и развернуть проект Compose. С --dry-run только показать план."""
    plan = prepare_project(name, read_compose(file_path), read_environment(env_file), share_path)
    if is_dry_run:
        return _preview(plan)
    async with create_client() as nas:
        result = await nas.docker.deploy_project(plan)
    return CommandResult(
        deployment_result(result), lambda _: console.print(f"Запрошен запуск проекта {name}")
    )


@compose_app.command("down")
@cli_command(spinner_message="Остановка проекта Compose...")
async def compose_down(
    name: str = typer.Argument(..., help="Имя проекта Compose"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Остановить сервисы проекта Docker Compose (down).

    Args:
        name: Имя проекта.
        json_output: Флаг вывода в формате JSON.

    Returns:
        CommandResult: Ответ DSM и колбэк подтверждения.
    """
    _ = json_output
    async with create_client() as nas:
        result = await nas.docker.stop_project(name)
        return CommandResult(
            result,
            lambda _: console.print(
                f"[bold yellow]✓ Проект Compose '{name}' остановлен[/bold yellow]"
            ),
        )


@compose_app.command("restart")
@cli_command(spinner_message="Перезапуск сервисов проекта Compose...")
async def compose_restart(
    name: str = typer.Argument(..., help="Имя проекта Compose"),
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Перезапустить сервисы проекта Docker Compose.

    Args:
        name: Имя проекта.
        json_output: Флаг вывода в формате JSON.

    Returns:
        CommandResult: Ответ DSM и колбэк подтверждения.
    """
    _ = json_output
    async with create_client() as nas:
        result = await nas.docker.restart_project(name)
        return CommandResult(
            result,
            lambda _: console.print(
                f"[bold green]✓ Проект Compose '{name}' перезапущен[/bold green]"
            ),
        )


@compose_app.command("logs")
@cli_command(spinner_message="Запрос логов проекта Compose...")
async def compose_logs(
    name: str = typer.Argument(..., help="Имя проекта Compose"),
    lines: int = typer.Option(
        DEFAULT_DOCKER_LOG_TAIL, "--lines", "-n", help="Количество строк лога"
    ),
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
) -> CommandResult:
    """Вывести агрегированные логи всех сервисов проекта Compose.

    Args:
        name: Имя проекта.
        lines: Количество последних строк.
        json_output: Флаг вывода в формате JSON.

    Returns:
        CommandResult: Список строк лога и функция отрисовки.
    """
    _ = json_output
    async with create_client() as nas:
        logs = await nas.docker.get_project_logs(name=name, tail=lines)
        return CommandResult(logs, render_docker_logs)
