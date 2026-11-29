import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


class PermanentFailure(Exception):
    """Raise from a task to fail the job WITHOUT retrying (the input will never work)."""


class InvalidPayloadError(PermanentFailure, ValueError):
    """The payload is invalid. Retrying cannot help."""


class TaskCancelled(Exception):
    """Raise from a task that noticed a cancellation request and stopped."""


@dataclass(frozen=True)
class TaskContext:
    """What a task function can know about the job it is running."""

    job_id: uuid.UUID
    tenant_id: uuid.UUID
    attempt: int
    max_attempts: int
    timeout_seconds: int  # enforced in Milestone 3B; tasks may already cooperate with it
    worker_id: str
    cancel_event: threading.Event = field(default_factory=threading.Event)

    def is_cancelled(self) -> bool:
        return self.cancel_event.is_set()

    def raise_if_cancelled(self) -> None:
        """Call this periodically in long tasks so cancellation can take effect."""
        if self.cancel_event.is_set():
            raise TaskCancelled("cancelled")


TaskFunc = Callable[[TaskContext, dict[str, Any]], dict[str, Any] | None]


class TaskRegistry:
    def __init__(self) -> None:
        self._tasks: dict[str, TaskFunc] = {}

    def register(self, name: str) -> Callable[[TaskFunc], TaskFunc]:
        def decorator(func: TaskFunc) -> TaskFunc:
            if name in self._tasks:
                raise ValueError(f"task '{name}' is already registered")
            self._tasks[name] = func
            return func

        return decorator

    def get(self, name: str) -> TaskFunc | None:
        return self._tasks.get(name)

    def names(self) -> list[str]:
        return sorted(self._tasks)


registry = TaskRegistry()