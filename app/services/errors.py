import uuid


class DomainError(Exception):
    """Base for business-rule failures. The API layer maps these to HTTP responses."""

    code = "domain_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class InvalidInputError(DomainError):
    code = "invalid_input"


class JobNotFoundError(DomainError):
    code = "job_not_found"

    def __init__(self, job_id: uuid.UUID) -> None:
        super().__init__(f"Job {job_id} was not found")
        self.job_id = job_id


class JobStateConflictError(DomainError):
    code = "job_state_conflict"

    def __init__(self, job_id: uuid.UUID, current_status: str, attempted_status: str) -> None:
        super().__init__(f"Job {job_id} is {current_status} and cannot become {attempted_status}")
        self.job_id = job_id
        self.current_status = current_status
        self.attempted_status = attempted_status


class IdempotencyConflictError(DomainError):
    code = "idempotency_key_conflict"

    def __init__(self) -> None:
        super().__init__("This idempotency key was already used with a different request")

class AuthenticationError(DomainError):
    code = "authentication_required"