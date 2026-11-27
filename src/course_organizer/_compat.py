"""Standard-library compatibility for Python 3.10."""

from enum import Enum


class StrEnum(str, Enum):
    """String enum for members with explicit string values."""

    __str__ = str.__str__

    def __format__(self, format_spec: str) -> str:
        return str.__format__(self, format_spec)
