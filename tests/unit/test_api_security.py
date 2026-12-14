"""Tests for API authentication, rate limiting and upload validation.

The API previously had no auth and no rate limiting while proxying a metered
model provider, and its catch-all handler converted client errors into 500s.
"""
import base64
import io

import pytest
from fastapi.testclient import TestClient

from apps.api.app import main
from apps.api.app.main import app, settings


@pytest.fixture(autouse=True)
def reset_rate_limiter():
    """The rate limiter is process-global; clear it between tests."""
    main._rate_buckets.clear()
    yield
    main._rate_buckets.clear()


@pytest.fixture(autouse=True)
def auth_enabled(monkeypatch):
    monkeypatch.setattr(settings, "require_auth", True)
    monkeypatch.setattr(settings, "api_keys", "test-key-1,test-key-2")
    monkeypatch.setattr(settings, "rate_limit_requests", 20)
    monkeypatch.setattr(settings, "rate_limit_window_seconds", 60)


@pytest.fixture
def client(monkeypatch):
    """A client whose lifespan does not compile a real model-backed graph."""
    monkeypatch.setattr(main, "get_report_graph", lambda: None)
    with TestClient(app) as c:
        yield c


def _png():
    return ("scan.png", io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64), "image/png")


# --- Public endpoints -----------------------------------------------------

def test_health_needs_no_key(client):
    assert client.get("/health").status_code == 200


# --- Authentication -------------------------------------------------------

@pytest.mark.parametrize("path", ["/v1/report", "/v1/explain", "/v1/analyze-dicom"])
def test_protected_endpoints_reject_missing_key(client, path):
    assert client.post(path).status_code == 401


def test_wrong_key_is_rejected(client):
    response = client.post(
        "/v1/explain",
        headers={"X-API-Key": "not-a-real-key"},
        json={"report_text": "Lungs are clear."},
    )
    assert response.status_code == 401


def test_auth_fails_closed_when_no_keys_configured(client, monkeypatch):
    """Auth on with no keys must refuse, not silently allow."""
    monkeypatch.setattr(settings, "api_keys", "")
    response = client.post(
        "/v1/explain",
        headers={"X-API-Key": "anything"},
        json={"report_text": "Lungs are clear."},
    )
    assert response.status_code == 503


# --- Rate limiting --------------------------------------------------------

def test_rate_limit_returns_429_with_retry_after(client, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_requests", 3)

    headers = {"X-API-Key": "test-key-1"}
    codes = [
        client.post("/v1/report", headers=headers, files={"image": _png()}).status_code
        for _ in range(5)
    ]

    assert codes.count(429) == 2, codes
    limited = client.post("/v1/report", headers=headers, files={"image": _png()})
    assert limited.status_code == 429
    assert "Retry-After" in limited.headers


def test_rate_limit_is_per_client_ip(client, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_requests", 2)
    headers = {"X-API-Key": "test-key-1", "X-Forwarded-For": "10.0.0.1"}

    for _ in range(3):
        client.post("/v1/report", headers=headers, files={"image": _png()})

    other = client.post(
        "/v1/report",
        headers={"X-API-Key": "test-key-1", "X-Forwarded-For": "10.0.0.2"},
        files={"image": _png()},
    )
    assert other.status_code != 429


# --- Upload and input validation -----------------------------------------

def test_bad_content_type_is_415_not_500(client):
    response = client.post(
        "/v1/report",
        headers={"X-API-Key": "test-key-1"},
        files={"image": ("notes.txt", io.BytesIO(b"hello"), "text/plain")},
    )
    assert response.status_code == 415


def test_unsupported_modality_is_400_not_500(client):
    response = client.post(
        "/v1/report",
        headers={"X-API-Key": "test-key-1"},
        files={"image": _png()},
        data={"modality": "chest_xray"},
    )
    assert response.status_code == 400
    assert "chest_xray" in response.json()["detail"]


def test_oversized_upload_is_413(client, monkeypatch):
    monkeypatch.setattr(settings, "max_upload_bytes", 1024)
    response = client.post(
        "/v1/report",
        headers={"X-API-Key": "test-key-1"},
        files={"image": ("big.png", io.BytesIO(b"\x89PNG\r\n\x1a\n" + b"\x00" * 5000), "image/png")},
    )
    assert response.status_code == 413


def test_empty_upload_is_400(client):
    response = client.post(
        "/v1/report",
        headers={"X-API-Key": "test-key-1"},
        files={"image": ("empty.png", io.BytesIO(b""), "image/png")},
    )
    assert response.status_code == 400


def test_dicom_endpoint_validates_content_type(client):
    """This endpoint previously accepted any file of any size."""
    response = client.post(
        "/v1/analyze-dicom",
        headers={"X-API-Key": "test-key-1"},
        files={"dicom_file": ("x.exe", io.BytesIO(b"MZ"), "application/octet-stream")},
    )
    assert response.status_code == 415


def test_undecodable_dicom_is_422_not_a_blank_image(client):
    """Undecodable pixel data must fail, not reach the model as grey filler."""
    stub = b"\x00" * 128 + b"DICM"
    response = client.post(
        "/v1/analyze-dicom",
        headers={"X-API-Key": "test-key-1"},
        files={"dicom_file": ("stub.dcm", io.BytesIO(stub), "application/dicom")},
    )
    assert response.status_code == 422


def test_unknown_window_preset_is_400(client):
    response = client.post(
        "/v1/analyze-dicom",
        headers={"X-API-Key": "test-key-1"},
        files={"dicom_file": ("s.dcm", io.BytesIO(b"\x00" * 128 + b"DICM"), "application/dicom")},
        data={"window": "not_a_window"},
    )
    assert response.status_code == 400
    assert "window preset" in response.json()["detail"]


# --- Image preparation ----------------------------------------------------

def test_oversized_image_is_downscaled_before_inference(monkeypatch):
    """A full phone screenshot costs latency on two image-carrying calls."""
    from PIL import Image
    monkeypatch.setattr(settings, "max_image_dimension", 1536)

    buffer = io.BytesIO()
    Image.new("RGB", (1080, 2400), "grey").save(buffer, format="PNG")
    original = buffer.getvalue()

    encoded = main._prepare_image_base64(original)
    decoded = base64.b64decode(encoded)

    with Image.open(io.BytesIO(decoded)) as resized:
        assert max(resized.size) <= 1536
        assert resized.size == (691, 1536)  # aspect ratio preserved
    assert len(decoded) < len(original)


def test_small_image_is_passed_through_untouched(monkeypatch):
    from PIL import Image
    monkeypatch.setattr(settings, "max_image_dimension", 1536)

    buffer = io.BytesIO()
    Image.new("L", (512, 512), 128).save(buffer, format="PNG")
    original = buffer.getvalue()

    assert base64.b64decode(main._prepare_image_base64(original)) == original


def test_undecodable_image_falls_back_to_original_bytes(monkeypatch):
    """Downscaling is an optimisation; it must never block a request."""
    monkeypatch.setattr(settings, "max_image_dimension", 1536)
    junk = b"not an image at all"
    assert base64.b64decode(main._prepare_image_base64(junk)) == junk


# --- CORS -----------------------------------------------------------------

def test_cors_is_not_a_wildcard_with_credentials():
    """'*' plus allow_credentials is rejected by browsers and unsafe here."""
    cors = next(
        m for m in app.user_middleware if "CORSMiddleware" in str(m.cls)
    )
    options = cors.kwargs
    assert options["allow_credentials"] is False
    assert "*" not in options["allow_origins"]


# --- Error disclosure -----------------------------------------------------

def test_internal_errors_do_not_leak_exception_text(client, monkeypatch):
    def boom():
        raise RuntimeError("secret path C:/keys/prod.pem and provider detail")

    monkeypatch.setattr(main, "get_report_graph", boom)

    response = client.post(
        "/v1/report",
        headers={"X-API-Key": "test-key-1"},
        files={"image": _png()},
    )

    assert response.status_code == 500
    assert "secret path" not in response.text
    assert "prod.pem" not in response.text
