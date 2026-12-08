"""The marketing home page's content and design (#710).

docs/plans/CRAWLABLE_HOME_PLAN.md, U2. The page is served by ``/`` when
``MARKETING_SITE`` is on; prices and the trial come from the billing code at
render time (D10), so these tests drive them through the same environment
variables the server reads.
"""
import base64
import hashlib
import json
import re
from html import escape
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient

from src.billing import plans
from src.brand import REPO_URL

ORIGIN = "https://trax.example"

_BILLING_ENV = (
    "BILLING_ENABLED", "STRIPE_SECRET_KEY", "TRIAL_DAYS", "TRIAL_PLAN",
    *(f"{p}_{k}" for p in ("FREE", "TIER_1", "TIER_2", "TIER_3")
      for k in ("NAME", "PRICE_LABEL")),
)


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    for name in _BILLING_ENV + ("SITE_INDEXABLE",):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("MARKETING_SITE", "1")
    monkeypatch.setenv("FRONTEND_ORIGIN", ORIGIN)


@pytest.fixture
def client():
    import api.router as router

    return TestClient(router.app)


def _home(client) -> str:
    resp = client.get("/")
    assert resp.status_code == 200
    return resp.text


def _billing_on(monkeypatch):
    monkeypatch.setenv("BILLING_ENABLED", "1")


class _Outline(HTMLParser):
    """Headings in order, and the text of every link."""

    def __init__(self):
        super().__init__()
        self.headings: list[int] = []
        self.links: list[str] = []
        self._link: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if re.fullmatch(r"h[1-6]", tag):
            self.headings.append(int(tag[1]))
        elif tag == "a":
            self._link = []

    def handle_endtag(self, tag):
        if tag == "a" and self._link is not None:
            self.links.append("".join(self._link).strip())
            self._link = None

    def handle_data(self, data):
        if self._link is not None:
            self._link.append(data)


def _ld_json(html: str) -> list[str]:
    return re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)


# ── structure ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("billing", [False, True])
def test_document_structure(client, monkeypatch, billing):
    if billing:
        _billing_on(monkeypatch)
    html = _home(client)
    outline = _Outline()
    outline.feed(html)

    assert outline.headings.count(1) == 1
    assert outline.headings[0] == 1
    for prev, cur in zip(outline.headings, outline.headings[1:]):
        assert cur <= prev + 1, outline.headings
    assert outline.links and all(outline.links), outline.links
    assert '<html lang="en">' in html
    assert '<meta name="viewport"' in html


def test_title_and_description(client):
    html = _home(client)
    assert "<title>TraxJourney — your whole trip on one map</title>" in html
    assert '<meta name="description" content="Keep every trip on one map:' in html
    assert "Your whole trip, on one map." in html


# ── prices: only what the server sells ───────────────────────────────────────

def test_billing_on_shows_every_plan_from_the_catalogue(client, monkeypatch):
    _billing_on(monkeypatch)
    html = _home(client)
    assert 'id="plans"' in html
    for plan in plans.catalogue():
        assert escape(plan["name"]) in html
        assert escape(plan["price_label"]) in html
        for feature in plan["features"]:
            assert escape(feature) in html
    assert "Prices include VAT where applicable." in html


def test_price_label_follows_the_environment(client, monkeypatch):
    _billing_on(monkeypatch)
    assert "€0.99 / month" in _home(client)
    monkeypatch.setenv("TIER_1_PRICE_LABEL", "€1.49 per month")
    html = _home(client)
    assert "€1.49 per month" in html
    assert "€0.99 / month" not in html


def test_billing_off_shows_no_plans_and_no_price(client, monkeypatch):
    monkeypatch.setenv("BILLING_ENABLED", "0")
    html = _home(client)
    assert 'id="plans"' not in html
    assert "€" not in html
    assert "/ month" not in html
    for plan in plans.catalogue():
        if plan["id"] != plans.FREE:
            assert plan["name"] not in html


# ── the trial line ───────────────────────────────────────────────────────────

def test_trial_sentence_carries_the_configured_plan_and_days(client, monkeypatch):
    _billing_on(monkeypatch)
    monkeypatch.setenv("TRIAL_PLAN", "tier_3")
    monkeypatch.setenv("TRIAL_DAYS", "21")
    monkeypatch.setenv("TIER_3_NAME", "Explorer")
    html = _home(client)
    assert re.search(r"Every new account gets Explorer for 21\s+days\.", html)
    assert re.search(r"Free for your first 21 days", html)
    assert "No card needed, and nothing is charged when it ends." in html


def test_no_trial_sentence_when_trials_are_off(client, monkeypatch):
    _billing_on(monkeypatch)
    monkeypatch.setenv("TRIAL_DAYS", "0")
    html = _home(client)
    assert "Every new account gets" not in html
    assert "first 0 days" not in html


def test_no_trial_sentence_when_billing_is_off(client, monkeypatch):
    monkeypatch.setenv("BILLING_ENABLED", "0")
    assert "Every new account gets" not in _home(client)


# ── structured data ──────────────────────────────────────────────────────────

def test_json_ld_parses_names_the_origin_and_has_no_offers(client, monkeypatch):
    _billing_on(monkeypatch)
    blocks = _ld_json(_home(client))
    assert len(blocks) == 1
    data = json.loads(blocks[0])
    assert data["@type"] == "SoftwareApplication"
    assert data["url"] == ORIGIN + "/"
    assert "offers" not in data  # guard for R1-3


# ── no third-party request ───────────────────────────────────────────────────

def test_no_absolute_url_outside_the_repo_and_the_canonical_tags(client, monkeypatch):
    _billing_on(monkeypatch)
    html = _home(client)
    for block in _ld_json(html):
        html = html.replace(block, "")

    assert not re.search(r'\ssrc="https?://', html)
    assert not re.search(r"url\(\s*['\"]?https?://", html)
    for tag in re.findall(r"<link\b[^>]*>", html):
        if "stylesheet" in tag:
            assert not re.search(r'href="https?://', tag)

    allowed_tags = (
        f'<link rel="canonical" href="{ORIGIN}/">',
        f'<meta property="og:url" content="{ORIGIN}/">',
        f'<meta property="og:image" content="{ORIGIN}/icons/Icon-512.png">',
    )
    for tag in allowed_tags:
        assert tag in html
        html = html.replace(tag, "")
    for url in re.findall(r"https?://[^\s\"'<>)]+", html):
        assert url.startswith(REPO_URL), url


# ── the page as served ───────────────────────────────────────────────────────

def test_page_keeps_the_csp_and_has_one_inline_script(client, monkeypatch):
    _billing_on(monkeypatch)
    resp = client.get("/")
    scripts = re.findall(r"<script(\s[^>]*)?>(.*?)</script>", resp.text, re.S)
    inline = [body for attrs, body in scripts if "ld+json" not in (attrs or "")]
    assert len(inline) == 1
    digest = base64.b64encode(hashlib.sha256(inline[0].encode()).digest()).decode()
    assert f"script-src 'sha256-{digest}'" in resp.headers["content-security-policy"]
    assert resp.text.count("<script") == len(scripts)


@pytest.mark.parametrize("billing", [False, True])
def test_fully_rendered_and_small(client, monkeypatch, billing):
    if billing:
        _billing_on(monkeypatch)
    resp = client.get("/")
    assert "{{" not in resp.text and "{%" not in resp.text
    assert len(resp.content) < 60 * 1024
