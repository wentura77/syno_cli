"""Клиент управления пакетом Container Manager (Docker) через DSM Web API."""

from typing import Optional

from syno_cli.client.base import BaseSynoClient
from syno_cli.constants import DEFAULT_DOCKER_LOG_TAIL
from syno_cli.models.base import ApiData
from syno_cli.models.docker import (
    ComposeProject,
    Container,
    ContainerInspection,
    ContainerStats,
    DockerImage,
    DockerLog,
    DockerLogs,
)


def _parse_port_bindings(ports: list[str]) -> list[ApiData]:
    """Преобразует список строк `HOST:CONTAINER` в формат привязки портов DSM Docker.

    Args:
        ports: Список строк вида `["8080:80"]`.

    Returns:
        list[ApiData]: Список словарей конфигурации портов.
    """
    bindings: list[ApiData] = []
    for item in ports:
        parts = item.split(":")
        if len(parts) == 2:
            bindings.append(
                {
                    "host_port": int(parts[0]),
                    "container_port": int(parts[1]),
                    "protocol": "tcp",
                }
            )
    return bindings


def _parse_volume_bindings(volumes: list[str]) -> list[ApiData]:
    """Преобразует список строк `/host:/container` в формат монтирования томов DSM.

    Args:
        volumes: Список строк монтирования.

    Returns:
        list[ApiData]: Список словарей конфигурации томов.
    """
    binds: list[ApiData] = []
    for item in volumes:
        parts = item.split(":")
        if len(parts) == 2:
            binds.append(
                {
                    "host_volume_file": parts[0],
                    "mount_point": parts[1],
                    "type": "bind",
                }
            )
    return binds


def _parse_env_variables(env_vars: list[str]) -> list[ApiData]:
    """Преобразует список строк `KEY=VALUE` в список словарей переменных окружения.

    Args:
        env_vars: Список строк переменных окружения.

    Returns:
        list[ApiData]: Список словарей `{"key": ..., "value": ...}`.
    """
    return [
        {"key": item.split("=", 1)[0], "value": item.split("=", 1)[1] if "=" in item else ""}
        for item in env_vars
    ]


def _format_log_entry(item: str | DockerLog) -> str:
    """Форматирует одну запись лога Docker или Compose в строку `[stream] text`.

    Args:
        item: Запись лога (словарь или строка).

    Returns:
        str: Отформатированная строка лога.
    """
    if isinstance(item, str):
        return item.strip()
    text = (item.text or item.log or item.msg or "").strip()
    stream_type = item.stream or "stdout"
    return f"[{stream_type}] {text}"


class SynoDockerClient:
    """
    Клиент для взаимодействия с интерфейсами `SYNO.Docker.*`.

    Обеспечивает управление контейнерами, локальными и удаленными образами,
    а также проектами Docker Compose (Container Manager в DSM 7.2+).
    """

    def __init__(self, base: BaseSynoClient) -> None:
        """
        Инициализирует Docker-клиент.

        Args:
            base (BaseSynoClient): Экземпляр базового клиента DSM.
        """
        self.base = base

    async def list_containers(self) -> list[ApiData]:
        """
        Возвращает список всех контейнеров и их текущее состояние.

        Returns:
            list[ApiData]: Список словарей с параметрами контейнеров.
        """
        return [item.as_data() for item in await self.containers()]

    async def containers(self) -> list[Container]:
        """Возвращает контейнеры. При отказе или неверном ответе вызывает DsmApiError."""
        data = await self.base.request(
            "SYNO.Docker.Container",
            "list",
            version=1,
            params={"limit": -1, "offset": 0},
        )
        return Container.read_many(data.get("containers", []))

    async def start_container(self, name: str) -> ApiData:
        """
        Запускает остановленный контейнер по его имени.

        Args:
            name (str): Имя контейнера в Container Manager.

        Returns:
            ApiData: Результат запуска.
        """
        return await self.base.request(
            "SYNO.Docker.Container",
            "start",
            version=1,
            params={"name": name},
            http_method="POST",
        )

    async def stop_container(self, name: str) -> ApiData:
        """
        Останавливает работающий контейнер по его имени.

        Args:
            name (str): Имя контейнера.

        Returns:
            ApiData: Результат остановки.
        """
        return await self.base.request(
            "SYNO.Docker.Container",
            "stop",
            version=1,
            params={"name": name},
            http_method="POST",
        )

    async def restart_container(self, name: str) -> ApiData:
        """
        Перезапускает контейнер по его имени.

        Args:
            name (str): Имя контейнера.

        Returns:
            ApiData: Результат перезапуска.
        """
        return await self.base.request(
            "SYNO.Docker.Container",
            "restart",
            version=1,
            params={"name": name},
            http_method="POST",
        )

    async def list_images(self) -> list[ApiData]:
        """
        Возвращает список загруженных Docker-образов на NAS.

        Returns:
            list[ApiData]: Перечень образов с тегами и размерами.
        """
        return [item.as_data() for item in await self.images()]

    async def images(self) -> list[DockerImage]:
        """Возвращает образы Docker. При отказе или неверном ответе вызывает DsmApiError."""
        data = await self.base.request(
            "SYNO.Docker.Image",
            "list",
            version=1,
            params={"limit": -1, "offset": 0},
        )
        return DockerImage.read_many(data.get("images", []))

    async def pull_image(self, repository: str, tag: str = "latest") -> ApiData:
        """
        Инициирует скачивание (pull) образа из Docker Registry на Synology NAS.

        Args:
            repository (str): Имя репозитория образа (например, `nginx` или `redis`).
            tag (str): Тег образа (по умолчанию `latest`).

        Returns:
            ApiData: Информация о запущенной задаче загрузки образа.
        """
        return await self.base.request(
            "SYNO.Docker.Image",
            "pull_start",
            version=1,
            params={"repository": repository, "tag": tag},
            http_method="POST",
        )

    async def delete_container(self, name: str, force: bool = False) -> ApiData:
        """Удаляет контейнер с Synology NAS."""
        clean_name = name.lstrip("/")
        params = {
            "name": f'"{clean_name}"',
            "force": "true" if force else "false",
        }
        return await self.base.request(
            "SYNO.Docker.Container",
            "delete",
            version=1,
            params=params,
            http_method="POST",
        )

    async def get_container_stats(self, name: Optional[str] = None) -> list[ApiData]:
        """Запрашивает статистику утилизации ресурсов (CPU, RAM, сеть, диск) контейнерами.

        Args:
            name: Опциональное имя конкретного контейнера.

        Returns:
            list[ApiData]: Список метрик контейнеров.
        """
        return [item.as_data() for item in await self.container_stats(name)]

    async def container_stats(self, name: Optional[str] = None) -> list[ContainerStats]:
        """Возвращает метрики всех контейнеров или контейнера name. При отказе или неверном ответе вызывает DsmApiError."""
        params: ApiData = {"name": name} if name else {}
        data = await self.base.request(
            "SYNO.Docker.Container.Resource",
            "get",
            version=1,
            params=params,
        )
        stats = data.get("resources", data.get("containers", []))
        if isinstance(stats, dict):
            if not stats:
                return []
            return [ContainerStats.read({"name": name or "unknown", **stats})]
        return ContainerStats.read_many(stats)

    async def get_container_logs(self, name: str, tail: int = DEFAULT_DOCKER_LOG_TAIL) -> list[str]:
        """Возвращает последние строки журнала событий (логов) контейнера.

        Args:
            name: Имя контейнера.
            tail: Количество последних строк.

        Returns:
            list[str]: Список отформатированных строк лога в хронологическом порядке.
        """
        clean_name = name.lstrip("/")
        params: ApiData = {
            "name": f'"{clean_name}"',
            "limit": tail,
            "offset": 0,
            "sort_dir": '"DESC"',
        }

        data = await self.base.request(
            "SYNO.Docker.Container.Log",
            "get",
            version=1,
            params=params,
            http_method="POST",
        )
        logs = DockerLogs.read(data).logs
        return [_format_log_entry(item) for item in reversed(logs)]

    async def inspect_container(self, name: str) -> ApiData:
        """Получает детальную конфигурацию контейнера (эквивалент docker inspect).

        Args:
            name: Имя целевого контейнера.

        Returns:
            ApiData: Словарь параметров конфигурации и состояния контейнера.
        """
        return (await self.inspection(name)).as_data()

    async def inspection(self, name: str) -> ContainerInspection:
        """Возвращает конфигурацию контейнера name или вызывает DsmApiError при ошибке DSM."""
        clean_name = name.lstrip("/")
        data = await self.base.request(
            "SYNO.Docker.Container",
            "get",
            version=1,
            params={"name": f'"{clean_name}"'},
            http_method="POST",
        )
        return ContainerInspection.read(data)

    async def create_container(
        self,
        name: str,
        image: str,
        ports: Optional[list[str]] = None,
        volumes: Optional[list[str]] = None,
        env_vars: Optional[list[str]] = None,
        auto_start: bool = True,
    ) -> ApiData:
        """
        Создает и опционально запускает новый Docker-контейнер на Synology NAS.

        Args:
            name (str): Имя создаваемого контейнера.
            image (str): Образ с тегом (например, `nginx:latest`).
            ports (Optional[list[str]]): Список проброса портов вида `["8080:80"]`.
            volumes (Optional[list[str]]): Список монтируемых папок вида `["/docker/app:/data"]`.
            env_vars (Optional[list[str]]): Список переменных окружения вида `["TZ=Europe/Berlin"]`.
            auto_start (bool): Запустить ли контейнер сразу после создания.

        Returns:
            ApiData: Ответ DSM API с деталями созданного контейнера.
        """
        container_config: ApiData = {
            "name": name,
            "image": image,
            "is_auto_start": auto_start,
        }

        if ports:
            container_config["port_bindings"] = [*_parse_port_bindings(ports)]
        if volumes:
            container_config["volume_bindings"] = [*_parse_volume_bindings(volumes)]
        if env_vars:
            container_config["env_variables"] = [*_parse_env_variables(env_vars)]

        return await self.base.request(
            "SYNO.Docker.Container",
            "create",
            version=1,
            params=container_config,
            http_method="POST",
        )

    async def list_projects(self) -> list[ApiData]:
        """Получает список всех проектов Docker Compose.

        Returns:
            list[ApiData]: Список словарей описания проектов.
        """
        return [item.as_data() for item in await self.projects()]

    async def projects(self) -> list[ComposeProject]:
        """Возвращает проекты Compose. При отказе или неверном ответе вызывает DsmApiError."""
        data = await self.base.request(
            "SYNO.Docker.Project",
            "list",
            version=1,
            params={"limit": -1, "offset": 0},
        )
        return ComposeProject.read_many(data.get("projects", []))

    async def build_or_start_project(
        self,
        name: str,
        compose_content: str,
        env_content: Optional[str] = None,
        share_path: Optional[str] = None,
    ) -> ApiData:
        """Создает или обновляет и запускает проект Docker Compose (up).

        Args:
            name: Имя проекта.
            compose_content: Текст файла `docker-compose.yml`.
            env_content: Опциональный текст файла `.env`.
            share_path: Путь к папке проекта на томе NAS.

        Returns:
            ApiData: Ответ сервера.
        """
        params: ApiData = {"name": name, "content": compose_content}
        if env_content:
            params["env_content"] = env_content
        if share_path:
            params["share_path"] = share_path

        return await self.base.request(
            "SYNO.Docker.Project",
            "build",
            version=1,
            params=params,
            http_method="POST",
        )

    async def stop_project(self, name: str) -> ApiData:
        """Останавливает проект Docker Compose (down).

        Args:
            name: Имя проекта.

        Returns:
            ApiData: Ответ сервера.
        """
        return await self.base.request(
            "SYNO.Docker.Project",
            "clean",
            version=1,
            params={"name": name},
            http_method="POST",
        )

    async def restart_project(self, name: str) -> ApiData:
        """Перезапускает проект Docker Compose.

        Args:
            name: Имя проекта.

        Returns:
            ApiData: Ответ сервера.
        """
        return await self.base.request(
            "SYNO.Docker.Project",
            "restart",
            version=1,
            params={"name": name},
            http_method="POST",
        )

    async def get_project_logs(self, name: str, tail: int = DEFAULT_DOCKER_LOG_TAIL) -> list[str]:
        """Получает агрегированные логи проекта Docker Compose.

        Args:
            name: Имя проекта.
            tail: Количество последних строк.

        Returns:
            list[str]: Список строк журнала.
        """
        data = await self.base.request(
            "SYNO.Docker.Project",
            "get_log",
            version=1,
            params={"name": name, "limit": tail, "offset": 0},
        )
        logs = DockerLogs.read(data).logs
        return [_format_log_entry(item) for item in logs]
