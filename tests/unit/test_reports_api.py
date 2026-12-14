"""Tests for the worklist endpoints.

These cover the route layer specifically: that the router is actually
registered, that it is behind the same auth as everything else, and that the
repository's rules surface as the right HTTP status codes.
"""
import pytest
from fastapi.testclient import TestClient

from apps.api.app import main
from apps.api.app.main import app, settings
from services.storage import create_report, session_scope

HEADERS = {"X-API-Key": "test-key-1"}


@pytest.fixture(autouse=True)
def reset_rate_limiter():
    main._rate_buckets.clear()
    yield
    main._rate_buckets.clear()


@pytest.fixture(autouse=True)
def auth_enabled(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", True)
    monkeypatch.setattr(settings, "api_keys", "test-key-1")
    monkeypatch.setattr(settings, "rate_limit_requests", 100)
    monkeypatch.setattr(settings, "rate_limit_window_seconds", 60)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(main, "get_report_graph", lambda: None)
    with TestClient(app) as c:
        yield c


def seed(study_id="study_1", impression="No acute abnormality."):
    with session_scope() as session:
        create_report(session, {
            "clinical_indication": "Cough, three weeks",
            "technique": "XRAY examination performed",
            "findings": [{
                "text": "Right lower lobe opacity.",
                "location": "right lower lobe",
                "severity": "moderate",
                "confidence": 0.71,
                "supported_by_image": True,
            }],
            "impression": impression,
            "icd_codes": ["J18.9"],
            "cpt_codes": ["71046"],
            "metadata": {
                "study_id": study_id,
                "modality": "xray",
                "anatomical_region": "chest",
                "model_version": "gemini-test",
                "processing_time_ms": 1234,
                "verification_status": {
                    "is_verified": True,
                    "confidence": 0.8,
                    "hallucination_score": 0.1,
                },
            },
        })


# --- Registration and auth ------------------------------------------------

def test_the_router_is_actually_registered(client):
    """An unregistered router serves 404s and no client ever finds out why."""
    assert {r.path for r in app.routes} >= {
        "/v1/reports", "/v1/reports/{study_id}", "/v1/reports/{study_id}/audit",
        "/v1/reports/{study_id}/finalise",
    }


@pytest.mark.parametrize("method,path", [
    ("get", "/v1/reports"),
    ("get", "/v1/reports/study_1"),
    ("patch", "/v1/reports/study_1"),
    ("post", "/v1/reports/study_1/finalise"),
    ("get", "/v1/reports/study_1/audit"),
])
def test_worklist_endpoints_require_a_key(client, method, path):
    assert getattr(client, method)(path).status_code == 401


# --- Reading --------------------------------------------------------------

def test_empty_worklist(client):
    response = client.get("/v1/reports", headers=HEADERS)
    assert response.status_code == 200
    assert response.json() == []


def test_worklist_lists_a_stored_report(client):
    seed()
    response = client.get("/v1/reports", headers=HEADERS)
    assert response.status_code == 200
    [item] = response.json()
    assert item["study_id"] == "study_1"
    assert item["status"] == "preliminary"
    assert item["finding_count"] == 1
    assert item["is_verified"] is True
    assert item["edited_from_ai_draft"] is False


def test_worklist_filters_by_status(client):
    seed("a")
    seed("b")
    client.post("/v1/reports/b/finalise", headers=HEADERS,
                json={"actor": "Dr. Mensah"})

    preliminary = client.get("/v1/reports?status=preliminary", headers=HEADERS)
    assert [r["study_id"] for r in preliminary.json()] == ["a"]


def test_worklist_summary_carries_the_quality_fields(client):
    """The quality view reads these off the list rather than fetching each
    report, so a summary that omits them silently empties that tab."""
    seed()
    [item] = client.get("/v1/reports", headers=HEADERS).json()
    assert item["severity_counts"] == {"moderate": 1}
    assert item["verification_confidence"] == 0.8
    assert item["processing_time_ms"] == 1234


def test_read_report_includes_the_ai_draft(client):
    seed()
    response = client.get("/v1/reports/study_1", headers=HEADERS)
    assert response.status_code == 200
    body = response.json()
    assert body["impression"] == "No acute abnormality."
    assert body["ai_draft"]["impression"] == "No acute abnormality."
    assert body["icd_codes"] == ["J18.9"]
    assert body["model_version"] == "gemini-test"
    # Detail inherits the summary fields; it must not redeclare them.
    assert body["processing_time_ms"] == 1234
    assert body["severity_counts"] == {"moderate": 1}


def test_unknown_report_is_404(client):
    assert client.get("/v1/reports/nope", headers=HEADERS).status_code == 404
    assert client.get("/v1/reports/nope/audit", headers=HEADERS).status_code == 404


# --- Editing --------------------------------------------------------------

def test_edit_updates_the_report(client):
    seed()
    response = client.patch("/v1/reports/study_1", headers=HEADERS, json={
        "actor": "Dr. Mensah",
        "impression": "Findings consistent with pneumonia.",
    })
    assert response.status_code == 200
    body = response.json()
    assert body["impression"] == "Findings consistent with pneumonia."
    assert body["edited_from_ai_draft"] is True
    # The draft is untouched.
    assert body["ai_draft"]["impression"] == "No acute abnormality."


def test_edit_without_an_actor_is_rejected(client):
    seed()
    response = client.patch("/v1/reports/study_1", headers=HEADERS,
                            json={"impression": "changed"})
    assert response.status_code == 422


def test_edit_of_an_unknown_report_is_404(client):
    response = client.patch("/v1/reports/nope", headers=HEADERS,
                            json={"actor": "Dr. Mensah", "impression": "x"})
    assert response.status_code == 404


def test_editing_a_finalised_report_is_409(client):
    seed()
    client.post("/v1/reports/study_1/finalise", headers=HEADERS,
                json={"actor": "Dr. Mensah"})

    response = client.patch("/v1/reports/study_1", headers=HEADERS,
                            json={"actor": "Dr. Mensah", "impression": "changed"})
    assert response.status_code == 409

    # And nothing was written.
    body = client.get("/v1/reports/study_1", headers=HEADERS).json()
    assert body["impression"] == "No acute abnormality."


# --- Finalising -----------------------------------------------------------

def test_finalise_records_the_radiologist(client):
    seed()
    response = client.post("/v1/reports/study_1/finalise", headers=HEADERS,
                           json={"actor": "Dr. A. Mensah, FRCR"})
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "finalised"
    assert body["approved_by"] == "Dr. A. Mensah, FRCR"
    assert body["approved_at"] is not None


def test_finalise_without_a_name_is_rejected(client):
    seed()
    assert client.post("/v1/reports/study_1/finalise", headers=HEADERS,
                       json={"actor": ""}).status_code == 422
    assert client.post("/v1/reports/study_1/finalise", headers=HEADERS,
                       json={}).status_code == 422
    # A whitespace-only name passes the schema's length check and is caught by
    # the repository instead.
    assert client.post("/v1/reports/study_1/finalise", headers=HEADERS,
                       json={"actor": "   "}).status_code == 422

    body = client.get("/v1/reports/study_1", headers=HEADERS).json()
    assert body["status"] == "preliminary"


def test_finalising_twice_is_409(client):
    seed()
    client.post("/v1/reports/study_1/finalise", headers=HEADERS,
                json={"actor": "Dr. Mensah"})
    response = client.post("/v1/reports/study_1/finalise", headers=HEADERS,
                           json={"actor": "Dr. Someone Else"})
    assert response.status_code == 409


# --- Audit ----------------------------------------------------------------

def test_audit_trail_records_the_whole_lifecycle(client):
    seed()
    client.patch("/v1/reports/study_1", headers=HEADERS,
                 json={"actor": "Dr. Mensah", "impression": "Pneumonia."})
    client.post("/v1/reports/study_1/finalise", headers=HEADERS,
                json={"actor": "Dr. Mensah"})

    events = client.get("/v1/reports/study_1/audit", headers=HEADERS).json()
    assert [e["event_type"] for e in events] == ["generated", "edited", "finalised"]
    assert events[0]["actor"] is None
    assert events[1]["actor"] == "Dr. Mensah"
    assert events[2]["detail"]["edited_from_ai_draft"] is True
