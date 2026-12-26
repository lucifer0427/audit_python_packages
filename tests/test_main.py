from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_index_page():
    # Use with TestClient(app) as client: or manual lifespan trigger
    # But the simplest way is to use a context manager if available or
    # just mock _index_html for this specific test.
    with patch("app.main._index_html", "<html>upload</html>"):
        response = client.get("/")
        assert response.status_code == 200
        assert "upload" in response.text.lower()


def test_lifespan(tmp_path):
    # Test lifespan by using the FastAPI lifespan manager
    from app.main import lifespan

    # Mock settings.REPORTS_DIR to use tmp_path
    with patch("app.config.settings.REPORTS_DIR", tmp_path):
        # Use a mock app
        mock_app = MagicMock()
        mock_app.state = MagicMock()

        # Run lifespan start
        # Since lifespan is an asynccontextmanager, we need to run it in an event loop
        import asyncio

        async def run_lifespan():
            async with lifespan(mock_app):
                assert tmp_path.exists()
                assert hasattr(mock_app.state, "http_client")
                assert hasattr(mock_app.state, "osv_cache")
                assert hasattr(mock_app.state, "pypi_cache")
                assert hasattr(mock_app.state, "meta_cache")
                assert hasattr(mock_app.state, "job_manager")

        asyncio.run(run_lifespan())


def test_rate_limiter_proxy_header_and_message():
    from fastapi import FastAPI

    from app.utils.ratelimit import InMemoryRateLimiter, RateLimitMiddleware

    test_app = FastAPI()
    limiter = InMemoryRateLimiter(max_requests=1, window_seconds=30)
    test_app.add_middleware(RateLimitMiddleware, limiter=limiter, trust_proxy_headers=True)

    @test_app.post("/api/audit")
    async def dummy_audit():
        return {"ok": True}

    tc = TestClient(test_app)
    r1 = tc.post("/api/audit", headers={"X-Real-IP": "10.0.0.1"})
    r2 = tc.post("/api/audit", headers={"X-Real-IP": "10.0.0.2"})
    r3 = tc.post("/api/audit", headers={"X-Real-IP": "10.0.0.1"})

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r3.status_code == 429
    assert "上限 1 次/30 秒" in r3.json()["detail"]
