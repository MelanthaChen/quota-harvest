"""Provider adapter interface (design section 6.1).

Core code depends only on this interface -- never on a concrete provider.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime

from ..models import Window


class ProviderAdapter(ABC):
    id: str = "base"

    @abstractmethod
    def detect(self) -> bool:
        """True if this provider appears installed/configured on this machine."""

    @abstractmethod
    def snapshot(self, now: datetime | None = None) -> list[Window]:
        """Current quota windows for this provider."""
