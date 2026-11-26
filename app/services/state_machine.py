from app.models.enums import JobStatus

S = JobStatus

ALLOWED_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    S.QUEUED: frozenset({S.RUNNING, S.CANCELLED}),
    S.RETRY_SCHEDULED: frozenset({S.RUNNING, S.CANCELLED}),
    S.RUNNING: frozenset(
        {S.SUCCEEDED, S.FAILED, S.RETRY_SCHEDULED, S.DEAD_LETTER, S.CANCELLED}
    ),
    S.SUCCEEDED: frozenset(),
    S.FAILED: frozenset(),
    S.CANCELLED: frozenset(),
    S.DEAD_LETTER: frozenset({S.QUEUED}),  # manual reprocessing
}


class InvalidTransitionError(Exception):
    def __init__(self, from_status: JobStatus, to_status: JobStatus) -> None:
        self.from_status = from_status
        self.to_status = to_status
        super().__init__(f"Invalid job status transition: {from_status} -> {to_status}")


def can_transition(from_status: JobStatus, to_status: JobStatus) -> bool:
    return to_status in ALLOWED_TRANSITIONS[from_status]


def assert_transition(from_status: JobStatus, to_status: JobStatus) -> None:
    if not can_transition(from_status, to_status):
        raise InvalidTransitionError(from_status, to_status)


def is_terminal(status: JobStatus) -> bool:
    return not ALLOWED_TRANSITIONS[status]


def sources_for(target: JobStatus) -> frozenset[JobStatus]:
    """Every status from which `target` can be reached."""
    return frozenset(src for src, dsts in ALLOWED_TRANSITIONS.items() if target in dsts)


def immediately_cancellable() -> frozenset[JobStatus]:
    """Jobs that can be cancelled right now. RUNNING is excluded on purpose: a running
    job is cancelled cooperatively by its worker, never by a bare status change."""
    return sources_for(S.CANCELLED) - {S.RUNNING}