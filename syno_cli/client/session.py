"""Жизненный цикл сессии DSM и координация одновременных запросов."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TypeVar

import httpx
from keyring.errors import KeyringError
from pydantic import ValidationError

from syno_cli.client import auth, discovery
from syno_cli.client.protocol import ApiMap
from syno_cli.client.retry import ReadRetries
from syno_cli.config import DEFAULT_SESSION_FILE, SynoSettings
from syno_cli.constants import DSM_ERR_UNKNOWN, SESSION_EXPIRED_CODES
from syno_cli.exceptions import DsmApiError, DsmAuthError
from syno_cli.models.network import NetworkPolicy
from syno_cli.models.session import CachedSession, SessionScope
from syno_cli.session_storage import BaseSessionStorage, get_session_storage, profile_session

logger = logging.getLogger(__name__)
_MISSING_DISCOVERY = frozenset({404, 405})
_Result = TypeVar("_Result")


def select_storage(config: SynoSettings, backend: str | None) -> BaseSessionStorage:
    """Выбирает хранилище по явному backend, пути кэша и настройкам клиента."""
    if config.profile_key:
        if config.session_backend == "keyring":
            return profile_session(config.profile_key)
        return get_session_storage("file", config.session_file)
    if backend is None:
        backend = "file" if config.session_file != DEFAULT_SESSION_FILE else config.session_backend
    return get_session_storage(backend=backend, file_path=config.session_file)


class SessionManager:
    """Управляет единственной сессией NAS и её кэшем в пределах экземпляра SDK."""

    def __init__(
        self,
        client_factory: Callable[[], httpx.AsyncClient],
        config: SynoSettings,
        storage: BaseSessionStorage,
        is_insecure: bool,
        network: NetworkPolicy,
    ) -> None:
        self._config = config
        self._network = network
        self.storage = storage
        self._scope: SessionScope = (
            config.base_url,
            config.user,
            is_insecure,
            str(config.ca_cert or ""),
        )
        if config.profile_key:
            self._scope = (*self._scope, config.profile_key)
        self._lock = asyncio.Lock()
        self._generation = 0
        self.sid: str | None = None
        self.api_map: ApiMap = {}
        self._has_discovered = False
        self._restore()
        # При исключении из внешнего хранилища ещё нет владельца для вызова aclose().
        self.client = client_factory()

    def _restore(self) -> None:
        try:
            data = self.storage.load()
            if not data:
                return
            session = CachedSession.model_validate(data)
            if session.scope != self._scope:
                return
        except (ValidationError, OSError, KeyringError):
            logger.debug("Не удалось восстановить сессию DSM, потребуется повторный вход.")
            return
        self.sid = session.sid
        self.api_map = session.api_map

    def _save(self) -> None:
        if not self.sid:
            return
        try:
            self.storage.save(
                {"sid": self.sid, "api_map": self.api_map, "scope": list(self._scope)}
            )
        except Exception:
            logger.warning("Не удалось сохранить кэш сессии DSM.")

    def clear(self) -> None:
        """Удаляет локальный SID, cookie HTTPX и кэш сессии."""
        self._generation += 1
        self._forget_session()

    def _forget_session(self) -> None:
        self.sid = None
        self.client.cookies.clear()
        try:
            self.storage.clear()
        except Exception:
            logger.warning("Не удалось очистить кэш сессии DSM.")

    async def discover(self) -> ApiMap:
        """Обновляет карту API и возвращает её. Ошибки DSM и HTTP передаются вызывающему."""
        self.api_map = await ReadRetries(self._network.retries).run(
            lambda: discovery.discover(self.client)
        )
        self._has_discovered = True
        self._save()
        return self.api_map

    def _check_generation(self, generation: int) -> None:
        if generation != self._generation:
            self.client.cookies.clear()
            raise DsmAuthError(DSM_ERR_UNKNOWN, auth.AUTH_API, "Сессия очищена во время входа.")

    async def _ensure_map(self) -> None:
        if self.api_map or self._has_discovered:
            return
        generation = self._generation
        try:
            await self.discover()
        except (httpx.HTTPStatusError, DsmApiError) as exc:
            # При перегрузке или отказе прокси нельзя продолжать с отправкой пароля.
            if isinstance(exc, DsmAuthError):
                raise
            if (
                isinstance(exc, httpx.HTTPStatusError)
                and exc.response.status_code not in _MISSING_DISCOVERY
            ):
                raise
            self._has_discovered = True
            logger.debug("Карта API недоступна, используются стандартные пути DSM.")

        self._check_generation(generation)

    def _auth_endpoint(self) -> tuple[str, int]:
        if auth.AUTH_API not in self.api_map:
            return auth.AUTH_PATH, auth.AUTH_VERSION
        return discovery.resolve(self.api_map, auth.AUTH_API, auth.AUTH_VERSION)

    async def _login(self, otp_code: str | None) -> str:
        generation = self._generation
        try:
            sid = await auth.login(self.client, self._config, self._auth_endpoint(), otp_code)
        except DsmAuthError:
            self.clear()
            raise
        self._check_generation(generation)
        self.sid = sid
        self._save()
        return sid

    async def login(self, otp_code: str | None = None) -> str:
        """Выполняет явный вход с OTP и возвращает SID. При отказе вызывает DsmAuthError."""
        async with self._lock:
            await self._ensure_map()
            return await self._login(otp_code)

    async def logout(self) -> None:
        """Очищает сессию даже при отказе DSM (DsmApiError) или ошибке HTTP (HTTPError)."""
        async with self._lock:
            if not self.sid:
                self._generation += 1
                return
            try:
                await auth.logout(self.client, self._auth_endpoint(), self.sid)
            finally:
                self.clear()

    async def _ensure_locked(self) -> str:
        await self._ensure_map()
        return self.sid or await self._login(None)

    async def ensure(self) -> str:
        """Возвращает актуальный SID или вызывает DsmAuthError при отказе DSM."""
        async with self._lock:
            return await self._ensure_locked()

    async def _recover(self, expired: str, generation: int, can_retry: bool) -> str | None:
        async with self._lock:
            # После явного выхода старый запрос не должен использовать даже новый SID.
            if generation != self._generation:
                return None
            if expired == self.sid:
                self._forget_session()
            if not can_retry:
                return None
            return await self._ensure_locked()

    async def execute(
        self, operation: Callable[[str], Awaitable[_Result]], can_retry: bool
    ) -> _Result:
        """Возвращает результат операции и при необходимости один раз обновляет SID.

        Args:
            operation: Вызов с текущим SID без удержания блокировки.
            can_retry: Можно ли повторить вызов после отказа DSM.

        Raises:
            DsmApiError: Невосстановимая ошибка DSM или повторный отказ.
        """
        async with self._lock:
            sid = await self._ensure_locked()
            generation = self._generation
        while True:
            try:
                return await operation(sid)
            except DsmApiError as exc:
                if exc.code not in SESSION_EXPIRED_CODES:
                    raise
                refreshed = await self._recover(sid, generation, can_retry)
                if refreshed is None:
                    raise
                sid = refreshed
                can_retry = False
