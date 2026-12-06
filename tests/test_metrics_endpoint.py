"""The /metrics scrape endpoint and its HTTP instrumentation (issue #125).

Exercised against the real ``api.router.app`` — route ordering and the
instrumentator wiring are precisely what these tests are protecting.
"""

import importlib
import logging

import pytest
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.testclient import TestClient
from prometheus_client import CONTENT_TYPE_LATEST

from api.metrics import router as metrics_router


@pytest.fixture(scope="module")
def client():
    import api.router as router
    return TestClient(router.app)


def _scrape(client, token="right"):
    return client.get("/metrics", headers={"Authorization": f"Bearer {token}"})


class TestMetricsAuth:
    def test_disabled_when_no_token_configured(self, client, monkeypatch):
        """Secure by default: Caddy proxies every path of the public domain to
        this app, so a deployment that never sets METRICS_TOKEN must not
        publish its internals just because the code shipped."""
        monkeypatch.delenv("METRICS_TOKEN", raising=False)
        assert client.get("/metrics").status_code == 404

    def test_rejects_a_wrong_token(self, client, monkeypatch):
        monkeypatch.setenv("METRICS_TOKEN", "right")
        assert _scrape(client, "wrong").status_code == 401

    def test_rejects_a_missing_header(self, client, monkeypatch):
        monkeypatch.setenv("METRICS_TOKEN", "right")
        assert client.get("/metrics").status_code == 401

    def test_rejects_a_non_ascii_token_without_an_error(self, monkeypatch, caplog):
        """Starlette decodes headers as latin-1, and hmac.compare_digest raises
        TypeError on non-ASCII str. Anyone could turn that into a 500 and an
        ERROR log line (issue #450); it must be a plain 401."""
        import logging

        import api.router as router

        monkeypatch.setenv("METRICS_TOKEN", "right")
        lenient = TestClient(router.app, raise_server_exceptions=False)
        with caplog.at_level(logging.ERROR):
            resp = lenient.get("/metrics", headers={"Authorization": b"Bearer \xff"})
        assert resp.status_code == 401
        assert not [r for r in caplog.records if r.levelno >= logging.ERROR]

    @pytest.mark.parametrize("presented, expected_status", [
        (b"Bearer abc\xe9", 200),  # the very bytes the environment held
        (b"Bearer wrong", 401),
    ])
    def test_a_token_that_is_not_utf8_still_works(
            self, monkeypatch, presented, expected_status):
        """On Linux os.environ decodes undecodable bytes as lone surrogates
        (surrogateescape): METRICS_TOKEN=b"abc\\xe9" reads as "abc\\udce9".
        Encoding that strictly as UTF-8 raises, a 500 on every scrape.

        Driven through httpx's ASGI transport rather than TestClient, which
        re-encodes header bytes as UTF-8 (``\\xe9`` -> ``\\xc3\\xa9``) where a
        real server passes them through untouched."""
        import asyncio

        import httpx

        import api.metrics as metrics_mod
        import api.router as router

        monkeypatch.setattr(metrics_mod, "_configured_token", lambda: "abc\udce9")

        async def scrape():
            transport = httpx.ASGITransport(app=router.app, raise_app_exceptions=False)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
                return await c.get("/metrics", headers={"Authorization": presented})

        assert asyncio.run(scrape()).status_code == expected_status

    def test_a_token_no_encoding_can_represent_is_a_401(self, monkeypatch):
        """surrogateescape only maps U+DC80..U+DCFF back to bytes; any other
        lone surrogate still raises. os.environ can't produce one on Linux, but
        a scrape must never become a 500."""
        import api.metrics as metrics_mod
        import api.router as router

        monkeypatch.setattr(metrics_mod, "_configured_token", lambda: "abc\ud800")
        lenient = TestClient(router.app, raise_server_exceptions=False)
        assert _scrape(lenient, "abc").status_code == 401

    def test_rejects_a_non_bearer_scheme(self, client, monkeypatch):
        monkeypatch.setenv("METRICS_TOKEN", "right")
        assert client.get(
            "/metrics", headers={"Authorization": "Basic right"}
        ).status_code == 401

    def test_serves_prometheus_text_with_the_right_token(self, client, monkeypatch):
        monkeypatch.setenv("METRICS_TOKEN", "right")
        client.get("/api/version")  # the HTTP metrics appear on first request
        resp = _scrape(client)

        assert resp.status_code == 200
        assert resp.headers["content-type"] == CONTENT_TYPE_LATEST
        assert "# HELP traxjourney_http_requests_total" in resp.text

    def test_token_is_read_per_request(self, client, monkeypatch):
        """Read from the environment at request time, so enabling metrics on a
        running deployment doesn't need a rebuilt image."""
        monkeypatch.delenv("METRICS_TOKEN", raising=False)
        assert client.get("/metrics").status_code == 404
        monkeypatch.setenv("METRICS_TOKEN", "later")
        assert _scrape(client, "later").status_code == 200


class TestScrapeIsQuiet:
    def test_a_valid_scrape_logs_no_warning(self, client, caplog, monkeypatch):
        """METRICS_TOKEN is an opaque bearer token, not a JWT. The access-log
        middleware's best-effort JWT decode of every Authorization header used
        to warn ``invalid JWT rejected`` on each scrape (issue #446) — a steady
        stream of false alarms in Loki, on the interval Alloy scrapes at, that
        drowned the forged-token signal the warning exists for."""
        monkeypatch.setenv("METRICS_TOKEN", "right")
        with caplog.at_level(logging.WARNING):
            resp = _scrape(client)

        assert resp.status_code == 200
        assert [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING] == []


class TestHttpInstrumentation:
    def test_requests_are_counted_under_the_route_template(self, client, monkeypatch):
        monkeypatch.setenv("METRICS_TOKEN", "right")
        client.get("/api/projects/alpha")
        client.get("/api/projects/beta")

        body = _scrape(client).text

        # The path parameter is templated, so two distinct projects — and every
        # project name a user ever invents — share a single time series.
        assert 'handler="/api/projects/{trip_id}"' in body
        assert 'handler="/api/projects/alpha"' not in body
        assert "traxjourney_http_requests_total" in body

    def test_status_codes_are_not_grouped(self, client, monkeypatch):
        """409 (optimistic-lock conflict) and 401-vs-404 are individually
        actionable; a `4xx` bucket would hide exactly what we watch for."""
        monkeypatch.setenv("METRICS_TOKEN", "right")
        client.get("/api/projects/alpha")  # 401 — no bearer token

        body = _scrape(client).text
        assert 'status="401"' in body
        assert 'status="4xx"' not in body

    def test_inprogress_gauge_is_exposed(self, client, monkeypatch):
        """Distinguishing a slow request from a stuck one is what issue #45's
        investigation lacked."""
        monkeypatch.setenv("METRICS_TOKEN", "right")
        assert "traxjourney_http_requests_inprogress" in _scrape(client).text

    def test_metrics_endpoint_excludes_itself(self, client, monkeypatch):
        monkeypatch.setenv("METRICS_TOKEN", "right")
        _scrape(client)
        assert 'handler="/metrics"' not in _scrape(client).text


class TestReloadSafety:
    def test_reloading_the_router_does_not_duplicate_collectors(self):
        """prometheus_client refuses to register a metric name twice, and
        tests/test_version_endpoint.py reloads api.router to re-read
        APP_VERSION — so instrumentation has to survive a module reload."""
        import api.router as router

        importlib.reload(router)
        importlib.reload(router)  # twice, to be sure the cleanup is repeatable


class TestRouteOrdering:
    def test_spa_fallback_does_not_swallow_metrics(self, monkeypatch, tmp_path):
        """api/router.py registers a `/{full_path:path}` catch-all that serves
        the Flutter web build. Starlette matches routes in registration order,
        so /metrics must be included BEFORE it — otherwise a scrape silently
        gets index.html with a 200 and Prometheus records nothing useful.

        Built standalone because the SPA route only exists in api.router when a
        web_client/ build is present, which it isn't in CI."""
        app = FastAPI()
        app.include_router(metrics_router)

        (tmp_path / "index.html").write_text("<html>spa</html>")

        @app.get("/{full_path:path}", include_in_schema=False)
        def _spa(full_path: str):
            return FileResponse(tmp_path / "index.html")

        monkeypatch.setenv("METRICS_TOKEN", "right")
        resp = _scrape(TestClient(app))

        assert resp.status_code == 200
        assert "spa" not in resp.text
        assert resp.headers["content-type"].startswith("text/plain")
