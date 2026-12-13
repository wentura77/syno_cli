"""Общие типы данных DSM и безопасное преобразование ответов в модели."""

from typing import Annotated, Self, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from syno_cli.constants import DSM_ERR_UNKNOWN
from syno_cli.exceptions import DsmApiError

ApiData: TypeAlias = dict[str, JsonValue]
ApiResult: TypeAlias = ApiData | list[ApiData]
# DSM передаёт ёмкости и счётчики как числа или десятичные строки.
Count: TypeAlias = Annotated[int, Field(ge=0)] | Annotated[str, Field(pattern=r"^[0-9]{1,20}$")]


class DsmModel(BaseModel):
    """Проверяет известные поля и сохраняет расширения разных версий DSM."""

    model_config = ConfigDict(
        strict=True, extra="allow", hide_input_in_errors=True, allow_inf_nan=False
    )
    __pydantic_extra__: dict[str, JsonValue] = Field(init=False)

    @classmethod
    def read(cls, value: JsonValue) -> Self:
        """Разбирает одну запись или вызывает DsmApiError без содержимого ответа."""
        try:
            return cls.model_validate(value)
        except ValidationError:
            raise DsmApiError(
                DSM_ERR_UNKNOWN, details=f"Некорректная запись {cls.__name__}"
            ) from None

    @classmethod
    def read_many(cls, value: JsonValue) -> list[Self]:
        """Проверяет весь список, отклоняя некорректный ответ с DsmApiError."""
        if not isinstance(value, list):
            raise DsmApiError(DSM_ERR_UNKNOWN, details=f"Ожидался список {cls.__name__}")
        return [cls.read(item) for item in value]

    def as_data(self) -> ApiData:
        """Возвращает словарь SDK с исходными именами полей без добавления умолчаний."""
        return self.model_dump(by_alias=True, exclude_unset=True)
