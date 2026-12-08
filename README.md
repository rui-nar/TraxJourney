# TraxJourney

> Build multi-sport GPS journey files from your Strava (and Polarsteps) activities — with connecting transport segments, memories, journals, statistics, sharing, and one-click GPX export.

A self-hostable web application. Authenticate with Google or email/password, connect Strava and/or Polarsteps, and assemble your trips from activities with flight/train/bus/boat connecting segments. Annotate days with memories (photos, text, likes & comments) and journals, view rich statistics, and share a read-only public link to social media.

Self-hosted via Docker · Flutter web/mobile frontend + FastAPI backend. The running version is exposed at `/api/version` and tagged on the published image (set from the git tag at build time — never hardcoded).

---

## Technology Stack

| Layer | Technology |
|---|---|
| Frontend | Flutter Web / Android / iOS |
| Backend | FastAPI · Python 3.11 |
| Database | SQLite via SQLModel / Alembic |
| Scheduling | APScheduler (daily DB backup at 02:00 UTC) |
| Auth | Google OAuth + local email/password · JWT (PyJWT) |
| Strava | OAuth 2.0 · per-user token storage in DB |
| Polarsteps | per-user token storage · trip/step import |
| Immich | per-user server URL + API key, proxied server-side · optional higher-quality photo source |
| Maps | flutter_map · Mapbox / Esri raster + vector tiles |
| Routing | OSM Overpass (rail/ferry/bus geometry) · HAFAS / digitraffic (train schedules) |
| Translation | Google Translate v2 (optional, memory translations) |
| Encryption | Optional zero-knowledge E2EE — device-key + recovery-key/security-Q&A model; `cryptography_plus` (XChaCha20-Poly1305) client-side; server stores only opaque ciphertext, never decrypts |

---

## Quick Start (Docker)

CI publishes the image to `ghcr.io/rui-nar/traxjourney`. Provide your own
`docker-compose.yml` (not committed — it carries host-specific volume paths and
env) referencing that image, or build locally from the bundled `Dockerfile`.

```bash
# 1. Create your config
mkdir -p config
cp config/config.example.json config/config.json
# Edit config.json — add your Strava + Google credentials

# 2. Run (with your docker-compose.yml present)
docker compose up -d
```

The API (and the bundled Flutter web build, when present) is served at `http://localhost:8000`.
Interactive API docs: `http://localhost:8000/docs` (Swagger) and `http://localhost:8000/scalar` (Scalar).

Database migrations run automatically on startup (`alembic upgrade head`).

---

## Development Setup

### Backend

Install CPython 3.14 ([python.org](https://www.python.org/downloads/), or the
Python install manager on Windows) and [uv](https://docs.astral.sh/uv/getting-started/installation/),
then:

```bash
uv sync
uv run python -m alembic upgrade head
uv run python -m uvicorn api.router:app --host 0.0.0.0 --port 8000 --reload --no-access-log
```

`uv sync` creates `.venv` from `pyproject.toml` and `uv.lock`, using the
installed 3.14 (`.python-version`) rather than downloading one. On Windows with
Smart App Control, run tools as `uv run python -m <tool>`: the `.exe` launchers
uv writes into `.venv\Scripts` are unsigned and get blocked. If uv says it is
older than the project's `required-version`, run `uv self update`.

Backend API available at `http://localhost:8000/api/...`.

### Flutter Frontend

```bash
cd flutter_client
flutter pub get
flutter run -d chrome --web-port 5500 \
  --dart-define=API_BASE_URL=http://localhost:8000 \
  --dart-define=MAPBOX_TOKEN=YOUR_MAPBOX_PUBLIC_TOKEN
```

Windows helper scripts: `dev-client.ps1` (Flutter client), `deploy.ps1` (build
+ push image + deploy to the VPS, then check the deploy took effect; host
settings in the gitignored `deploy.env`, see
[docs/DEPLOYMENT_VPS.md](docs/DEPLOYMENT_VPS.md)),
`bump_version_and_release.ps1` (tag a release).

### Android

```powershell
.\run-android.ps1            # build, install and run on an emulator
.\run-android.ps1 -Local     # ...against the dev server on this machine
```

Each release tag also builds a signed APK and attaches it to the GitHub
release. See [docs/ANDROID.md](docs/ANDROID.md).

---

## Configuration

`config/config.json`:
```json
{
  "strava": {
    "client_id": "YOUR_CLIENT_ID",
    "client_secret": "YOUR_CLIENT_SECRET",
    "redirect_uri": "http://localhost:8000/api/strava/callback"
  },
  "google": {
    "client_id": "YOUR_GOOGLE_CLIENT_ID"
  }
}
```

- Register a Strava application at <https://www.strava.com/settings/api>. Set the **Authorization Callback Domain** to your server's hostname.
- Register a Google OAuth app at <https://console.developers.google.com>. Add your origin to the allowed origins.
- Immich needs no server-side registration: each user pastes their own Immich server URL and an API key (Immich → Account Settings → API Keys) into the app's Settings screen. The backend proxies every Immich call — image bytes are streamed through and never persisted — so no CORS configuration is needed on the Immich side either.
- **Upgrade photos from Immich** (project menu) replaces a whole project's thumbnail-quality photos from one Immich album. The server scans the album, suggests a match for each photo, and only applies the ones you confirm. Needs Immich v5.9.0 or later.
  - The API key needs the permissions `album.read`, `asset.read`, `asset.view`, `asset.download` and `server.about`. With a key that lacks `asset.download`, or one that was revoked, the affected photos fail with a permission error; reconnect with a valid key.
  - Each original is limited to 25 MB; larger ones fail with "too large".
  - HEIC and HEIF originals are converted to JPEG on the server. JPEG is taken at Immich's full size; PNG and WebP are taken from the original as they are. RAW originals are not supported: those photos fail with "unsupported format" and are never downloaded.
  - Applying is a background job, so it needs the `worker-poster` service of `docker-compose.yml.example` started with the `photos` queue and its `HEIF_DECODE_MEMORY_MIB` entry. Without a worker, scans and applies answer 503. See [docs/DEPLOYMENT_VPS.md](docs/DEPLOYMENT_VPS.md).

### Environment variables

These are read by the backend at **runtime** (`os.getenv`) — a value passed to
`docker build` or `flutter build` does **not** reach the running server. Copy
[`.env.example`](.env.example) to `.env` and fill it in.

| Variable | Purpose |
|---|---|
| `JWT_SECRET` | **Required — the server will not start without it.** Signs every login token. Generate with `openssl rand -hex 32`, never reuse one between deployments, and note that changing it signs all users out |
| `CREDENTIALS_ENCRYPTION_KEY` | **Required — the server will not start without it.** Encrypts the Strava, Polarsteps and Immich credentials users connect, so the database and its backups never hold them in plain text. Generate with `openssl rand -hex 32` and keep it out of the database backups. If it is lost, users have to reconnect those services. `CREDENTIALS_ENCRYPTION_KEYS_RETIRED` (optional, comma-separated) lists previous keys during a rotation; `scripts/rotate_credentials_key.py --apply` re-encrypts under the current one |
| `DATABASE_URL` | SQLAlchemy URL for the DB (defaults to local `traxjourney.db`; the server refuses to start on that default next to an old `viewtripweb.db` until it is renamed) |
| `GOOGLE_TRANSLATE_API_KEY` | Enables memory translation endpoints (optional) |
| `GOOGLE_CLIENT_ID` | Google OAuth client id; takes priority over `config.json` (optional) |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_USERNAME` / `SMTP_PASSWORD` / `MAIL_FROM` | Transactional email via any provider's SMTP relay (optional — without `SMTP_HOST`, emails are not sent: only their recipient and subject are logged, so users cannot verify their email address or receive invites. `EMAIL_CONSOLE_SHOW_BODY=1` also logs the body, links included, for local debugging). `MAIL_FROM` must be on a domain verified with the provider, or mail is delivered to spam |
| `FRONTEND_ORIGIN` | Base URL for links in outgoing mail (invites, email verification) — must be where users actually reach the app |
| `APP_VERSION` | Running version; set automatically from the git tag at image build |
| `BILLING_ENABLED` / `STRIPE_*` / `FREE_MAX_*` / `TIER_N_MAX_*` | Tier plans and payments (optional — **unset means no billing at all: self-hosted instances are never metered**). See [docs/BILLING.md](docs/BILLING.md) |
| `MARKETING_SITE` / `SITE_INDEXABLE` | Public marketing site (optional — **unset on a self-hosted server**). A self-hosted server tells search engines not to index any page, and its `/robots.txt` forbids nothing. `SITE_INDEXABLE=1` makes its legal pages (`/privacy`, `/terms`) indexable; the app itself is never indexed. `MARKETING_SITE=1` also serves the hosted service's home page at `/`, and its two Polarsteps pages (`/polarsteps-alternative`, `/import-from-polarsteps`), which you will not want. See [docs/DEPLOYMENT_VPS.md](docs/DEPLOYMENT_VPS.md) |

**Local dev:** export the vars before launching (`export $(grep -v '^#' .env | xargs)`),
or use `dev.ps1` / `dev-server.ps1`, which inject them for you.

**Docker / NAS:** load them into the container at runtime via your
`docker-compose.yml` — either an `environment:` block or `env_file: .env` — then
`docker compose up -d` to recreate the container so it picks up the values
(a plain `restart` does not apply env changes). Do **not** bake secrets into the
image with a Dockerfile `ENV`; the published image is public.

### Flutter build-time defines (`--dart-define`)

| Define | Purpose |
|---|---|
| `API_BASE_URL` | Backend origin; empty = same-origin (production) |
| `MAPBOX_TOKEN` | Mapbox public token for map tiles |
| `APP_VERSION` | Version string shown in the app |

### Privacy policy and terms of service

The server serves [`legal/privacy.html`](legal/privacy.html) at `/privacy` and
[`legal/terms.html`](legal/terms.html) at `/terms`, as plain HTML that Google's
OAuth verification and the Play Console can fetch. The app links to them on the
sign-in, registration, landing and Settings screens, always on the server it is
connected to.

They describe the hosted service at traxjourney.com. **If you run your own
server, they are not your policy:** write your own and mount them over the
bundled ones (`./legal:/app/legal:ro` in `docker-compose.yml`).

Facts the code cannot know (who operates the service, contact address,
governing law, ...) are written as `{{PLACEHOLDER}}`.
`tests/test_legal_pages.py::test_legal_pages_have_no_unfilled_placeholders`
fails while any remain, and is meant to block a merge until they are filled in
and the pages reviewed.

---

## Features

- **Projects** — assemble trips from Strava/Polarsteps activities; reorder, sort chronologically, add flight/train/bus/boat connecting segments with real-world route geometry resolved from OSM/HAFAS.
- **Memories** — photo + text annotations per day, with likes, threaded comments, and optional translation. Photos imported at thumbnail quality (e.g. from Polarsteps) can be upgraded in place: pick a higher-quality original from your device, or connect a self-hosted [Immich](https://immich.app) library in Settings so the app can suggest matches by day, GPS, and visual similarity — every swap still requires your confirmation.
- **Journals** — private day notes with photos.
- **Encounters & Groups** — a per-project directory of people (and groups of people) you meet — name, social links, nationalities, residence city, avatar — and where/when you met them, shown inline on their day and as owner-only map pins. People, groups, and encounters are never included in shared views.
- **Statistics** — distance/elevation/time totals, per-mode and per-tag breakdowns, ride time-series charts.
- **Travel companions** — invite other accounts to a trip as viewer (read-only), editor (full content access), or co-owner (editor + rename/sharing/member management); each companion's journal stays private to them. Invite links are copyable or, once SMTP is configured, emailed directly. An emailed invite is addressed to that person: it shows in the owner's "waiting to accept" list, can be revoked on its own without affecting anyone else, and is offered to the recipient as an Accept/Decline prompt once they sign in with that (confirmed) address — including on an account they create afterwards.
- **Sharing** — read-only public links (with or without memories); social-media composer that posts a memory's photos, a trip map image, and a durable deep link via the OS share sheet / WhatsApp / Facebook.
- **Zero-knowledge encryption (optional)** — encrypt memory/journal text and activity GPS/name client-side so the server admin can't read it. Device-key based (passwordless daily use across trusted devices) with a recovery key or security-Q&A backstop. Sharing an encrypted memory uses a per-share content key embedded in the link's URL fragment, never sent to the server.
- **Export** — GPX, `.traxj` (JSON), or ZIP (`.traxj` + photos).
- **Backups** — automatic daily SQLite backup (30-day retention) with user-initiated restore from settings.

---

## API Reference

The **authoritative, always-current** reference is the interactive OpenAPI UI:

- Swagger UI — `/docs`
- Scalar — `/scalar`
- Raw schema — `/openapi.json`

Routes are grouped by tag (router prefix):

| Tag | Prefix | Covers |
|---|---|---|
| `auth` | `/api/auth` | login (`/token`), register, Google login, email verification, profile, change/delete account |
| `projects` | `/api/projects` | project CRUD, import/export, stats, day-meta, track style, item ordering, segments, share-token management, async route resolution (split across several route modules, one prefix) |
| `activities` | `/api/activities` | add/refresh/track-edit/split/delete Strava activities within a project |
| `geo` | `/api/geo` | full + low-res GeoJSON FeatureCollections for the map |
| `memories` | `/api/memories` | memory CRUD, photos, comments, likes, translations |
| `journal` | `/api/journal` | journal entry CRUD + photos |
| `members` | `/api/projects/{name}/members`, `/api/invites` | travel-companion invites (viewer/editor/co-owner), member list/removal, invite email, pending invites (list/revoke/accept/decline) |
| `encounters` | `/api/encounters` | people-you-met CRUD, tied to a day/place |
| `people` | `/api/people` | per-project people directory CRUD, avatars |
| `groups` | `/api/groups` | groups of people CRUD + membership |
| `encryption` | `/api/encryption` | E2EE enable/status, device register/approve, recovery |
| `share` | `/api/share` | public read-only project access, tiles, shared-memory comments/likes/translations |
| `strava` | `/api/strava` | OAuth connect/callback/status, activity browsing, project sync |
| `polarsteps` | `/api/polarsteps` | connect/disconnect, trip + step listing |
| `backup` | `/api/backup` | list + restore database backups |
| `admin` | `/api/admin` | admin dashboard endpoints (same app/port, gated by `is_admin`) |

---

## Project Structure

See [PROJECT_STRUCTURE.md](PROJECT_STRUCTURE.md) for the full directory layout.

---

## Licence

TraxJourney is free software, licensed under the
[GNU Affero General Public License v3.0](LICENSE).

You may run, study, change and share it. If you run a modified version as a
service that other people use over a network, the licence requires you to offer
those users the source code of your version. The app's Settings → About panel
and the `/privacy` and `/terms` pages link to this repository for that reason;
point them at your own repository if you change the code.

### Third-party notice

The published image decodes and converts HEIC photos with the libraries that
ship inside the [`pillow-heif`](https://pypi.org/project/pillow-heif/) 1.9.0
wheel. They are separate programs under their own licences; this is the offer
of their source. Each link is the exact upstream source of the version bundled
in that wheel.

| Library | Version | Licence | Source |
|---|---|---|---|
| libheif | 1.23.7 | LGPL-3.0 | <https://github.com/strukturag/libheif/tree/v1.23.7> |
| libde265 | 1.1.3 | LGPL-3.0 | <https://github.com/strukturag/libde265/tree/v1.1.3> |
| x265 | 4.3 | GPL-2.0-or-later | <https://github.com/Multicorewareinc/x265/tree/4.3> |
