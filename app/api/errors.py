import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.logging_config import request_id_var
from app.services.errors import (
    AuthenticationError,
    DomainError,
    IdempotencyConflictError,
    InvalidInputError,
    JobNotFoundError,
    JobStateConflictError,
)

logger = logging.getLogger("taskforge.api")

STATUS_BY_ERROR: dict[type[DomainError], int] = {
    AuthenticationError: 401,
    InvalidInputError: 422,
    JobNotFoundError: 404,
    JobStateConflictError: 409,
    IdempotencyConflictError: 409,
}


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def error_response(
    request: Request,
    status_code: int,
    code: str,
    message: str,
    details: list[dict[str, Any]] | None = None,
) -> JSONResponse:
    error: dict[str, Any] = {"code": code, "message": message}
    if details:
        error["details"] = details
    headers: dict[str, str] = {}
    request_id = _request_id(request)
    if request_id:
        error["request_id"] = request_id
        headers["X-Request-ID"] = request_id
    return JSONResponse(status_code=status_code, content={"error": error}, headers=headers)


def _log_error(request: Request, event: str, exc: Exception) -> None:
    # The generic-500 handler runs outside the request middleware, where the
    # context variable is already reset, so set it again for this log line.
    token = request_id_var.set(_request_id(request))
    try:
        logger.error(event, exc_info=exc)
    finally:
        request_id_var.reset(token)


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def handle_domain_error(request: Request, exc: DomainError) -> JSONResponse:
        status_code = STATUS_BY_ERROR.get(type(exc), 400)
        return error_response(request, status_code, exc.code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # Deliberately drop `input`/`ctx`: never echo submitted values back.
        details = [
            {
                "field": ".".join(str(part) for part in err["loc"]),
                "message": err["msg"],
                "type": err["type"],
            }
            for err in exc.errors()
        ]
        return error_response(
            request, 422, "validation_error", "Request validation failed", details
        )

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        return error_response(request, exc.status_code, "http_error", str(exc.detail))

    @app.exception_handler(OperationalError)
    async def handle_database_unavailable(request: Request, exc: OperationalError) -> JSONResponse:
        _log_error(request, "database_unavailable", exc)
        return error_response(request, 503, "database_unavailable", "The database is unavailable")

    @app.exception_handler(SQLAlchemyError)
    async def handle_database_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
        _log_error(request, "database_error", exc)
        return error_response(request, 500, "database_error", "A database error occurred")

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        _log_error(request, "unhandled_error", exc)
        return error_response(request, 500, "internal_error", "An unexpected error occurred")