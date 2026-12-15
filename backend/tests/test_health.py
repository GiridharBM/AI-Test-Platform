from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health_returns_ok():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "ai-test-platform"}


def test_index_serves_spa_entry():
    # Regression: index() referenced FileResponse without importing it,
    # raising NameError on every GET /.
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert len(response.content) > 0
