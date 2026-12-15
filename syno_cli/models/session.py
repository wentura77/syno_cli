"""Общий контракт идентификатора DSM и сохранённой сессии."""

from typing import TypeAlias

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from syno_cli.models.base import ApiData

SessionScope: TypeAlias = tuple[str, str, bool, str] | tuple[str, str, bool, str, str]


class SessionId(BaseModel):
    """Идентификатор DSM, пригодный для передачи в cookie."""

    model_config = ConfigDict(strict=True, hide_input_in_errors=True)
    # Допустимые байты cookie-octet по RFC 6265, разделители cookie исключены.
    sid: str = Field(pattern=r"^[\x21\x23-\x2B\x2D-\x3A\x3C-\x5B\x5D-\x7E]+$", repr=False)


class CachedSession(SessionId):
    """Проверенный кэш DSM. У старых записей может отсутствовать область действия."""

    model_config = ConfigDict(extra="allow", allow_inf_nan=False)
    __pydantic_extra__: dict[str, JsonValue] = Field(init=False)
    api_map: dict[str, ApiData] = Field(default_factory=dict, repr=False)
    scope: SessionScope | None = Field(default=None, repr=False)

    @field_validator("scope", mode="before")
    @classmethod
    def _scope(cls, value: object) -> tuple[object, ...]:
        # JSON содержит массив, а строгий кортеж различает false и числовой ноль.
        if not isinstance(value, (list, tuple)):
            raise ValueError("Некорректная область действия сессии.")
        return tuple(value)

    @property
    def profile_key(self) -> str | None:
        """Возвращает ключ именованного профиля или None для общего кэша."""
        match self.scope:
            case (_, _, _, _, key):
                return key
            case _:
                return None

    def as_data(self) -> ApiData:
        """Возвращает копию записи с исходным набором полей и массивом scope."""
        return self.model_dump(mode="json", exclude_unset=True)
