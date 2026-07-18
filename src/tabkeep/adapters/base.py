"""Terminal adapter base class.

Each adapter knows how to recreate *its* terminal's tabs. The dispatch
happens in restore.py based on `window.terminal`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Callable, TYPE_CHECKING

if TYPE_CHECKING:
    from ..schema import Window


SpawnFn = Callable[..., None]


class TerminalAdapter(ABC):
    """Abstract base. `restore_window(window)` is called once per window
    of this terminal type. The adapter is responsible for spawning the
    right process(es) to recreate the tabs."""

    @abstractmethod
    def restore_window(self, window: "Window") -> None: ...
