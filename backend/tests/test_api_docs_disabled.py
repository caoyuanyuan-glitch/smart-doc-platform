"""Framework docs endpoints (Swagger UI / ReDoc / OpenAPI schema) must not be exposed."""
from fastapi.testclient import TestClient

from app.main import app

DISABLED_PATHS = (
    "/docs",
    "/redoc",
    "/openapi.json",
    "/docs/oauth2-redirect",
)


def test_framework_docs_routes_are_not_registered():
    registered = {route.path for route in app.routes}
    for path in DISABLED_PATHS:
        assert path not in registered, f"{path} should not be registered"


def test_framework_docs_endpoints_return_404():
    client = TestClient(app)
    for path in DISABLED_PATHS:
        response = client.get(path)
        assert response.status_code == 404, f"{path} returned {response.status_code}"


def test_business_docs_routes_still_work():
    registered = {route.path for route in app.routes}
    assert "/api/qa/docs/chat" in registered
    assert "/api/translation/docs" in registered
