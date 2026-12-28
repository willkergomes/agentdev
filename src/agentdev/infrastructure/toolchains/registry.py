"""Pluggable `ToolchainRegistry` decoupling orchestration from language-specific adapters."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from agentdev.domain.ports import ToolchainPort

from .python_toolchain import PythonToolchainAdapter

ToolchainFactory = Callable[..., ToolchainPort]


class UnsupportedToolchainError(ValueError):
    """Raised when a project requests an unregistered toolchain adapter."""


class ToolchainRegistry:
    """Registry mapping toolchain names (e.g., `'python'`) to `ToolchainPort` factories."""

    def __init__(self) -> None:
        self._factories: dict[str, ToolchainFactory] = {}

    def register(self, name: str, factory: ToolchainFactory) -> None:
        """Register or replace a factory for `name`."""
        key = name.strip().lower()
        if not key:
            raise ValueError("Toolchain name must be non-empty.")
        self._factories[key] = factory

    def list_supported(self) -> tuple[str, ...]:
        """Return registered toolchain names in deterministic sorted order."""
        return tuple(sorted(self._factories.keys()))

    def create(self, name: str, **kwargs: Any) -> ToolchainPort:
        """Instantiate the registered `ToolchainPort` for `name`."""
        key = (name or "python").strip().lower()
        factory = self._factories.get(key)
        if factory is None:
            supported = ", ".join(self.list_supported()) or "(none)"
            raise UnsupportedToolchainError(
                f"Unsupported toolchain '{name}'. Supported: {supported}."
            )
        return factory(**kwargs)

    @classmethod
    def default(cls) -> ToolchainRegistry:
        """Build a registry pre-populated with built-in toolchains (`python`)."""
        registry = cls()
        registry.register("python", PythonToolchainAdapter)
        return registry
