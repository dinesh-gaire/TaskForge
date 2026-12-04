import uuid
from datetime import UTC, datetime, timedelta

from app.repositories.job_repository import JobRepository
from tests.helpers import TENANT_A, TENANT_B, add_job

URL = "/api/v1/jobs"
HEADERS_A = {"X-Tenant-Id": str(TENANT_A)}
HEADERS_B = {"X-Tenant-Id": str(TENANT_B)}
BASE = datetime(2026, 1, 1, tzinfo=UTC)


def create_payload(**overrides):
    data = {"task_name": "send_email", "payload": {"to": "a@example.com"}}
    data.update(overrides)
    return data


# ---------- auth stand-in ----------


def test_missing_tenant_header_is_401(client):
    response = client.get(URL)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "authentication_required"


def test_invalid_tenant_header_is_401(client):
    response = client.get(URL, headers={"X-Tenant-Id": "not-a-uuid"})
    assert response.status_code == 401


# ---------- create ----------


def test_create_job_returns_201_with_location(client):
    response = client.post(URL, json=create_payload(priority=3), headers=HEADERS_A)
    body = response.json()
    assert response.status_code == 201
    assert response.headers["location"] == f"{URL}/{body['id']}"
    assert body["status"] == "QUEUED"
    assert body["priority"] == 3
    assert body["attempts"] == 0
    for internal in ("tenant_id", "request_hash", "locked_by", "heartbeat_at"):
        assert internal not in body


def test_replaying_an_idempotent_request_returns_200_and_the_same_job(client):
    payload = create_payload(idempotency_key="order-1")
    first = client.post(URL, json=payload, headers=HEADERS_A)
    second = client.post(URL, json=payload, headers=HEADERS_A)
    assert (first.status_code, second.status_code) == (201, 200)
    assert first.json()["id"] == second.json()["id"]


def test_idempotency_key_reused_with_different_request_is_409(client):
    client.post(URL, json=create_payload(idempotency_key="order-1"), headers=HEADERS_A)
    response = client.post(
        URL,
        json=create_payload(idempotency_key="order-1", payload={"to": "other@example.com"}),
        headers=HEADERS_A,
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "idempotency_key_conflict"


def test_validation_errors_use_the_standard_shape_and_never_echo_input(client):
    response = client.post(
        URL,
        json=create_payload(priority=99, payload={"secret": "hunter2"}),
        headers=HEADERS_A,
    )
    error = response.json()["error"]
    assert response.status_code == 422
    assert error["code"] == "validation_error"
    assert any(detail["field"] == "body.priority" for detail in error["details"])
    assert "hunter2" not in response.text


def test_client_cannot_set_status(client):
    response = client.post(URL, json=create_payload(status="SUCCEEDED"), headers=HEADERS_A)
    assert response.status_code == 422


# ---------- get ----------


def test_get_job(client, db_session):
    job = add_job(db_session)
    response = client.get(f"{URL}/{job.id}", headers=HEADERS_A)
    assert response.status_code == 200
    assert response.json()["id"] == str(job.id)


def test_get_hides_other_tenants_jobs(client, db_session):
    job = add_job(db_session, TENANT_A)
    response = client.get(f"{URL}/{job.id}", headers=HEADERS_B)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "job_not_found"


def test_get_with_malformed_id_is_422(client):
    assert client.get(f"{URL}/not-a-uuid", headers=HEADERS_A).status_code == 422


def test_unknown_route_uses_the_standard_error_shape(client):
    response = client.get("/api/v1/nope", headers=HEADERS_A)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "http_error"


# ---------- list ----------


def test_list_paginates_with_cursors(client, db_session):
    expected = [add_job(db_session, created_at=BASE + timedelta(minutes=i)).id for i in range(5)]

    seen, cursor = [], None
    while True:
        params = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        response = client.get(URL, params=params, headers=HEADERS_A)
        assert response.status_code == 200
        data = response.json()
        seen.extend(uuid.UUID(item["id"]) for item in data["items"])
        cursor = data["next_cursor"]
        if cursor is None:
            break

    assert seen == list(reversed(expected))


def test_list_only_shows_the_callers_jobs(client, db_session):
    add_job(db_session, TENANT_A)
    assert client.get(URL, headers=HEADERS_B).json() == {"items": [], "next_cursor": None}


def test_list_filters(client, db_session):
    add_job(db_session, status="QUEUED", task_name="send_email", created_at=BASE)
    done = add_job(
        db_session,
        status="SUCCEEDED",
        task_name="generate_pdf",
        created_at=BASE + timedelta(hours=1),
    )

    by_status = client.get(URL, params={"status": "SUCCEEDED"}, headers=HEADERS_A).json()
    assert [item["id"] for item in by_status["items"]] == [str(done.id)]

    by_task = client.get(URL, params={"task_name": "generate_pdf"}, headers=HEADERS_A).json()
    assert [item["id"] for item in by_task["items"]] == [str(done.id)]

    by_date = client.get(
        URL, params={"created_from": "2026-01-01T00:30:00Z"}, headers=HEADERS_A
    ).json()
    assert [item["id"] for item in by_date["items"]] == [str(done.id)]


def test_list_rejects_bad_query_parameters(client):
    assert client.get(URL, params={"status": "BOGUS"}, headers=HEADERS_A).status_code == 422
    assert client.get(URL, params={"limit": 0}, headers=HEADERS_A).status_code == 422
    assert client.get(URL, params={"limit": 201}, headers=HEADERS_A).status_code == 422

    naive = client.get(URL, params={"created_from": "2026-01-01T00:00:00"}, headers=HEADERS_A)
    assert naive.status_code == 422
    assert naive.json()["error"]["code"] == "invalid_input"

    reversed_range = client.get(
        URL,
        params={"created_from": "2026-02-01T00:00:00Z", "created_to": "2026-01-01T00:00:00Z"},
        headers=HEADERS_A,
    )
    assert reversed_range.status_code == 422

    bad_cursor = client.get(URL, params={"cursor": "garbage"}, headers=HEADERS_A)
    assert bad_cursor.status_code == 422
    assert bad_cursor.json()["error"]["code"] == "invalid_input"


# ---------- cancel ----------


def test_cancel_queued_job(client, db_session):
    job = add_job(db_session)
    response = client.post(f"{URL}/{job.id}/cancel", headers=HEADERS_A)
    assert response.status_code == 200
    assert response.json()["status"] == "CANCELLED"
    assert response.json()["completed_at"] is not None


def test_cancelling_twice_is_ok(client, db_session):
    job = add_job(db_session)
    assert client.post(f"{URL}/{job.id}/cancel", headers=HEADERS_A).status_code == 200
    assert client.post(f"{URL}/{job.id}/cancel", headers=HEADERS_A).status_code == 200


def test_cancelling_a_running_job_returns_202_and_sets_the_flag(client, db_session):
    job = add_job(db_session, status="RUNNING", attempts=1, locked_by="w/0")
    response = client.post(f"{URL}/{job.id}/cancel", headers=HEADERS_A)
    assert response.status_code == 202
    assert response.json()["status"] == "RUNNING"
    assert response.json()["cancel_requested"] is True


def test_cannot_cancel_a_dead_lettered_job(client, db_session):
    job = add_job(db_session, status="DEAD_LETTER", attempts=3)
    response = client.post(f"{URL}/{job.id}/cancel", headers=HEADERS_A)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "job_state_conflict"


def test_reprocess_endpoint(client, db_session):
    job = add_job(db_session, status="DEAD_LETTER", attempts=3)
    first = client.post(f"{URL}/{job.id}/reprocess", headers=HEADERS_A)
    assert first.status_code == 200
    assert first.json()["status"] == "QUEUED"
    assert first.json()["attempts"] == 0
    second = client.post(f"{URL}/{job.id}/reprocess", headers=HEADERS_A)
    assert second.status_code == 409


def test_attempts_endpoint(client, db_session):
    job = add_job(db_session)
    JobRepository(db_session).claim_next("w1/0")
    response = client.get(f"{URL}/{job.id}/attempts", headers=HEADERS_A)
    assert response.status_code == 200
    [item] = response.json()["items"]
    assert item["attempt_number"] == 1
    assert item["worker_id"] == "w1/0"
    assert item["outcome"] is None  # still in flight

    assert client.get(f"{URL}/{job.id}/attempts", headers=HEADERS_B).status_code == 404


def test_cancel_unknown_or_foreign_job_is_404(client, db_session):
    job = add_job(db_session, TENANT_A)
    assert client.post(f"{URL}/{uuid.uuid4()}/cancel", headers=HEADERS_A).status_code == 404
    assert client.post(f"{URL}/{job.id}/cancel", headers=HEADERS_B).status_code == 404


# ---------- docs ----------


def test_openapi_documents_the_job_endpoints(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert "/api/v1/jobs" in paths
    assert "/api/v1/jobs/{job_id}/cancel" in paths