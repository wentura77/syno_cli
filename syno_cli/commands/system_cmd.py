"""Команды системного мониторинга и состояния дисков Synology NAS."""

import typer

from syno_cli.commands.common import CommandResult, cli_command, console
from syno_cli.commands.connection import (
    create_client,
    diagnostic_profile,
    selected_ca,
    selected_network,
)
from syno_cli.diagnostics import ConnectionReport, diagnose_connection
from syno_cli.views.tables import render_storage_disks, render_system_status

system_app = typer.Typer(help="Системный мониторинг и состояние накопителей.")


def _render_diagnostics(report: ConnectionReport) -> None:
    console.print(f"Профиль {report.profile} — сертификат HTTPS проверен.", markup=False)
    console.print(f"Интерфейсов в карте DSM — {report.api_count}.")
    console.print(f"Максимальная версия SYNO.API.Auth — {report.auth_max_version}.")
    if report.advertised_apis:
        console.print("Основные интерфейсы в карте DSM")
        for api in report.advertised_apis:
            console.print(f"  {api}")
    console.print("Вход и права пользователя не проверялись.")


@cli_command(spinner_message="Проверка HTTPS и карты API DSM...")
async def cmd_doctor(
    json_output: bool = typer.Option(False, "--json", "-j", help="Вывести отчёт в JSON"),
) -> CommandResult:
    """Проверить сертификат HTTPS и карту API DSM без пароля и входа.

    Args:
        json_output: Вывод отчёта или ошибки в формате JSON.

    Returns:
        Отчёт и функция вывода для терминала.
    """
    report = await diagnose_connection(
        profile=diagnostic_profile(), ca_cert=selected_ca(), network=selected_network()
    )
    return CommandResult(report, _render_diagnostics)


def register_system_commands(app: typer.Typer) -> None:
    """Зарегистрировать системные команды напрямую в корневое приложение CLI.

    Args:
        app: Корневой экземпляр Typer-приложения.
    """

    app.command("doctor", help="Проверить HTTPS и карту API DSM без входа.")(cmd_doctor)

    @app.command("status")
    @cli_command(spinner_message="Опрос состояния Synology NAS...")
    async def cmd_status(
        json_output: bool = typer.Option(
            False, "--json", "-j", help="Вывод в формате JSON (для CI/скриптов)"
        ),
    ) -> CommandResult:
        """Показать сводный статус Synology NAS (CPU, RAM, температура, аптайм).

        Args:
            json_output: Флаг вывода в формате JSON.

        Returns:
            CommandResult: Словарь системных метрик и функция рендеринга панели.
        """
        _ = json_output
        async with create_client() as nas:
            info = await nas.core.get_system_info()
            util = await nas.core.get_utilization()
            return CommandResult(
                {"info": info, "utilization": util},
                lambda d: render_system_status(d["info"], d["utilization"]),
            )

    @app.command("storage")
    @cli_command(spinner_message="Запрос данных дисковой подсистемы и SMART...")
    async def cmd_storage(
        json_output: bool = typer.Option(False, "--json", "-j", help="Вывод в формате JSON"),
    ) -> CommandResult:
        """Показать состояние физических дисков, температуру и статус SMART.

        Args:
            json_output: Флаг вывода в формате JSON.

        Returns:
            CommandResult: Данные о накопителях и функция рендеринга таблицы.
        """
        _ = json_output
        async with create_client() as nas:
            data = await nas.core.get_storage_info()
            return CommandResult(data, render_storage_disks)
