"""The share page's link-preview tags — issue #712, U2.

``GET, HEAD /share/{token}`` answers, with a web build, the Flutter shell with
the trip's ``og:``/``twitter:`` tags and title in its head. What these pin:

* the tags say the trip's name and declared dates, and point at the image
  under the ``v`` the image route caches for long;
* a link without memories, an encrypted memory name, an unknown memory id or
  a memory of another trip never puts a memory's name in the page;
* user text is escaped, and a backslash in a name is only a character;
* an unknown token, a shell without its anchors or any failure while
  building the tags gives the unchanged shell with a 200 — never a 500;
* no visit, no index, no token in the log; no route without a web build.

Like tests/test_marketing_site.py, the router is reloaded with ``web_client``
reported present (or absent) at import time.
"""
from __future__ import annotations

import importlib
import json
import logging
import os
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, SQLModel, create_engine, select

import api.share as share_mod
import models.db as db_module
import src.share_preview as share_preview
from models.project_db import DBMemory, DBProject, DBProjectItem, DBShareVisit
from models.user import UserInfo
from src.web_pages import share_head

ORIGIN = "https://trax.example"
TOKEN = "tokPageFull8w"
TOKEN_NO_MEM = "tokPageNoMem5k"
TOKEN_ENC = "tokPageEncAcct2"
TOKEN_EMPTY = "tokPageEmpty9z"
TOKEN_OTHER = "tokPageOther4r"

MEM_PLAIN, MEM_ENC, MEM_OTHER = "mempublicplain", "mempublicenc", "mempublicother"
MEMORY_NAME = "Hidden lake by the cabin"
OTHER_MEMORY_NAME = "Somebody else's beach"
ENVELOPE = "v1.d3JhcHBlZA.Y2lwaGVy"
TRIP_NAME = "Alps 2026"

_DESC_LINE = '  <meta name="description" content="TraxJourney — Merge · Visualise · Export">\n'
_TITLE_LINE = "  <title>TraxJourney</title>\n"
_SHELL = (
    "<!DOCTYPE html>\n<html>\n<head>\n"
    '  <base href="/">\n'
    '  <meta charset="UTF-8">\n'
    + _DESC_LINE
    + "  <script>window.boot = 1;</script>\n"
    + _TITLE_LINE
    + '  <link rel="manifest" href="manifest.json">\n'
    "</head>\n<body>spa shell</body>\n</html>\n"
)


class _Head(HTMLParser):
    """The title and the meta tags of a page, as a browser would read them."""

    def __init__(self):
        super().__init__()
        self.title = None
        self.meta: dict = {}
        self.scripts = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self._in_title, self.title = True, ""
        elif tag == "script":
            self.scripts += 1
        elif tag == "meta":
            key = a.get("property") or a.get("name")
            if key:
                self.meta[key] = a.get("content")

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data


def _parse(text: str) -> _Head:
    p = _Head()
    p.feed(text)
    return p


def _reload_router(monkeypatch, present: bool):
    import api.router as router

    expected = os.path.normpath(
        os.path.join(os.path.dirname(router.__file__), "..", "web_client"))
    real_isdir = os.path.isdir

    def _isdir(path):
        if os.path.normpath(str(path)) == expected:
            return present
        return real_isdir(path)

    monkeypatch.setattr(os.path, "isdir", _isdir)
    importlib.reload(router)
    monkeypatch.setattr(os.path, "isdir", real_isdir)
    return router


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("MARKETING_SITE", raising=False)
    monkeypatch.delenv("SITE_INDEXABLE", raising=False)
    monkeypatch.setenv("FRONTEND_ORIGIN", ORIGIN)

    # File-backed: TestClient runs sync handlers in worker threads.
    engine = create_engine(f"sqlite:///{(tmp_path / 'page.db').as_posix()}",
                           connect_args={"check_same_thread": False})
    monkeypatch.setattr(db_module, "engine", engine)
    SQLModel.metadata.create_all(engine)
    for attr in ("_project_cache", "_project_meta_cache", "_details_cache", "_meta_cache"):
        monkeypatch.setattr(share_mod, attr, share_mod._TTLCache(ttl=60.0))
    monkeypatch.setattr(share_mod, "_invalidated", {})
    monkeypatch.setattr(share_preview, "_cards", share_preview.OrderedDict())
    monkeypatch.setattr(share_preview, "_memo", share_preview.OrderedDict())
    monkeypatch.setattr(share_preview, "_card_locks", {})

    with Session(engine) as sess:
        owner = UserInfo(display_name="Owner", email="owner@e.com")
        enc_owner = UserInfo(display_name="Secret", email="enc@e.com", encryption_enabled=True)
        sess.add(owner); sess.add(enc_owner); sess.commit()
        sess.refresh(owner); sess.refresh(enc_owner)

        def trip(user, name, token, start="2026-03-03", end="2026-03-18", no_mem=None):
            row = DBProject(user_info_id=user.id, name=name, share_token=token,
                            share_token_no_memories=no_mem, trip_start=start, trip_end=end)
            sess.add(row); sess.commit(); sess.refresh(row)
            return row.id

        def memory(pid, public_id, name, position):
            mem = DBMemory(project_id=pid, public_id=public_id, name=name, date="2026-03-04",
                           photos_json=json.dumps(["photo-uuid-1"]),
                           geo_mode="custom", lat=46.2, lon=7.3,
                           enc_version=1 if name == ENVELOPE else 0)
            sess.add(mem); sess.commit(); sess.refresh(mem)
            sess.add(DBProjectItem(project_id=pid, position=position,
                                   item_type="memory", memory_id=mem.id))
            sess.commit()

        pid = trip(owner, TRIP_NAME, TOKEN, no_mem=TOKEN_NO_MEM)
        memory(pid, MEM_PLAIN, MEMORY_NAME, 0)
        memory(pid, MEM_ENC, ENVELOPE, 1)
        other = trip(owner, "Coast 2025", TOKEN_OTHER)
        memory(other, MEM_OTHER, OTHER_MEMORY_NAME, 0)
        trip(owner, "", TOKEN_EMPTY)
        trip(enc_owner, "Iceland ❄️", TOKEN_ENC, start="2026-07-01", end="2026-07-14")

    (tmp_path / "web").mkdir()
    index = tmp_path / "web" / "index.html"
    index.write_text(_SHELL, encoding="utf-8", newline="")

    router = _reload_router(monkeypatch, True)
    monkeypatch.setattr(router, "_web_dir", str(tmp_path / "web"))

    class Env:
        pass

    e = Env()
    e.router, e.engine, e.pid, e.index = router, engine, pid, index
    e.client = TestClient(router.app)
    try:
        yield e
    finally:
        monkeypatch.undo()
        importlib.reload(router)


def _page(env, token=TOKEN, **params):
    resp = env.client.get(f"/share/{token}", params=params)
    assert resp.status_code == 200, resp.text
    return resp


def _edit(env, pid=None, **values):
    """Change the stored trip and evict its share caches, as an edit does."""
    with Session(env.engine) as sess:
        row = sess.get(DBProject, pid or env.pid)
        for k, v in values.items():
            setattr(row, k, v)
        sess.add(row); sess.commit()
        tokens = [row.share_token, row.share_token_no_memories]
    for token in tokens:
        if token:
            share_mod.invalidate_share_cache(token)


def _unchanged(env, resp):
    assert resp.status_code == 200
    assert resp.content == env.index.read_bytes()
    assert resp.headers["cache-control"] == "no-cache"


def _strip_tags(text: str) -> str:
    """The page with the inserted tags removed and the title and description
    put back as the file has them."""
    text = re.sub(r'<meta (property="og:[^"]+"|name="twitter:[^"]+") content="[^"]*">\n', "", text)
    text = re.sub(r"<title>[^<]*</title>", _TITLE_LINE.strip(), text, count=1)
    return re.sub(r'<meta name="description" content="[^"]*">', _DESC_LINE.strip(), text, count=1)


# ── A plain share ────────────────────────────────────────────────────────────

def test_plain_share_has_the_trips_tags(env):
    resp = _page(env)
    assert resp.headers["content-type"].startswith("text/html")
    head = _parse(resp.text)
    assert head.title == TRIP_NAME
    assert head.meta["og:title"] == TRIP_NAME
    assert head.meta["twitter:title"] == TRIP_NAME
    assert head.meta["og:description"] == "3 Mar 2026 – 18 Mar 2026 · shared on TraxJourney"
    assert head.meta["description"] == head.meta["og:description"]
    assert head.meta["og:url"] == f"{ORIGIN}/share/{TOKEN}"
    assert head.meta["og:type"] == "website"
    assert head.meta["og:site_name"] == "TraxJourney"
    image = urlsplit(head.meta["og:image"])
    assert f"{image.scheme}://{image.netloc}" == ORIGIN
    assert image.path == f"/api/share/{TOKEN}/preview.png"
    assert re.fullmatch(r"v=[0-9a-f]{12}", image.query)
    assert head.meta["og:image:width"] == "1200"
    assert head.meta["og:image:height"] == "630"
    assert head.meta["twitter:card"] == "summary_large_image"
    # Everything else is the file's, byte for byte.
    assert _strip_tags(resp.text) == _SHELL


def _version(env, token=TOKEN, **params) -> str:
    return urlsplit(_parse(_page(env, token, **params).text).meta["og:image"]).query


def test_v_changes_on_a_rename_and_when_lock_version_advances(env):
    first = _version(env)
    assert _version(env) == first
    _edit(env, name="Alps 2026 (winter)")
    renamed = _version(env)
    assert renamed != first
    with Session(env.engine) as sess:
        lock = sess.get(DBProject, env.pid).lock_version
    _edit(env, lock_version=lock + 1)
    assert _version(env) not in (first, renamed)


# ── ?memory= ─────────────────────────────────────────────────────────────────

def test_no_memories_link_never_shows_a_memory(env):
    resp = _page(env, TOKEN_NO_MEM, memory=MEM_PLAIN)
    head = _parse(resp.text)
    assert head.title == TRIP_NAME
    assert head.meta["og:title"] == TRIP_NAME
    assert head.meta["og:url"] == f"{ORIGIN}/share/{TOKEN_NO_MEM}"
    assert MEMORY_NAME not in resp.text
    assert "Hidden lake" not in resp.text


def test_with_memories_link_to_a_plain_memory_carries_its_name(env):
    head = _parse(_page(env, memory=MEM_PLAIN).text)
    assert head.title == f"{MEMORY_NAME} · {TRIP_NAME}"
    assert head.meta["og:title"] == head.title
    assert head.meta["twitter:title"] == head.title
    assert head.meta["og:url"] == f"{ORIGIN}/share/{TOKEN}?memory={MEM_PLAIN}"


@pytest.mark.parametrize("memory", [MEM_ENC, "no-such-memory", MEM_OTHER])
def test_with_memories_link_falls_back_to_the_trip(env, memory):
    resp = _page(env, memory=memory)
    head = _parse(resp.text)
    assert head.title == TRIP_NAME
    assert head.meta["og:title"] == TRIP_NAME
    assert head.meta["og:url"] == f"{ORIGIN}/share/{TOKEN}"
    assert ENVELOPE not in resp.text
    assert OTHER_MEMORY_NAME not in resp.text


def test_encrypted_accounts_trip_has_tags_from_its_name_and_dates(env):
    head = _parse(_page(env, TOKEN_ENC).text)
    assert head.title == "Iceland ❄️"
    assert head.meta["og:title"] == "Iceland ❄️"
    assert head.meta["og:description"] == "1 Jul 2026 – 14 Jul 2026 · shared on TraxJourney"
    assert urlsplit(head.meta["og:image"]).path == f"/api/share/{TOKEN_ENC}/preview.png"


def test_an_empty_name_has_the_fallback_title(env):
    head = _parse(_page(env, TOKEN_EMPTY).text)
    assert head.title == "A trip on TraxJourney"
    assert head.meta["og:title"] == "A trip on TraxJourney"


# ── Unknown token, broken shell, failures ────────────────────────────────────

def test_unknown_token_is_the_unchanged_shell(env):
    _unchanged(env, env.client.get("/share/no-such-token"))


def test_a_trailing_path_falls_to_the_catch_all(env):
    _unchanged(env, env.client.get(f"/share/{TOKEN}/x"))


def test_a_shell_without_head_close_is_served_unchanged(env, caplog):
    env.index.write_text(_SHELL.replace("</head>", ""), encoding="utf-8", newline="")
    with caplog.at_level(logging.WARNING, logger="api.router"):
        _unchanged(env, env.client.get(f"/share/{TOKEN}"))
        _unchanged(env, env.client.get(f"/share/{TOKEN}"))
    warnings = [r for r in caplog.records if r.name == "api.router"]
    assert len(warnings) == 1  # once per process
    assert TOKEN not in warnings[0].getMessage()


def test_a_shell_without_title_is_served_unchanged(env):
    env.index.write_text(_SHELL.replace(_TITLE_LINE, ""), encoding="utf-8", newline="")
    _unchanged(env, env.client.get(f"/share/{TOKEN}"))


def test_the_shell_is_read_again_when_the_file_changes(env):
    assert "spa shell" in _page(env).text
    env.index.write_text(_SHELL.replace("spa shell", "new build"), encoding="utf-8", newline="")
    st = os.stat(env.index)
    os.utime(env.index, ns=(st.st_atime_ns, st.st_mtime_ns + 10_000_000_000))
    text = _page(env).text
    assert "new build" in text and "spa shell" not in text


@pytest.mark.parametrize("target", ["build_tags", "inject"])
def test_a_failure_while_building_the_tags_is_the_unchanged_shell(env, monkeypatch, caplog, target):
    def boom(*_a, **_k):
        raise RuntimeError(f"broken for {TOKEN}")

    monkeypatch.setattr(share_head, target, boom)
    with caplog.at_level(logging.WARNING, logger="api.router"):
        _unchanged(env, env.client.get(f"/share/{TOKEN}"))
    warnings = [r for r in caplog.records if r.name == "api.router"]
    assert len(warnings) == 1
    assert TOKEN not in f"{warnings[0].getMessage()} {warnings[0].exc_text or ''}"


def test_a_failing_lookup_is_the_unchanged_shell(env, monkeypatch):
    def boom(_token):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(share_mod, "_get_meta_project_and_type", boom)
    _unchanged(env, env.client.get(f"/share/{TOKEN}"))


def test_the_handler_uses_the_light_lookup(env, monkeypatch):
    calls = {"light": 0}
    real_light = share_mod._get_meta_project_and_type

    def heavy(_token):
        raise AssertionError("the heavy lookup was called")

    def light(token):
        calls["light"] += 1
        return real_light(token)

    monkeypatch.setattr(share_mod, "_get_project_and_type", heavy)
    monkeypatch.setattr(share_mod, "_get_meta_project_and_type", light)
    assert _parse(_page(env).text).title == TRIP_NAME
    assert calls["light"] == 1


# ── Escaping ─────────────────────────────────────────────────────────────────

XSS = '"><script>alert(1)</script>'


def test_a_hostile_trip_name_and_memory_name_are_escaped(env):
    _edit(env, name=XSS)
    with Session(env.engine) as sess:
        mem = sess.exec(select(DBMemory).where(DBMemory.public_id == MEM_PLAIN)).one()
        mem.name = XSS
        sess.add(mem); sess.commit()
    share_mod.invalidate_share_cache(TOKEN)

    for params, title in (({}, XSS), ({"memory": MEM_PLAIN}, f"{XSS} · {XSS}")):
        text = _page(env, **params).text
        assert "<script>alert(1)</script>" not in text
        head = _parse(text)
        assert head.scripts == _parse(_SHELL).scripts  # only the shell's own
        assert head.title == title
        assert head.meta["og:title"] == title
        assert head.meta["twitter:title"] == title


def test_a_backslash_name_is_kept_character_for_character(env):
    name = r"Alps \d1 \1 \g<0>"
    _edit(env, name=name)
    head = _parse(_page(env).text)
    assert head.title == name
    assert head.meta["og:title"] == name


def test_a_hostile_token_in_a_url_is_quoted():
    class P:
        name, trip_start, trip_end, lock_version, memories = "T", None, None, 0, []

    head = share_head.build_tags(P(), 'a"b<c>&d e', "full", None, ORIGIN)
    assert head.url == f"{ORIGIN}/share/a%22b%3Cc%3E%26d%20e"
    assert head.image.startswith(f"{ORIGIN}/api/share/a%22b%3Cc%3E%26d%20e/preview.png?v=")


# ── Dates ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("start, end, description", [
    ("2026-03-03", None, "From 3 Mar 2026 · shared on TraxJourney"),
    (None, None, "A trip shared on TraxJourney"),
    ("next spring", "2026-03-18", "A trip shared on TraxJourney"),
])
def test_the_description_follows_the_declared_dates(env, start, end, description):
    _edit(env, trip_start=start, trip_end=end)
    head = _parse(_page(env).text)
    assert head.meta["og:description"] == description
    assert head.meta["description"] == description


# ── The image the page points at ─────────────────────────────────────────────

@pytest.mark.parametrize("token, params", [
    (TOKEN, {}),
    (TOKEN, {"memory": MEM_PLAIN}),
    (TOKEN_EMPTY, {}),
])
def test_the_image_address_is_answered_with_long_caching(env, token, params):
    head = _parse(_page(env, token, **params).text)
    if params:
        assert MEMORY_NAME in head.meta["og:title"]
    image = urlsplit(head.meta["og:image"])
    resp = env.client.get(f"{image.path}?{image.query}")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.headers["cache-control"] == "public, max-age=3600"


# ── Headers, visits, logs ────────────────────────────────────────────────────

def test_head_no_cache_and_noindex_with_both_settings_on(env, monkeypatch):
    monkeypatch.setenv("MARKETING_SITE", "1")
    monkeypatch.setenv("SITE_INDEXABLE", "1")
    resp = env.client.head(f"/share/{TOKEN}")
    assert resp.status_code == 200
    get = env.client.get(f"/share/{TOKEN}")
    for r in (resp, get):
        assert r.headers["cache-control"] == "no-cache"
        assert r.headers["x-robots-tag"] == "noindex, nofollow"


def test_no_share_visit_is_written(env):
    _page(env, aid="anon-1")
    _page(env, memory=MEM_PLAIN, aid="anon-1")
    with Session(env.engine) as sess:
        assert sess.exec(select(DBShareVisit)).all() == []


def test_the_access_log_line_does_not_carry_the_token(env, caplog):
    with caplog.at_level(logging.DEBUG):
        _page(env, memory=MEM_PLAIN)
        env.client.get("/share/no-such-token")
    lines = [f"{r.name} {r.getMessage()} {r.exc_text or ''}" for r in caplog.records
             if not r.name.startswith(("httpx", "httpcore"))]
    assert any(r.name == "api.middleware" and "/share/{token}" in r.getMessage()
               for r in caplog.records), lines
    assert not any(TOKEN in line or "no-such-token" in line for line in lines)


def test_without_a_web_build_the_page_is_404(env, monkeypatch):
    router = _reload_router(monkeypatch, False)
    assert TestClient(router.app).get(f"/share/{TOKEN}").status_code == 404
