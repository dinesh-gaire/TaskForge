from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError, SQLAlchemyError

from app.api.errors import register_exception_handlers


def build_client(exc: Exception) -> TestClient:
    app = FastAPI()
    register_exception_handlers(app)

    @app.get("/boom")
    def boom():
        raise exc

    return TestClient(app, raise_server_exceptions=False)


def test_unexpected_errors_return_a_generic_500():
    response = build_client(RuntimeError("secret internal detail")).get("/boom")
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert "secret" not in response.text


def test_database_down_returns_503_without_leaking_details():
    exc = OperationalError("SELECT 1", {}, Exception("connection refused at 10.0.0.5"))
    response = build_client(exc).get("/boom")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "database_unavailable"
    assert "10.0.0.5" not in response.text


def test_other_database_errors_return_500():
    response = build_client(SQLAlchemyError("boom: password=abc")).get("/boom")
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "database_error"
    assert "password" not in response.text