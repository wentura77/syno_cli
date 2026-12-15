"""Публичный асинхронный клиент Synology DSM Web API."""

from pathlib import Path
from types import TracebackType

import httpx

from syno_cli.client import discovery, streaming
from syno_cli.client.download_target import DownloadTarget
from syno_cli.client.protocol import ApiCall, ApiData, ApiMap, Files, Parameters, require_object
from syno_cli.client.retry import ReadRetries, can_retry_read
from syno_cli.client.session import SessionManager, select_storage
from syno_cli.client.transport import can_replay, create_client, send, serialize
from syno_cli.config import SynoSettings, connection_snapshot
from syno_cli.exceptions import ConfigurationError
from syno_cli.models.base import ApiResult
from syno_cli.models.integrity import FileIntegrity
from syno_cli.models.network import NetworkPolicy
from syno_cli.profiles import resolve_settings
from syno_cli.session_storage import BaseSessionStorage


class BaseSynoClient:
    """Совместимый интерфейс SDK для вызовов DSM через общую сессию HTTPX."""

    def __init__(
        self,
        config: SynoSettings | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        session_backend: str | None = None,
        *,
        profile: str | None = None,
        is_insecure: bool = False,
        storage: BaseSessionStorage | None = None,
        network: NetworkPolicy = NetworkPolicy(),
    ) -> None:
        """Собирает клиент из настроек, транспорта и хранилища.

        Args:
            config: Конфигурация NAS или настройки из окружения.
            transport: Транспорт HTTPX для всех подсистем.
            session_backend: Явно выбранный тип хранилища сессии.
            profile: Имя профиля DSM вместо config.
            is_insecure: Отключить проверку сертификата для этого клиента.
            network: Таймауты HTTPX и лимит повторов чтения при временных сбоях.
            storage: Готовое хранилище с приоритетом над session_backend.

        Raises:
            ConfigurationError: Неполные параметры подключения или неверные настройки TLS.
        """
        self.config = connection_snapshot(resolve_settings(profile, config))
        if self.config.profile_key and session_backend not in {None, self.config.session_backend}:
            raise ConfigurationError("Хранилище сессии задано профилем.")
        self.config.require_host()
        self.config.load_secured_credentials()
        self.config.require_connection()
        backend = storage if storage is not None else select_storage(self.config, session_backend)
        self.network = network
        self._session = SessionManager(
            lambda: create_client(self.config, transport, is_insecure, network),
            self.config,
            backend,
            is_insecure,
            network,
        )
        self.client = self._session.client

    @property
    def storage(self) -> BaseSessionStorage:
        """Возвращает хранилище текущей сессии."""
        return self._session.storage

    @storage.setter
    def storage(self, value: BaseSessionStorage) -> None:
        self._session.storage = value

    @property
    def sid(self) -> str | None:
        """Возвращает идентификатор сессии или None до входа."""
        return self._session.sid

    @sid.setter
    def sid(self, value: str | None) -> None:
        self._session.sid = value

    @property
    def api_map(self) -> ApiMap:
        """Возвращает карту доступных интерфейсов DSM."""
        return self._session.api_map

    @api_map.setter
    def api_map(self, value: ApiMap) -> None:
        self._session.api_map = value

    def clear_session(self) -> None:
        """Очищает сессию в памяти и хранилище без обращения к серверу."""
        self._session.clear()

    async def ensure_authenticated(self) -> None:
        """Обеспечивает вход и обнаружение API. Отказ DSM вызывает DsmAuthError."""
        await self._session.ensure()

    async def discover_apis(self) -> ApiMap:
        """Обновляет и возвращает карту API. Некорректный ответ вызывает DsmApiError."""
        return await self._session.discover()

    async def login(self, otp_code: str | None = None) -> str:
        """Выполняет вход с необязательным OTP. Возвращает SID или вызывает DsmAuthError."""
        return await self._session.login(otp_code)

    async def logout(self) -> None:
        """Завершает сессию и очищает локальные данные даже при ошибке.

        Raises:
            DsmApiError: DSM не подтвердил выход.
            httpx.HTTPError: Ошибка HTTP или транспорта.
        """
        await self._session.logout()

    def resolve_endpoint(self, api_name: str, default_version: int = 1) -> tuple[str, int]:
        """Возвращает CGI-путь и версию API, используя default_version при отсутствии версии."""
        return discovery.resolve(self.api_map, api_name, default_version)

    async def request(
        self,
        api_name: str,
        method: str,
        version: int | None = None,
        params: Parameters | None = None,
        http_method: str = "GET",
        files: Files | None = None,
        timeout: httpx.Timeout | None = None,
        retry_auth: bool = True,
    ) -> ApiData:
        """Выполняет запрос и возвращает проверенные поля data из ответа DSM.

        Args:
            api_name: Название API.
            method: Метод DSM.
            version: Версия с приоритетом над картой API.
            params: Параметры метода.
            http_method: GET или POST.
            files: Части multipart для POST.
            timeout: Индивидуальные таймауты HTTPX.
            retry_auth: Повторить один раз после истечения сессии.

        Raises:
            DsmApiError: Отказ DSM или некорректный ответ.
            httpx.HTTPError: Ошибка HTTP или транспорта.
            OSError: Сбой ввода-вывода.
            ValueError: Неподдерживаемый метод или файлы вне POST.
        """
        result = await self._request(
            api_name, method, version, params, http_method, files, timeout, retry_auth
        )
        return require_object(result, api_name)

    async def request_batch(
        self, api_name: str, method: str, params: Parameters, version: int = 1
    ) -> ApiResult:
        """Отправляет пакетный POST, сохраняя индивидуальные результаты DSM.

        Args:
            api_name: Интерфейс DSM.
            method: Действие над группой объектов.
            params: Аргументы пакетной операции.
            version: Версия API.

        Returns:
            Словарь общей операции или список записей по объектам.

        Raises:
            DsmApiError: Отказ DSM или некорректная структура ответа.
            httpx.HTTPError: Ошибка HTTP или транспорта.
            OSError: Сбой ввода-вывода.
        """
        return await self._request(api_name, method, version, params, "POST", None, None, True)

    async def _request(
        self,
        api_name: str,
        method: str,
        version: int | None,
        params: Parameters | None,
        http_method: str,
        files: Files | None,
        timeout: httpx.Timeout | None,
        retry_auth: bool,
    ) -> ApiResult:
        verb = http_method.upper()
        if verb not in {"GET", "POST"} or (files and verb != "POST"):
            raise ValueError("Поддерживаются GET и POST, файлы передаются только через POST.")

        # Повтор должен использовать те же значения, даже если вызывающий изменил список.
        fields = serialize(params or {})
        retries = ReadRetries(self.network.retries if can_retry_read(verb, api_name, method) else 0)

        async def invoke(sid: str) -> ApiResult:
            """Отправляет запрос с переданным SID и возвращает данные DSM."""
            path, detected = self.resolve_endpoint(api_name)
            call = ApiCall(
                api_name, method, path, version if version is not None else detected, sid
            )
            return await retries.run(lambda: send(self.client, call, fields, verb, files, timeout))

        return await self._session.execute(invoke, retry_auth and can_replay(files))

    async def stream_download(
        self,
        api_name: str,
        method: str,
        params: Parameters,
        target_file: Path,
        default_version: int = 2,
        progress_callback: streaming.ProgressCallback | None = None,
        retry_auth: bool = True,
        *,
        integrity: FileIntegrity = FileIntegrity(),
    ) -> Path:
        """Скачивает файл и возвращает путь после успешного завершения.

        Args:
            api_name: Название API.
            method: Метод DSM.
            params: Параметры скачивания.
            target_file: Локальный путь назначения.
            default_version: Резервная версия API.
            integrity: Проверки размера и SHA-256 до замены файла.
            progress_callback: Обработчик загруженного и полного размера в байтах.
            retry_auth: Повторить один раз после истечения сессии.

        Raises:
            DsmApiError: Ошибка DSM вместо файла.
            httpx.HTTPError: Ошибка HTTP или транспорта.
            ConfigurationError: Небезопасный тип файла назначения.
            OSError: Ошибка записи на диск или конфликт с локальным изменением.
        """

        target = DownloadTarget.capture(target_file)

        async def invoke(sid: str) -> Path:
            """Скачивает файл с переданным SID и возвращает итоговый путь."""
            path, version = self.resolve_endpoint(api_name, default_version)
            call = ApiCall(api_name, method, path, version, sid)
            return await streaming.download(
                self.client, call, params, target, progress_callback, integrity
            )

        return await self._session.execute(invoke, retry_auth)

    async def __aenter__(self) -> "BaseSynoClient":
        """Возвращает клиент для использования в async with."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Закрывает соединения при любом выходе из контекста."""
        await self.close()

    async def close(self) -> None:
        """Закрывает HTTP-клиент без завершения сохранённой сессии DSM."""
        await self.client.aclose()
