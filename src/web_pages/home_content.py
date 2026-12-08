"""What the marketing home page shows that the server decides (issue #710).

The page may not promise a price or a trial the server does not give
(docs/plans/CRAWLABLE_HOME_PLAN.md D10), so both are read here, at render
time, from the same sources the billing code uses. Everything else on the page
is fixed copy in ``templates/home.html.jinja2``.
"""
from __future__ import annotations

from src.billing import grants, plans
from src.billing.entitlements import billing_enabled


def home_context() -> dict:
    """``plans`` and ``trial`` for the home page.

    With billing off there are no plans and no trial: a self-hosted server
    sells nothing and ``grants.start_trial`` grants nothing.
    """
    if not billing_enabled():
        return {"plans": [], "trial": None}
    catalogue = [
        {"id": p["id"], "name": p["name"], "price_label": p["price_label"],
         "features": p["features"]}
        for p in plans.catalogue()
    ]
    config = grants.trial_config()
    trial = None
    if config is not None:
        plan, days = config
        trial = {"plan_name": plans.plan_name(plan), "days": days}
    return {"plans": catalogue, "trial": trial}
