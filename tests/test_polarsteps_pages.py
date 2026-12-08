"""The Polarsteps comparison page, the import guide and their media route (#711).

docs/plans/POLARSTEPS_PAGES_PLAN.md, U1. Like tests/test_marketing_site.py,
the router is reloaded with ``web_client/`` reported present for the "web
build" cases. The guide's quoted button and field names are read back from the
Flutter sources, so renaming one in the app fails here.
"""
import importlib
import os
import re
from html import escape, unescape
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from src.billing import plans
from src.brand import REPO_URL
from src.web_pages import polarsteps_content, site

_SHELL = "<!doctype html><html><body>spa shell</body></html>"
ORIGIN = "https://trax.example"
ROBOTS = "x-robots-tag"
NOINDEX = "noindex, nofollow"
COMPARISON = "/polarsteps-alternative"
GUIDE = "/import-from-polarsteps"
PAGES = [COMPARISON, GUIDE]

_ROOT = Path(__file__).resolve().parents[1]
_SETTINGS = _ROOT / "flutter_client/lib/src/settings/settings_screen.dart"
_IMPORT = _ROOT / "flutter_client/lib/src/projects/polarsteps_import_screen.dart"
_TRIP = _ROOT / "flutter_client/lib/src/projects/app_screen.dart"
_PROJECTS = _ROOT / "flutter_client/lib/src/projects/projects_screen.dart"
_TEMPLATES = _ROOT / "src/web_pages/templates"
#: Before the autouse fixture points it at a temporary directory.
_REAL_MEDIA_DIR = site.MEDIA_DIR

_ENV = (
    "MARKETING_SITE", "SITE_INDEXABLE", "BILLING_ENABLED", "STRIPE_SECRET_KEY",
    "BILLING_ENFORCE_QUOTAS", "TRIAL_DAYS", "TRIAL_PLAN",
    *(f"{p}_{k}" for p in ("FREE", "TIER_1", "TIER_2", "TIER_3")
      for k in ("NAME", "PRICE_LABEL", "MAX_PROJECTS", "MAX_STORAGE_MB",
                "MAX_TRIP_DAYS")),
)


@pytest.fixture(autouse=True)
def _clean_settings(monkeypatch, tmp_path):
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FRONTEND_ORIGIN", ORIGIN)
    media = tmp_path / "site-media"
    media.mkdir()
    monkeypatch.setattr(site, "MEDIA_DIR", media)


@pytest.fixture
def plain_client():
    """No web build: no catch-all."""
    import api.router as router

    return TestClient(router.app)


@pytest.fixture
def spa_client(monkeypatch, tmp_path):
    """With a web build: the catch-all is registered."""
    import api.router as router

    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text(_SHELL)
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
    monkeypatch.setattr(router, "_web_dir", str(web))
    try:
        yield TestClient(router.app)
    finally:
        monkeypatch.undo()
        importlib.reload(router)


@pytest.fixture(params=["spa_client", "plain_client"])
def any_client(request):
    return request.getfixturevalue(request.param)


def _on(monkeypatch, *names):
    for name in names:
        monkeypatch.setenv(name, "1")


def _page(client, path) -> str:
    resp = client.get(path)
    assert resp.status_code == 200, path
    return resp.text


def _enforcing(monkeypatch):
    _on(monkeypatch, "MARKETING_SITE", "BILLING_ENABLED", "BILLING_ENFORCE_QUOTAS")


class _Outline(HTMLParser):
    def __init__(self):
        super().__init__()
        self.headings: list[int] = []

    def handle_starttag(self, tag, attrs):
        if re.fullmatch(r"h[1-6]", tag):
            self.headings.append(int(tag[1]))


def _meta(html: str) -> tuple[str, str]:
    title = re.search(r"<title>(.*?)</title>", html, re.S).group(1)
    description = re.search(r'<meta name="description" content="(.*?)">', html, re.S).group(1)
    return title, description


def _png(path: Path, size: tuple[int, int]) -> None:
    Image.new("RGB", size, (200, 30, 30)).save(path, format="PNG")


# ── served as pages when MARKETING_SITE is on ────────────────────────────────

@pytest.mark.parametrize("path", PAGES)
def test_marketing_on_serves_the_page(any_client, monkeypatch, path):
    _on(monkeypatch, "MARKETING_SITE")
    resp = any_client.get(path)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert "Content-Security-Policy" in resp.headers
    assert resp.headers["cache-control"] == "no-cache"
    assert resp.text != _SHELL
    head = any_client.head(path)
    assert head.status_code == 200
    assert head.headers["content-type"].startswith("text/html")


@pytest.mark.parametrize("billing", [False, True])
@pytest.mark.parametrize("path", PAGES)
def test_one_h1_and_no_skipped_heading_level(plain_client, monkeypatch, path, billing):
    if billing:
        _enforcing(monkeypatch)
    _on(monkeypatch, "MARKETING_SITE")
    outline = _Outline()
    outline.feed(_page(plain_client, path))
    assert outline.headings.count(1) == 1
    assert outline.headings[0] == 1
    for prev, cur in zip(outline.headings, outline.headings[1:]):
        assert cur <= prev + 1, outline.headings


def test_titles_and_descriptions_are_their_own(plain_client, monkeypatch):
    _on(monkeypatch, "MARKETING_SITE")
    metas = [_meta(_page(plain_client, path)) for path in ["/", *PAGES]]
    titles = [t for t, _ in metas]
    descriptions = [d for _, d in metas]
    assert len(set(titles)) == 3 and all(titles)
    assert len(set(descriptions)) == 3 and all(descriptions)


@pytest.mark.parametrize("path", PAGES)
def test_canonical_and_og_url_are_the_public_origin(plain_client, monkeypatch, path):
    _on(monkeypatch, "MARKETING_SITE")
    html = _page(plain_client, path)
    assert f'<link rel="canonical" href="{ORIGIN}{path}">' in html
    assert f'<meta property="og:url" content="{ORIGIN}{path}">' in html


@pytest.mark.parametrize("path", PAGES)
def test_pages_link_each_other_the_sign_up_and_home(plain_client, monkeypatch, path):
    _on(monkeypatch, "MARKETING_SITE")
    html = _page(plain_client, path)
    other = GUIDE if path == COMPARISON else COMPARISON
    for href in (other, "/register", "/"):
        assert f'href="{href}"' in html, href


@pytest.mark.parametrize("billing", [False, True])
@pytest.mark.parametrize("path", PAGES)
def test_no_script_and_fully_rendered(plain_client, monkeypatch, path, billing):
    if billing:
        _enforcing(monkeypatch)
    _on(monkeypatch, "MARKETING_SITE")
    html = _page(plain_client, path)
    assert "<script" not in html.lower()
    assert "{{" not in html and "{%" not in html


# ── without MARKETING_SITE: what an unknown path gets ────────────────────────

@pytest.mark.parametrize("path", PAGES)
def test_marketing_off_answers_like_an_unknown_path(any_client, path):
    unknown = any_client.get("/some-unknown-path")
    resp = any_client.get(path)
    assert resp.status_code == unknown.status_code
    assert resp.headers["content-type"] == unknown.headers["content-type"]
    if resp.headers["content-type"].startswith("application/json"):
        # The 404 body carries the request's own id.
        strip = lambda r: {k: v for k, v in r.json().items() if k != "request_id"}  # noqa: E731
        assert strip(resp) == strip(unknown)
        assert "request_id" in resp.json()
    else:
        assert resp.content == unknown.content
    assert resp.headers.get("cache-control") == unknown.headers.get("cache-control")
    assert resp.headers[ROBOTS] == NOINDEX


# ── indexing ─────────────────────────────────────────────────────────────────

def test_both_on_pages_are_indexable_and_in_the_sitemap(spa_client, monkeypatch):
    _on(monkeypatch, "MARKETING_SITE", "SITE_INDEXABLE")
    for path in PAGES:
        assert ROBOTS not in spa_client.get(path).headers, path
    sitemap = spa_client.get("/sitemap.xml").text
    for path in PAGES:
        assert f"<loc>{ORIGIN}{path}</loc><changefreq>monthly</changefreq>" in sitemap


def test_marketing_only_pages_say_noindex(spa_client, monkeypatch):
    _on(monkeypatch, "MARKETING_SITE")
    for path in PAGES:
        assert spa_client.get(path).headers[ROBOTS] == NOINDEX, path


# ── the comparison ───────────────────────────────────────────────────────────

def test_comparison_prints_every_statement_with_its_source_and_date(plain_client, monkeypatch):
    _on(monkeypatch, "MARKETING_SITE")
    html = _page(plain_client, COMPARISON)
    assert polarsteps_content.POLARSTEPS_DOES
    for statement, source in polarsteps_content.POLARSTEPS_DOES:
        assert escape(statement) in html
        assert f'href="{source}"' in html
    checked = polarsteps_content.CHECKED_ON
    assert f'<time datetime="{checked.isoformat()}">' in html
    assert f"{checked.day} {checked:%B} {checked.year}" in html
    assert re.search(r"Checked on <time[^>]*>[^<]+</time>\s+against Polarsteps' own pages\.",
                     html)
    assert "TraxJourney is not affiliated with Polarsteps." in html


@pytest.mark.parametrize("path", PAGES)
def test_only_absolute_urls_are_the_layout_the_repo_and_the_sources(plain_client, monkeypatch, path):
    _enforcing(monkeypatch)
    html = _page(plain_client, path)
    for tag in (f'<link rel="canonical" href="{ORIGIN}{path}">',
                f'<meta property="og:url" content="{ORIGIN}{path}">',
                f'<meta property="og:image" content="{ORIGIN}/icons/Icon-512.png">'):
        assert tag in html
        html = html.replace(tag, "")
    sources = {source for _, source in polarsteps_content.POLARSTEPS_DOES}
    allowed = sources if path == COMPARISON else set()
    for url in re.findall(r"https?://[^\s\"'<>)]+", html):
        assert url.startswith(REPO_URL) or url in allowed, url


# ── the guide: the app's own words ───────────────────────────────────────────

#: Quotes whose wording on the page is not a literal of the app: the page's
#: text, and the Dart source that produces it.
_TEMPLATED_QUOTES = {
    "Import N steps": "Text('Import $count ${count == 1 ? 'step' : 'steps'}')",
}


#: Each quoted name, and the one Dart file whose screen the guide describes
#: where it quotes it. A twin of the same literal inside that file is not told apart.
_QUOTE_SCREENS = {
    "New Project": _PROJECTS,
    "Create": _PROJECTS,
    "Settings": _SETTINGS,
    "Polarsteps": _SETTINGS,
    "remember_token": _SETTINGS,
    "Connect Polarsteps": _SETTINGS,
    "Connected": _SETTINGS,
    "Disconnect": _SETTINGS,
    "Import steps from Polarsteps": _TRIP,
    "More options": _TRIP,
    "Change trip": _IMPORT,
    "Select all": _IMPORT,
    "Clear": _IMPORT,
    "Import N steps": _IMPORT,
    "Close": _IMPORT,
    "Details": _IMPORT,
    "Already imported": _IMPORT,
    "Your Polarsteps session expired": _IMPORT,
    "Reconnect & resume": _IMPORT,
    "Complete the import": _IMPORT,
}


def _quotes(html: str) -> list[str]:
    raw = re.findall(r'<span class="ui">(.*?)</span>', html, re.S)
    return [" ".join(unescape(re.sub(r"<[^>]+>", "", q)).split()) for q in raw]


def test_every_quoted_name_is_the_apps_own_string(plain_client, monkeypatch):
    _enforcing(monkeypatch)
    quotes = _quotes(_page(plain_client, GUIDE))
    # Not vacuous: the names the steps rely on are all quoted.
    for name in ("New Project", "Create", "Settings", "Polarsteps", "remember_token",
                 "Connect Polarsteps", "Disconnect", "Import steps from Polarsteps",
                 "More options", "Change trip", "Import N steps",
                 "Complete the import", "Already imported"):
        assert name in quotes, name
    for quote in quotes:
        assert quote in _QUOTE_SCREENS, f"quoted but not pinned to a screen: {quote}"
        literal = _TEMPLATED_QUOTES.get(quote, f"'{quote}'")
        assert literal in _QUOTE_SCREENS[quote].read_text(encoding="utf-8"), quote


def test_creation_card_strings_are_on_the_projects_screen():
    projects = (_ROOT / "flutter_client/lib/src/projects/projects_screen.dart").read_text(
        encoding="utf-8")
    assert "title: 'New Project'" in projects
    assert "const Text('Create')" in projects


def test_settings_hint_names_the_cookie_path_the_guide_describes():
    settings = _SETTINGS.read_text(encoding="utf-8")
    assert "DevTools → Application → Cookies → polarsteps.com → copy the remember_token value." in settings


# ── the guide: limits from the configuration ─────────────────────────────────

def _free_limits() -> list[str]:
    free = next(p for p in plans.catalogue() if p["id"] == plans.FREE)
    return free["features"][:3]


def test_enforcing_shows_the_free_limits_and_the_trial(plain_client, monkeypatch):
    _enforcing(monkeypatch)
    html = _page(plain_client, GUIDE)
    for line in _free_limits():
        assert f"<li>{escape(line)}</li>" in html
    assert "1 trip" in _free_limits()
    assert re.search(r"A new account starts with Tier 2 for 14 days", html)
    assert "This server sets no limits" not in html
    assert "outside the days your plan covers" in html
    assert re.search(r"When an import reaches your photo storage limit, a photo that does not "
                     r"fit is\s+not kept\. The photos it could not keep are counted as left out\. "
                     r"If your account\s+ends up holding more than its storage, the import "
                     r"stops there and the result\s+says how many steps were not imported\. "
                     r"Those steps stay selected\.", html)
    assert "checked when you create the trip, not during the" in html


def test_free_limits_follow_the_environment(plain_client, monkeypatch):
    _enforcing(monkeypatch)
    monkeypatch.setenv("FREE_MAX_PROJECTS", "3")
    monkeypatch.setenv("FREE_MAX_TRIP_DAYS", "21")
    monkeypatch.setenv("FREE_MAX_STORAGE_MB", "750")
    monkeypatch.setenv("FREE_NAME", "Starter")
    html = _page(plain_client, GUIDE)
    assert "<li>3 trips</li>" in html
    assert "<li>Up to 21 days per trip</li>" in html
    assert "<li>750 MB of photos</li>" in html
    assert "the Starter plan allows" in html
    assert "1 trip<" not in html
    assert "10 days" not in html


def test_trial_sentence_follows_the_environment(plain_client, monkeypatch):
    _enforcing(monkeypatch)
    monkeypatch.setenv("TRIAL_PLAN", "tier_3")
    monkeypatch.setenv("TRIAL_DAYS", "21")
    monkeypatch.setenv("TIER_3_NAME", "Explorer")
    html = _page(plain_client, GUIDE)
    assert re.search(r"A new account starts with Explorer for 21 days", html)
    assert "14 days" not in html


def test_no_trial_sentence_when_trials_are_off(plain_client, monkeypatch):
    _enforcing(monkeypatch)
    monkeypatch.setenv("TRIAL_DAYS", "0")
    html = _page(plain_client, GUIDE)
    assert "A new account starts with" not in html
    assert re.search(r"<p>The Free plan allows:</p>", html)


@pytest.mark.parametrize("billing", ["off", "on-not-enforced"])
def test_no_limits_without_enforcement(plain_client, monkeypatch, billing):
    _on(monkeypatch, "MARKETING_SITE")
    if billing == "on-not-enforced":
        _on(monkeypatch, "BILLING_ENABLED")
    else:
        monkeypatch.setenv("BILLING_ENABLED", "0")
    html = _page(plain_client, GUIDE)
    assert "This server sets no limits on an import" in html
    assert "A new account starts with" not in html
    assert not re.search(r"\d+\s*(trips?|days?|MB|GB)\b", html)
    for line in _free_limits():
        assert escape(line) not in html


@pytest.mark.parametrize("name", ["polarsteps_import_guide.html.jinja2",
                                  "polarsteps_alternative.html.jinja2"])
def test_no_limit_is_typed_into_the_templates(name):
    text = (_TEMPLATES / name).read_text(encoding="utf-8")
    assert not re.search(r"\d+\s*(trips?|days?|MB|GB|megabytes?)\b", text)


# ── /site-media/ and the screenshots ─────────────────────────────────────────

@pytest.mark.parametrize("marketing", [False, True])
@pytest.mark.parametrize("url", [
    "/site-media/unknown.png",
    "/site-media/%2e%2e",
    "/site-media/%2e%2e/assets/app_icon.png",
    "/site-media/a/b",
    "/site-media/",
    "/site-media/polarsteps-connect.png",  # listed, but the file is absent
])
def test_media_404s_never_the_shell(any_client, monkeypatch, url, marketing):
    if marketing:
        _on(monkeypatch, "MARKETING_SITE")
    resp = any_client.get(url)
    assert resp.status_code == 404, url
    assert resp.text != _SHELL
    assert any_client.head(url).status_code == 404


def test_media_names_are_the_slots():
    assert site.MEDIA_NAMES == tuple(
        f"polarsteps-{slot}.png" for slot in polarsteps_content.MEDIA_SLOTS)
    assert len(site.MEDIA_NAMES) == 4


def test_a_png_is_served_shown_at_its_size_and_indexable(any_client, monkeypatch):
    _on(monkeypatch, "MARKETING_SITE", "SITE_INDEXABLE")
    _png(site.MEDIA_DIR / "polarsteps-connect.png", (37, 23))
    url = "/site-media/polarsteps-connect.png"

    resp = any_client.get(url)
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.headers["cache-control"] == "no-cache"
    assert resp.content == (site.MEDIA_DIR / "polarsteps-connect.png").read_bytes()
    assert ROBOTS not in resp.headers
    assert any_client.head(url).status_code == 200
    assert url in site.indexable_paths()

    html = _page(any_client, GUIDE)
    alt = escape(polarsteps_content.MEDIA_SLOTS["connect"])
    assert (f'<img src="{url}" alt="{alt}" width="37" height="23"') in html
    assert html.count("<img") == 1


def test_media_is_not_indexable_without_marketing(spa_client, monkeypatch):
    _on(monkeypatch, "SITE_INDEXABLE")
    _png(site.MEDIA_DIR / "polarsteps-connect.png", (37, 23))
    assert "/site-media/polarsteps-connect.png" not in site.indexable_paths()
    resp = spa_client.get("/site-media/polarsteps-connect.png")
    assert resp.headers[ROBOTS] == NOINDEX


def test_a_listed_file_that_is_not_a_png_gets_no_image(plain_client, monkeypatch):
    _on(monkeypatch, "MARKETING_SITE")
    (site.MEDIA_DIR / "polarsteps-choose-trip.png").write_bytes(b"\xff\xd8not a png")
    # Route and indexable list follow existence only; no image is opened per request.
    assert plain_client.get("/site-media/polarsteps-choose-trip.png").status_code == 200
    assert "/site-media/polarsteps-choose-trip.png" in site.indexable_paths()
    assert site.media_size("polarsteps-choose-trip.png") is None
    assert "<img" not in _page(plain_client, GUIDE)


def test_a_jpeg_under_a_listed_name_gets_no_image(plain_client, monkeypatch):
    _on(monkeypatch, "MARKETING_SITE")
    Image.new("RGB", (10, 10)).save(site.MEDIA_DIR / "polarsteps-connect.png", format="JPEG")
    assert "<img" not in _page(plain_client, GUIDE)


def test_without_files_the_guide_has_no_image(plain_client, monkeypatch):
    _on(monkeypatch, "MARKETING_SITE")
    assert "<img" not in _page(plain_client, GUIDE)
    assert not any(p.startswith("/site-media/") for p in site.indexable_paths())


def test_media_path_only_answers_listed_names(monkeypatch):
    _png(site.MEDIA_DIR / "polarsteps-connect.png", (4, 4))
    (site.MEDIA_DIR / "other.png").write_bytes(b"x")
    assert site.media_path("polarsteps-connect.png") == site.MEDIA_DIR / "polarsteps-connect.png"
    for name in ("other.png", "../polarsteps-connect.png", "./polarsteps-connect.png",
                 "POLARSTEPS-CONNECT.PNG", "polarsteps-connect.png/", ""):
        assert site.media_path(name) is None, name


def test_the_media_directory_ships_in_the_repository():
    assert (_ROOT / "assets/site/.gitkeep").is_file()
    assert _REAL_MEDIA_DIR == _ROOT / "assets/site"


# ── the home page links both ─────────────────────────────────────────────────

def test_home_links_both_pages(plain_client, monkeypatch):
    _on(monkeypatch, "MARKETING_SITE")
    html = _page(plain_client, "/")
    assert f'<a href="{GUIDE}">' in html
    assert f'<a href="{COMPARISON}">' in html
