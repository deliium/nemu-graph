"""IO-free execution limits shared by services and workflow nodes."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field


class CancellationToken:
    """A thread-safe cancellation flag shared with the invocation owner."""

    __slots__ = ("_event",)

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    def is_cancelled(self) -> bool:
        return self._event.is_set()

    def wait(self, seconds: float) -> bool:
        """Wait for cancellation or until the supplied interval elapses."""
        return self._event.wait(seconds)


@dataclass(frozen=True, slots=True)
class ExecutionControl:
    """Execution limits independent of prompt data."""

    deadline: float | None = None
    cancellation: CancellationToken = field(default_factory=CancellationToken)

    def remaining(self, now: float) -> float | None:
        if self.deadline is None:
            return None
        return self.deadline - now

    def expired(self, now: float) -> bool:
        return self.deadline is not None and now >= self.deadline

    def cancelled(self) -> bool:
        return self.cancellation.is_cancelled()


__all__ = ["CancellationToken", "ExecutionControl"]
