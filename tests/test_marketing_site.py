"""The crawlable site plumbing: `/`, robots.txt, sitemap.xml and the noindex header (#710).

docs/plans/CRAWLABLE_HOME_PLAN.md, U1. The web-build catch-all only exists when
``web_client/`` does at import time, so, like tests/test_legal_pages.py, the
router is reloaded with that directory reported present for the "web build"
cases.
"""
import base64
import hashlib
import importlib
import logging
import os
import re
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient

from src.web_pages import site

_SHELL = "<!doctype html><html><body>spa shell</body></html>"
ORIGIN = "https://trax.example"
ROBOTS = "x-robots-tag"
NOINDEX = "noindex, nofollow"
INDEXABLE_PATHS = ["/polarsteps-alternative", "/import-from-polarsteps", "/privacy", "/terms",
                   "/favicon.png", "/icons/Icon-512.png"]


@pytest.fixture(autouse=True)
def _clean_settings(monkeypatch):
    monkeypatch.delenv("MARKETING_SITE", raising=False)
    monkeypatch.delenv("SITE_INDEXABLE", raising=False)
    monkeypatch.setenv("FRONTEND_ORIGIN", ORIGIN)


@pytest.fixture
def plain_client():
    """No web build: no catch-all."""
    import api.router as router

    return TestClient(router.app)


@pytest.fixture
def spa_client(monkeypatch, tmp_path):
    """With a web build: the catch-all is registered."""
    import api.router as router

    (tmp_path / "index.html").write_text(_SHELL)
    (tmp_path / "main.dart.js").write_text("// bundle")
    (tmp_path / "favicon.png").write_bytes(b"png")
    (tmp_path / "icons").mkdir()
    (tmp_path / "icons" / "Icon-512.png").write_bytes(b"png")
    expected = os.path.normpath(
        os.path.join(os.path.dirname(router.__file__), "..", "web_client"))
    real_isdir = os.path.isdir

    def _isdir(path):
        if os.path.normpath(str(path)) == expected:
            return True
        return real_isdir(path)

    monkeypatch.setattr(os.path, "isdir", _isdir)
    importlib.reload(router)
    monkeypatch.setattr(os.path, "isdir", real_isdir)
    monkeypatch.setattr(router, "_web_dir", str(tmp_path))
    try:
        yield TestClient(router.app)
    finally:
        monkeypatch.undo()
        importlib.reload(router)


def _on(monkeypatch, *names):
    for name in names:
        monkeypatch.setenv(name, "1")


# ── defaults: a server that sets nothing ─────────────────────────────────────

def test_defaults_root_is_the_shell_with_a_web_build(spa_client):
    resp = spa_client.get("/")
    assert resp.status_code == 200
    assert resp.text == _SHELL
    assert resp.headers["cache-control"] == "no-cache"


def test_defaults_root_is_404_without_a_web_build(plain_client):
    assert plain_client.get("/").status_code == 404


@pytest.mark.parametrize("fixture", ["spa_client", "plain_client"])
def test_defaults_robots_forbids_nothing_and_names_no_sitemap(fixture, request):
    client = request.getfixturevalue(fixture)
    resp = client.get("/robots.txt")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "text/plain; charset=utf-8"
    assert "Disallow: /" not in resp.text
    assert "Sitemap" not in resp.text
    assert client.head("/robots.txt").status_code == 200


@pytest.mark.parametrize("fixture", ["spa_client", "plain_client"])
def test_defaults_sitemap_is_404(fixture, request):
    assert request.getfixturevalue(fixture).get("/sitemap.xml").status_code == 404


def test_defaults_everything_says_noindex(spa_client):
    for path in ["/privacy", "/terms", "/", "/login", "/main.dart.js", "/docs",
                 "/api/version", "/robots.txt"]:
        assert spa_client.get(path).headers[ROBOTS] == NOINDEX, path


def test_defaults_legal_pages_say_noindex_without_a_web_build(plain_client):
    for path in ["/privacy", "/terms", "/api/version", "/api/nope"]:
        assert plain_client.get(path).headers[ROBOTS] == NOINDEX, path


# ── MARKETING_SITE only ───────────────────────────────────────────────────────

@pytest.mark.parametrize("fixture", ["spa_client", "plain_client"])
def test_marketing_home_is_html_with_csp(fixture, request, monkeypatch):
    client = request.getfixturevalue(fixture)
    _on(monkeypatch, "MARKETING_SITE")
    resp = client.get("/")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert resp.text != _SHELL
    assert "<h1" in resp.text
    assert "Content-Security-Policy" in resp.headers
    assert resp.headers[ROBOTS] == NOINDEX
    assert resp.headers["cache-control"] == "no-cache"
    assert client.head("/").status_code == 200
    assert client.get("/sitemap.xml").status_code == 404


# ── both settings on ─────────────────────────────────────────────────────────

def test_both_on_indexable_paths_have_no_robots_header(spa_client, monkeypatch):
    _on(monkeypatch, "MARKETING_SITE", "SITE_INDEXABLE")
    for path in ["/"] + INDEXABLE_PATHS:
        assert ROBOTS not in spa_client.get(path).headers, path


def test_both_on_everything_else_says_noindex(spa_client, monkeypatch):
    _on(monkeypatch, "MARKETING_SITE", "SITE_INDEXABLE")
    for path in ["/login", "/share/abc", "/delete-account", "/docs", "/openapi.json",
                 "/api/version", "/api/nope", "/main.dart.js", "/robots.txt",
                 "/sitemap.xml"]:
        assert spa_client.get(path).headers[ROBOTS] == NOINDEX, path


def test_both_on_robots_names_the_sitemap_and_forbids_nothing(spa_client, monkeypatch):
    _on(monkeypatch, "MARKETING_SITE", "SITE_INDEXABLE")
    text = spa_client.get("/robots.txt").text
    assert f"Sitemap: {ORIGIN}/sitemap.xml" in text
    assert "Disallow: /" not in text


def test_both_on_sitemap_is_well_formed_and_absolute(spa_client, monkeypatch):
    _on(monkeypatch, "MARKETING_SITE", "SITE_INDEXABLE")
    resp = spa_client.get("/sitemap.xml")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/xml")
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    locs = [e.text for e in ET.fromstring(resp.content).findall("s:url/s:loc", ns)]
    assert locs == [f"{ORIGIN}/", f"{ORIGIN}/polarsteps-alternative",
                    f"{ORIGIN}/import-from-polarsteps", f"{ORIGIN}/privacy", f"{ORIGIN}/terms"]
    assert spa_client.head("/sitemap.xml").status_code == 200


# ── the home page itself ─────────────────────────────────────────────────────

def test_csp_hash_matches_the_rendered_inline_script(plain_client, monkeypatch):
    _on(monkeypatch, "MARKETING_SITE")
    resp = plain_client.get("/")
    scripts = re.findall(r"<script(\s[^>]*)?>(.*?)</script>", resp.text, re.S)
    inline = [body for attrs, body in scripts if "ld+json" not in (attrs or "")]
    assert len(inline) == 1
    digest = base64.b64encode(hashlib.sha256(inline[0].encode()).digest()).decode()
    csp = resp.headers["content-security-policy"]
    assert f"script-src 'sha256-{digest}'" in csp
    assert "default-src 'none'" in csp
    assert resp.text.count("<script") == len(scripts)


def test_canonical_and_og_url_are_the_public_origin(plain_client, monkeypatch):
    _on(monkeypatch, "MARKETING_SITE")
    html = plain_client.get("/").text
    assert f'<link rel="canonical" href="{ORIGIN}/">' in html
    assert f'<meta property="og:url" content="{ORIGIN}/">' in html


def test_base_layout_links_the_png_favicon(plain_client, monkeypatch):
    _on(monkeypatch, "MARKETING_SITE")
    assert '<link rel="icon" type="image/png" href="/favicon.png">' in plain_client.get("/").text


def test_indexable_paths_follow_the_settings(monkeypatch):
    assert "/" not in site.indexable_paths()
    _on(monkeypatch, "MARKETING_SITE")
    assert "/" in site.indexable_paths()


# ── SITE_INDEXABLE only ──────────────────────────────────────────────────────

def test_indexable_only_serves_no_sitemap(spa_client, monkeypatch):
    _on(monkeypatch, "SITE_INDEXABLE")
    assert "Sitemap" not in spa_client.get("/robots.txt").text
    assert spa_client.get("/sitemap.xml").status_code == 404
    assert ROBOTS not in spa_client.get("/privacy").headers
    assert spa_client.get("/").headers[ROBOTS] == NOINDEX


@pytest.mark.parametrize("settings, warns", [
    (("SITE_INDEXABLE",), True),
    (("SITE_INDEXABLE", "MARKETING_SITE"), False),
    ((), False),
])
def test_startup_warns_only_for_indexable_without_marketing(settings, warns, monkeypatch, caplog):
    import api.router as router

    _on(monkeypatch, *settings)
    monkeypatch.setattr(router, "_IS_API_PROCESS", False)  # no migrations or scheduler
    with caplog.at_level(logging.WARNING, logger=router.__name__):
        with TestClient(router.app):
            pass
    assert any("SITE_INDEXABLE is set without MARKETING_SITE" in r.getMessage()
               for r in caplog.records) is warns


def test_unknown_api_path_is_still_a_json_404(spa_client):
    resp = spa_client.get("/api/nope")
    assert resp.status_code == 404
    assert resp.headers["content-type"].startswith("application/json")
