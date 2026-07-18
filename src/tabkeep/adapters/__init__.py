"""Terminal adapters (generic + per-terminal)."""

from .base import TerminalAdapter, SpawnFn
from .generic import GenericAdapter

__all__ = ["TerminalAdapter", "SpawnFn", "GenericAdapter"]
