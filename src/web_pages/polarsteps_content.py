"""What the Polarsteps pages say about Polarsteps, and their screenshot slots (#711).

Every statement the site makes about another product lives here, as data, with
the page of Polarsteps' own that says it and the date it was checked
(docs/plans/POLARSTEPS_PAGES_PLAN.md, Decision 3). The templates add nothing
to it. When the sources are read again, move :data:`CHECKED_ON` with them.
"""
from __future__ import annotations

from datetime import date

#: When :data:`POLARSTEPS_DOES` was last checked against its sources.
CHECKED_ON = date(2026, 12, 8)

_APP_STORE = "https://apps.apple.com/app/polarsteps/id947925763"

#: "What Polarsteps does that TraxJourney does not": ``(statement, source_url)``.
#: Only what Polarsteps advertises itself, never what it lacks.
POLARSTEPS_DOES: list[tuple[str, str]] = [
    ("It records your route automatically from your phone.", _APP_STORE),
    ("It sells a printed Travel Book made from a trip.", _APP_STORE),
    ("Trips can be shared with followers inside its app.",
     "https://polarsteps.com/legal/privacy"),
]

#: The import guide's screenshot slots and their alt text. A slot is shown
#: only when ``assets/site/polarsteps-<slot>.png`` exists (Decision 7).
MEDIA_SLOTS: dict[str, str] = {
    "connect": "The Polarsteps section of Settings, with the remember_token "
               "field and the Connect Polarsteps button.",
    "open-import": "A trip's toolbar, with the Import steps from Polarsteps button.",
    "choose-trip": "The import screen listing the Polarsteps trips to choose from.",
    "choose-steps": "The steps of a Polarsteps trip, selected, above the Import button.",
}
