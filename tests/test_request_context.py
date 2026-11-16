import logging
import re

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.errors import register_exception_handlers
from app.middleware import RequestContextMiddleware


def test_a_request_id_is_generated_and_returned(client):
    response = client.get("/health")
    assert re.fullmatch(r"[0-9a-f]{32}", response.headers["x-request-id"])


def test_a_valid_incoming_request_id_is_honored(client):
    response = client.get("/health", headers={"X-Request-ID": "trace-abc-12345"})
    assert response.headers["x-request-id"] == "trace-abc-12345"


def test_an_unsafe_incoming_request_id_is_replaced(client):
    response = client.get("/health", headers={"X-Request-ID": "has spaces, so not valid"})
    assert re.fullmatch(r"[0-9a-f]{32}", response.headers["x-request-id"])


def test_error_bodies_carry_the_same_request_id_as_the_header(client):
    response = client.get("/api/v1/jobs")  # 401: no tenant header
    assert response.status_code == 401
    assert response.json()["error"]["request_id"] == response.headers["x-request-id"]


def test_each_request_is_logged_once_without_the_query_string(client, caplog):
    caplog.set_level(logging.INFO)
    response = client.get("/api/v1/jobs", params={"cursor": "supersecret"})

    records = [r for r in caplog.records if r.getMessage() == "request_completed"]
    assert len(records) == 1
    record = records[0]
    assert record.status_code == 401
    assert record.method == "GET"
    assert record.path == "/api/v1/jobs"
    assert record.request_id == response.headers["x-request-id"]
    assert record.duration_ms >= 0
    assert "supersecret" not in str(record.__dict__)


def test_unexpected_errors_still_carry_a_request_id():
    app = FastAPI()
    register_exception_handlers(app)
    app.add_middleware(RequestContextMiddleware)

    @app.get("/boom")
    def boom():
        raise RuntimeError("secret internal detail")

    response = TestClient(app, raise_server_exceptions=False).get("/boom")
    assert response.status_code == 500
    assert response.json()["error"]["request_id"] == response.headers["x-request-id"]
    assert "secret" not in response.text