import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TaskContext:
    """What a task function can know about the job it is running."""

    job_id: uuid.UUID
    tenant_id: uuid.UUID
    attempt: int
    max_attempts: int
    timeout_seconds: int  # not enforced until Milestone 3; tasks may cooperate
    worker_id: str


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