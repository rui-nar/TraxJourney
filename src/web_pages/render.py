"""Jinja-rendered pages served by the API itself (issue #584).

Same set-up as ``src.email.templates``: plain template files under
``templates/``, autoescaped because user-controlled strings (a display
name) land in the markup.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from src.billing import plans
from src.billing.entitlements import quotas_enforced
from src.brand import APP_NAME, REPO_URL
from src.web_pages import polarsteps_content, site
from src.web_pages.home_content import home_context

_env = Environment(
    loader=FileSystemLoader(Path(__file__).parent / "templates"),
    autoescape=lambda name: name is not None and name.endswith(".html.jinja2"),
)
_env.globals["app_name"] = APP_NAME
_env.globals["repo_url"] = REPO_URL

#: Longest display name the confirmation page shows before cutting it.
_NAME_MAX = 40


def render_strava_return_confirm(
    *, display_name: str, continue_url: str, cancel_url: str
) -> str:
    """Render the page that asks before an app connect returns to the app.

    ``display_name`` is the account owner's free choice, so it is untrusted:
    it is escaped, cut to 40 characters and shown only after the fixed
    warning (docs/plans/STRAVA_CONNECT_FOLLOWUPS_PLAN.md D1). An empty or blank
    name gets the neutral wording. ``cancel_url`` must be ``#cancelled``,
    the in-page anchor the template's ``:target`` rule names.
    """
    name = display_name if display_name.strip() else None
    if name is not None and len(name) > _NAME_MAX:
        name = name[:_NAME_MAX] + "…"
    return _env.get_template("strava_return_confirm.html.jinja2").render(
        name=name, continue_url=continue_url, cancel_url=cancel_url)


def render_home() -> str:
    """Render the marketing home page (issue #710)."""
    return _env.get_template("home.html.jinja2").render(
        origin=site.public_origin(), path="/",
        redirect_script=site.REDIRECT_SCRIPT, **home_context())


def _long_date(day: date) -> str:
    """``8 December 2026``: English whatever the process locale."""
    months = ("January", "February", "March", "April", "May", "June", "July",
              "August", "September", "October", "November", "December")
    return f"{day.day} {months[day.month - 1]} {day.year}"


def render_polarsteps_alternative() -> str:
    """Render the comparison with Polarsteps (issue #711)."""
    return _env.get_template("polarsteps_alternative.html.jinja2").render(
        origin=site.public_origin(), path="/polarsteps-alternative",
        polarsteps_does=polarsteps_content.POLARSTEPS_DOES,
        checked_on=polarsteps_content.CHECKED_ON.isoformat(),
        checked_on_text=_long_date(polarsteps_content.CHECKED_ON))


def render_polarsteps_import_guide() -> str:
    """Render the step-by-step Polarsteps import guide (issue #711).

    The limits come from the billing code, like the home page's plans, and
    are shown only where the server refuses past them (plan Decision 6). A
    screenshot slot gets an image only when its file is a readable PNG.
    """
    context = home_context()
    free = next((p for p in context["plans"] if p["id"] == plans.FREE), None)
    # features_for() opens with the trips, the storage and the days per trip,
    # worded from the limits, so the page cannot disagree with the server.
    free_limits = free["features"][:3] if free else []
    shots = {}
    for slot, alt in polarsteps_content.MEDIA_SLOTS.items():
        name = f"polarsteps-{slot}.png"
        size = site.media_size(name)
        if size is not None:
            shots[slot] = {"src": site.MEDIA_PREFIX + name, "alt": alt,
                           "width": size[0], "height": size[1]}
    return _env.get_template("polarsteps_import_guide.html.jinja2").render(
        origin=site.public_origin(), path="/import-from-polarsteps",
        limits=quotas_enforced(),
        free_name=free["name"] if free else "", free_limits=free_limits,
        shots=shots, **context)
