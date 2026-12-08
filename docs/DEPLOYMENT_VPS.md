# VPS Deployment (traxjourney.com)

Runbook for the OVH VPS, which now hosts **both** environments and has fully
replaced the Synology NAS:

- **production** — `traxjourney.com`, `/opt/traxjourney/`, image `:latest`
- **validation** — `val.traxjourney.com`, `/opt/traxjourney-val/`, image `:validation`

A host still laid out under the app's old name (`/opt/viewtrip`, service
`viewtripweb`, `viewtripweb.db`) is moved to these names with
`docs/plans/RENAME_TRAXJOURNEY_RUNBOOK.md` (issue #151).

Validation moved off the NAS because its firewall could not be opened up enough
to serve the environment. Nothing about TraxJourney forced the move, so there is
no application-level workaround to look for — the NAS is simply no longer a
deployment target, and `deploy.ps1` no longer has a code path that reaches it.

## Infrastructure

| Item | Value |
|------|-------|
| Domain | traxjourney.com (+ www, redirected to apex), val.traxjourney.com |
| Provider | OVH, VPS-1 2027 range |
| Specs | 2 vCore, 4 GB RAM, 40 GB NVMe SSD, Strasbourg (FR) datacenter |
| Image | Debian 12 - Docker (Docker preinstalled) |
| SSH user | `<deploy-user>`: a personal account created at setup (§1), in the `docker` group; the same one in `deploy.env` and the webhook unit |
| Prod directory | `/opt/traxjourney/` (`db/`, `config/`, `data/`, `docker-compose.yml`, `.env`) |
| Val directory | `/opt/traxjourney-val/` (same layout, own `.env`, own data) |
| Reverse proxy | Caddy (automatic Let's Encrypt TLS) |

## 1. VPS hardening

### The deploy user

Deploys don't log in as the image's default account. They use a personal
account, written `<deploy-user>` here. `deploy.ps1` connects as it
(`DEPLOY_USER` in `deploy.env`), the validation webhook runs as it (`User=` in
the installed unit, filled in by §8 step 5), and it holds the GHCR login both of them pull
with. What it needs:

- **`docker` group.** `deploy.ps1` and the webhook only run `docker compose`
  and `docker inspect` in `/opt/traxjourney` and `/opt/traxjourney-val`. They
  never use `sudo`. Membership is root-equivalent, since anyone who can talk to
  the Docker socket can mount `/`, so treat this key like a root key.
- **An SSH key, and only a key.** Generate a dedicated key on the dev
  machine and give it a passphrase: `deploy.ps1` asks for it once per deploy.
- **`sudo`, for setup only.** The one-time steps in this runbook (packages,
  Caddy, the webhook unit in §8, `chown` of the app directories) need root.
  Keep sudo password-protected rather than `NOPASSWD`, so a stolen key alone
  does not also give passwordless root through sudo. (The `docker` group
  already amounts to root, so this is hygiene, not containment.)
- **Ownership of the app directories**, so `docker compose` can read the
  compose files and `.env` and the bind mounts stay writable:
  `sudo chown -R <deploy-user>:<deploy-user> /opt/traxjourney /opt/traxjourney-val`.

Created from the image's default sudo account, before key-only login is
enforced:

```bash
sudo adduser <deploy-user>                  # sets the password sudo asks for
sudo usermod -aG docker,sudo <deploy-user>
sudo install -d -m 700 -o <deploy-user> -g <deploy-user> /home/<deploy-user>/.ssh
sudo install -m 600 -o <deploy-user> -g <deploy-user> /dev/null /home/<deploy-user>/.ssh/authorized_keys
# then append the public key (traxjourney_vps.pub) to that authorized_keys
```

On the dev machine (PowerShell; Windows has no `ssh-copy-id`). This logs in
with the provider's default account, which on the OVH image has `sudo`, to
write the key into the new user's `authorized_keys`:

```powershell
ssh-keygen -t ed25519 -C traxjourney-deploy -f $HOME\.ssh\traxjourney_vps
$key = (Get-Content $HOME\.ssh\traxjourney_vps.pub -Raw).Trim().Replace("'", "'\''")
ssh <default-user>@<vps-host> "echo '$key' | sudo tee -a /home/<deploy-user>/.ssh/authorized_keys >/dev/null"
ssh -i $HOME\.ssh\traxjourney_vps <deploy-user>@<vps-host> "id; docker ps"   # groups include docker
```

The key travels inside the remote command, not through a pipe: PowerShell
ends every line it pipes to `ssh` with CRLF, and that carriage return would
land in `authorized_keys`, where it can break the entry. Keep `-C`: it
replaces ssh-keygen's default comment, your `USERNAME@COMPUTERNAME`, with plain
ASCII. For an existing key the `Replace` stops a `'` in the comment (an account
named O'Brien) from ending the remote `echo '...'` early, so the copy survives
apostrophes and shell characters in the comment. The key itself is never
altered, but under Windows PowerShell 5.1 the comment can be: a `"` is dropped
and non-ASCII characters are garbled.

Then log in as `<deploy-user>` and run `docker login ghcr.io` there with the
read-only token (below). The login lands in that user's `~/.docker/config.json`,
which is where both `deploy.ps1`'s pull and the webhook's read it from. Once the
new login works from a fresh terminal, the default account is no longer needed
for anything.

### SSH, firewall, registry

- SSH key auth only: the key from above in `<deploy-user>`'s
  `~/.ssh/authorized_keys`, then in `/etc/ssh/sshd_config`:
  - `PermitRootLogin no` (already default on the OVH image)
  - `PasswordAuthentication no`
  - `systemctl restart sshd` — **always verify the key login works from a
    fresh terminal before this step**, to avoid a lockout.
- Firewall: `ufw` (not raw `iptables` — Debian doesn't ship ufw by default,
  `apt install ufw` first). Rules: allow OpenSSH, 80/tcp, 443/tcp, then
  `ufw enable`.
- GHCR auth: logged in with a **read-only** PAT (`read:packages` scope only),
  not the push token used by `deploy.ps1` locally — limits blast radius if
  the VPS is ever compromised.

**Gotcha:** Docker manipulates `iptables` directly when a container port is
published (`ports:` in compose), and can bypass ufw's rules entirely. Fix:
bind published ports to loopback only, e.g. `"127.0.0.1:8000:8000"`, so the
port is reachable from Caddy on the same host but never exposed publicly
regardless of firewall state.

## 2. Caddy reverse proxy

Installed from Caddy's official apt repo. `/etc/caddy/Caddyfile`:

```
traxjourney.com {
    reverse_proxy 127.0.0.1:8000
}

www.traxjourney.com {
    redir https://traxjourney.com{uri} permanent
}

val.traxjourney.com {
    reverse_proxy 127.0.0.1:8001
}
```

Each hostname gets its own certificate automatically. No `tls` directive is
needed, and WebSocket upgrades pass through without extra configuration.

**Gotcha:** the Caddy Debian package ships a default `:80 { root * ...;
file_server }` block in the Caddyfile. This block has no hostname, so it
matches *any* host on port 80 and will intercept requests meant for your
domain block — including the ACME challenge for a newly added subdomain.
Delete it, don't just append your own block alongside it.

**DNS before reload.** A new hostname needs its A record live *before* the
first request, or the HTTP-01 challenge fails and Caddy backs off with a retry
timer. `dig` is not installed on the OVH Debian image (it is in `dnsutils`);
`getent hosts val.traxjourney.com` answers the same question with nothing to
install. If that comes back empty but the record is definitely published,
query a public resolver directly — `getent` goes through the local resolver
and can serve a stale negative answer:

```bash
curl -s "https://dns.google/resolve?name=val.traxjourney.com&type=A"
```

`caddy validate --config /etc/caddy/Caddyfile && systemctl reload caddy` after
any edit. Cert issuance is automatic on first request, provided DNS already
resolves and 80/443 are open.

**Keep-alive: Caddy must be the side that closes idle upstream connections.**
Caddy pools its connections to uvicorn and keeps an idle one for 2 minutes by
default (`transport http { keepalive }`). `entrypoint.sh` therefore runs uvicorn
with `--timeout-keep-alive 300`; its 5 s default made uvicorn close first, and a
request that Caddy sent on a pooled connection at that same instant failed
with a 502 (`journalctl -u caddy`: `"msg":"EOF"` or `read: connection reset by
peer`, on POST/PUT/DELETE — Go's HTTP client retries GETs by itself). If you
ever set `keepalive` explicitly in the Caddyfile, keep it below uvicorn's value;
`tests/test_entrypoint_keepalive.py` pins the entrypoint side, and
`docs/repro/keepalive_502/` reproduces the race (issue #400).

## 3. App deployment

`/opt/traxjourney/docker-compose.yml` mirrors the NAS prod compose
(`/volume2/docker/viewtrip/docker-compose.yml`), with five differences:

- Port bound to loopback (`127.0.0.1:8000:8000`) instead of `7777:8000`.
- `FORWARDED_ALLOW_IPS=127.0.0.1,172.16.0.0/12` in `.env` (issue #443).
  Caddy's connection reaches the container through that published port, so
  from inside it comes from the compose network's gateway (a `172.x.x.1`
  address out of Docker's default pools — `docker network inspect
  traxjourney_default` shows the subnet), not `127.0.0.1`; without this the
  access log records the gateway's `/24` for every request instead of the
  client's. A list, not `*`: with a list uvicorn walks `X-Forwarded-For`
  from the right past the trusted proxies and takes the first address it
  doesn't trust, so a client can never pick what gets logged; `*` takes the
  leftmost entry, which is only safe while Caddy keeps discarding
  client-sent `X-Forwarded-For` (its default, with no `trusted_proxies`).
  Same line in val's `.env`.
- `FRONTEND_ORIGIN` / `STRAVA_REDIRECT_URI` point at `traxjourney.com`.
- `JWT_SECRET` freshly generated (`openssl rand -hex 32`) — not reused from
  the NAS, no reason to carry an old session-signing key to a new host.
- `CREDENTIALS_ENCRYPTION_KEY` (`openssl rand -hex 32`), required: the
  Strava, Polarsteps and Immich credentials in the database are encrypted with
  it. Unlike `JWT_SECRET` it must move with the database — a host that gets
  the database without this key cannot read them, and users have to reconnect
  those services. Keep a copy outside the database backups.

All other env values (Mapbox, Google client ID/Translate key, Strava
client ID/secret) are unchanged from NAS prod.

**Before going live** (done for prod, and the same applies to any new
hostname — see §5): add the `https://traxjourney.com/...` equivalents to
Google OAuth console's authorized redirect URIs and Strava's app
"Authorization Callback Domain". Login and Strava sync fail on a domain that
is not registered there.

### Marketing pages and search indexing (issue #710)

Two switches in `.env`, both off by default (`.env.example` documents them).
Accepted values for either: `1`, `true`, `yes` or `on`; anything else, or
unset, is off.

| Setting | Production | Validation | Self-hosted default |
|---|---|---|---|
| `MARKETING_SITE` | `1` | `1` | unset |
| `SITE_INDEXABLE` | `1` | unset | unset |

- `MARKETING_SITE=1` serves the HTML home page at `/` and two more pages,
  `/polarsteps-alternative` (a comparison with Polarsteps) and
  `/import-from-polarsteps` (a step-by-step guide to the Polarsteps import).
  Without it `/` is the app, as it always was, and the two other paths answer
  what any unknown path does: the app's web page, or 404 on a server with no
  web build. See "The Polarsteps pages" below.
- `SITE_INDEXABLE=1` lets search engines index the host. Only the three pages
  above (with `MARKETING_SITE`), `/privacy`, `/terms`, the two images the home
  page shows (`/favicon.png`, `/icons/Icon-512.png`) and the screenshots that
  exist (with `MARKETING_SITE`, see below) are indexable. Every other
  response, the app included, carries `X-Robots-Tag: noindex, nofollow`: one
  middleware sets it on everything outside that list.
- `/sitemap.xml` exists only when both are set; otherwise it answers 404. Its
  URLs are built from `FRONTEND_ORIGIN`, so that must be the public origin
  (`https://traxjourney.com` on production).
- The link previews of `/share/...` pages (the title, description and picture
  a chat app shows) build their addresses from `FRONTEND_ORIGIN` too. If it is
  unset or wrong, a pasted link shows no picture.
- `/robots.txt` forbids nothing on every server (`Disallow:` is empty) and
  names the sitemap only when one is served. This is deliberate: a crawler
  that is forbidden to fetch a URL never reads its `noindex`, so a linked
  `/share/...` address could still reach results.
- `SITE_INDEXABLE=1` without `MARKETING_SITE=1` logs a WARNING at startup
  (`SITE_INDEXABLE is set without MARKETING_SITE: only the legal pages are
  indexable and no sitemap is served`). On production that means a missing
  line in `.env`; check `docker compose logs traxjourney | grep SITE_INDEXABLE`.
- A signed-in visitor opening `/` is sent to `/start` by a small script and
  from there into the app, on the trip they last opened. A signed-out visitor
  and a browser without JavaScript see the page.

A change to either value needs `docker compose up -d` to recreate the
container; a plain `restart` does not apply `.env` changes.

**Checking production** (expect no `X-Robots-Tag` on the first two, and the
sitemap line in robots.txt):

```bash
curl -sI https://traxjourney.com/ | grep -i -e '^HTTP' -e x-robots-tag
curl -sI https://traxjourney.com/privacy | grep -i x-robots-tag
curl -s  https://traxjourney.com/ | grep -i -e '<title>' -e 'name="description"'
curl -s  https://traxjourney.com/robots.txt
curl -s  https://traxjourney.com/sitemap.xml
curl -sI https://traxjourney.com/login | grep -i x-robots-tag   # noindex, nofollow
```

`/robots.txt` reads `User-agent: *`, `Disallow:` and
`Sitemap: https://traxjourney.com/sitemap.xml`; the sitemap lists `/`,
`/polarsteps-alternative`, `/import-from-polarsteps`, `/privacy` and `/terms`.
The two Polarsteps pages answer without an `X-Robots-Tag` too:

```bash
curl -sI https://traxjourney.com/polarsteps-alternative | grep -i -e '^HTTP' -e x-robots-tag
curl -sI https://traxjourney.com/import-from-polarsteps | grep -i -e '^HTTP' -e x-robots-tag
```

**Checking validation** (the same page, but every response says noindex and
there is no sitemap):

```bash
curl -sI https://val.traxjourney.com/ | grep -i x-robots-tag   # noindex, nofollow
curl -sI https://val.traxjourney.com/privacy | grep -i x-robots-tag   # noindex, nofollow
curl -s  https://val.traxjourney.com/robots.txt   # no Sitemap line
curl -sI https://val.traxjourney.com/sitemap.xml | head -1   # 404
```

**A self-hosted server** sets neither: `/` is its own app, every response says
noindex, `/robots.txt` forbids nothing and has no sitemap. Setting only
`SITE_INDEXABLE=1` makes its `/privacy` and `/terms` indexable (with the
startup WARNING above) and nothing else.

### The Polarsteps pages (issue #711)

`/polarsteps-alternative` and `/import-from-polarsteps` are served only with
`MARKETING_SITE=1`. Each is plain HTML that needs no JavaScript.

**What they say about Polarsteps.** Every statement about Polarsteps is in the
`POLARSTEPS_DOES` list of `src/web_pages/polarsteps_content.py`, each with the
Polarsteps page that says it; the comparison prints those pages as source links
and the date `CHECKED_ON` in the same file as "Checked on ...". Before
`MARKETING_SITE` is turned on in production, the owner reads the pages listed
there and confirms that each statement is still true. Whenever the sources are
read again, `CHECKED_ON` is set to that day and released with the change. A page
that says something about Polarsteps which is not in that list is a bug.

**Screenshots (optional).** The guide shows a screenshot under a step when the
file for it exists, and no image otherwise. The four files go in `assets/site/`
of the application directory, with exactly these names, as PNG:

| File | Shown under |
|---|---|
| `polarsteps-connect.png` | step 4, the Polarsteps section of Settings |
| `polarsteps-open-import.png` | step 5, the trip's toolbar |
| `polarsteps-choose-trip.png` | step 6, the list of Polarsteps trips |
| `polarsteps-choose-steps.png` | step 7, the steps to import |

The page takes each image's width and height from the PNG itself, so any size
works. A file that is not a readable PNG is left out. Adding or removing a file
needs no code change and no restart (it is looked up on each request), and
each can be added in either way:

- By a volume, with no rebuild: in `docker-compose.yml`, under the
  `traxjourney` service's `volumes`, add `- ./site-media:/app/assets/site` and put the files
  in `site-media/` next to the compose file. The image's own `assets/site/`
  holds nothing but a `.gitkeep`, which the volume hides.
- In the image: put the files in `assets/site/` of the repository (the image
  copies the whole directory to `/app/assets/site/`; `.dockerignore` does not
  exclude it) and rebuild.

The files are served at `/site-media/<file name>`, and only those four names:
any other name under `/site-media/` answers 404. That route does not depend on
`MARKETING_SITE`, so a file there can be fetched by its address on any server
that has it. A screenshot is indexable only with `MARKETING_SITE` and
`SITE_INDEXABLE` both set, and only when its file exists.

**Owner steps after the first production deploy** (once, by hand):

1. Verify `traxjourney.com` as a property in Google Search Console (and Bing
   Webmaster Tools if wanted), then submit `https://traxjourney.com/sitemap.xml`.
2. Use "URL inspection" on `/`: it should show the page as crawlable and
   indexable.

**Repeat a few weeks later** (guard against app URLs leaking into results):

1. In the console's report of indexed pages, no `/share/`, `/join/` or other
   app URL may appear; only `/`, `/polarsteps-alternative`,
   `/import-from-polarsteps`, `/privacy`, `/terms` and the screenshots under
   `/site-media/`. If one does, check
   that URL with `curl -sI` for `X-Robots-Tag` before anything else.
2. A search for `site:val.traxjourney.com` must return nothing.

### Background job worker (optional, issue #173)

The API serves fine on its own: with `REDIS_URL` unset, every background job
(route resolution, poster rendering, share tiles, stats) runs inside the API
process via FastAPI `BackgroundTasks`. That is the original behaviour and a
reasonable setup for this instance's load. Trip video export is the one
exception: it never runs in-process, so without `REDIS_URL` and the
`worker-video` service, the app shows video export as unavailable rather than
falling back to it.

**For the poster feature specifically, treat this as strongly recommended,
not merely optional.** An A0 render is CPU-heavy (Pillow compositing up to
~140M pixels) and does blocking sequential Mapbox tile fetches; run without
`REDIS_URL` and that work executes inside the API process itself, so it
starves every other request on the host for the duration of the render —
not just the poster job's own caller. `enqueue()` logs an `_log.error(...)`
each time this fallback is used for the poster queue, so check the API logs
if posters feel like they're stalling the rest of the app.

Adding the `redis` + worker services buys two things:

- **Durability.** A job survives an API restart. Previously a restart mid-resolve
  left a segment on `route_status="pending"` forever, and the only recovery was
  client-side — it ran when someone happened to reopen the project.
- **A real concurrency bound.** An RQ worker runs one job at a time, so the
  number of processes listening on a queue *is* that queue's parallelism.

The bounds are not the same for every queue, which is why there are three
worker services rather than one scaled to three replicas (issue #188):
`resolve` is capped at 2 because Overpass rate-limits per IP and it is a free
public service, `poster` is capped at **1** because two concurrent A0 renders
are what takes a small host out on memory, and `video` is capped at **1**
because a trip video render holds a worker for minutes and its own service
keeps it from delaying posters, resolves or tiles. Identical replicas can only
give every queue the same bound, so they cannot express this.

`QUEUE_MAX_CONCURRENCY` in `src/jobs/queue.py` is the source of truth for those
numbers, and `tests/test_worker_topology.py` fails if the compose example stops
matching it. Change the map and the compose file together.

See `docker-compose.yml.example` for the service definitions. Three things about
it are easy to get wrong:

- The workers **must mount the same host paths** as the API container. The
  database is a SQLite file, so "sharing" it means sharing the volume, on one
  host. Two engines writing one file is fine — WAL and a 30 s `busy_timeout` are
  set on every connection (`models/db.py`) — but only on the same machine.
- Redis needs `--appendonly yes`. Without it, a broker restart silently drops
  every queued job, which is the exact failure the queue was added to fix.
- Do **not** publish Redis' port. Docker publishes ports by writing DNAT rules
  that bypass `ufw`, so "the firewall blocks it" is not true of a published
  port — and an unauthenticated Redis reachable from the internet is a
  well-known way to lose a host.

The workers set `TRAXJOURNEY_ROLE=worker`, which stops them running migrations, the
admin seed, and the scheduled jobs. Only the API container owns those: two
containers racing `alembic upgrade head` at boot, or each taking its own nightly
backup and 60 s WAL checkpoint, is the failure that guards against.

`worker-poster` also consumes the `photos` queue (Immich photo upgrades, #33).
Its command is `["/worker-entrypoint.sh", "poster", "photos", "default", "resolve"]`
and it sets `HEIF_DECODE_MEMORY_MIB: "896"` in its own `environment`, as
`docker-compose.yml.example` shows. Without a worker on `photos`, scans and
applies answer 503.

Keep all three worker services on the **same image tag** as the API. They share
one image and only the API runs migrations, so a worker left on an older tag
would run stale job code against a schema it does not know about.

`deploy.ps1` needs no changes for any of this: it builds/pushes the image and
then runs `docker compose pull` and `up -d`, which is service-agnostic.
Adding the services to each host's compose file and the keys to its `.env` is
the whole deployment change.

**Rollback** is unsetting `REDIS_URL` and removing the worker services. No image
rebuild — resolve, poster and default-queue jobs simply run in-process again.
Trip video export has no in-process fallback, so this rollback leaves it
unavailable rather than slower.

If you scrape `/metrics`, also set `PROMETHEUS_MULTIPROC_DIR` to a directory
both containers mount. Without it the scrape only sees the API process and
job-side DB metrics silently go missing (see docs/METRICS.md). The app clears
that directory itself on a stack start; it needs no cron job or manual `rm`.

## 4. Data migration (NAS -> VPS)

*Historical — the one-time move of prod data off the NAS. Kept for the gotchas,
which apply to any Synology copy. To seed validation from prod, see §5. The
paths are the ones used at the time, before the rename (issue #151): the VPS
directory is now `/opt/traxjourney` and the database `traxjourney.db`.*

1. **Consistent DB snapshot on the NAS**, via SQLite's online backup API in a
   throwaway container (safe on a live DB — unlike a raw `cp`, correctly
   handles WAL mode, which the app already runs — see `models/db.py`):
   ```bash
   ssh -p <nas-ssh-port> <nas-user>@<nas-host> "DOCKER=\$(command -v docker 2>/dev/null || ls /var/packages/ContainerManager/target/usr/bin/docker /var/packages/Docker/target/usr/bin/docker /usr/local/bin/docker 2>/dev/null | head -1); \$DOCKER run --rm -v /volume2/docker/viewtrip/db:/db python:3.11-slim python3 -c \"import sqlite3; s=sqlite3.connect('/db/viewtripweb.db'); d=sqlite3.connect('/db/migration_backup.db'); s.backup(d); d.close(); s.close(); print('backup done')\""
   ```
   **Gotcha:** `docker` isn't in `PATH` for non-interactive SSH sessions on
   Synology — same issue `deploy.ps1`'s remote script already works around;
   resolve the binary path explicitly as above.

2. **Stop the VPS container first** if anything is already running there —
   overwriting a SQLite file out from under a live connection risks
   corruption: `cd /opt/viewtrip && docker compose down`.

3. **Copy DB + data + config from NAS straight to the VPS** (no need to hop
   through a local machine — the VPS has direct SSH reach to the NAS):
   ```bash
   scp -O -P <nas-ssh-port> <nas-user>@<nas-host>:/volume2/docker/viewtrip/db/migration_backup.db /opt/viewtrip/db/viewtripweb.db
   rsync -avz -e "ssh -p <nas-ssh-port>" <nas-user>@<nas-host>:/volume2/docker/viewtrip/data/ /opt/viewtrip/data/
   rsync -avz -e "ssh -p <nas-ssh-port>" <nas-user>@<nas-host>:/volume2/docker/viewtrip/config/ /opt/viewtrip/config/
   ```
   **Gotchas encountered:**
   - `scp` alone failed with `subsystem request failed` — modern OpenSSH
     clients default to SFTP-based scp, which Synology's sshd doesn't have
     enabled. Fix: `-O` forces the legacy SCP protocol.
   - Legacy `-O` scp doesn't support the `source_dir/.` trick for copying a
     directory's contents without the directory itself (`unexpected
     filename: .`) — use `rsync` for directories instead.
   - `rsync` wasn't runnable on the NAS until DSM's **Control Panel > File
     Services > rsync** service was explicitly enabled (installs/activates
     the `rsync` binary as a side effect, even though the connection here
     tunnels through SSH rather than using the native daemon protocol).
   - Ensure destination ownership is correct first (`sudo chown -R
     $USER:$USER /opt/viewtrip`) — Docker can leave bind-mount dirs owned by
     root from an earlier `up`.

4. `cd /opt/viewtrip && docker compose up -d`, then `docker compose logs -f`
   to confirm a clean Alembic migration + startup before checking the site.

## 5. Validation environment (`/opt/traxjourney-val`)

Same host, same Docker, same image repository — a second directory with its own
compose file, `.env` and data. Three things differ from prod:

- **Port `127.0.0.1:8001:8000`.** Loopback-bound for the reason in §1: Docker
  publishes ports by writing DNAT rules that bypass `ufw`, so a bare
  `8001:8000` would put validation on the public internet regardless of the
  firewall. Only Caddy needs to reach it.
- **Image `:validation`**, not `:latest`.
- **Its own `db/`, `data/`, `config/`.** Pointing val at `/opt/traxjourney/db`
  would put validation writes into the production SQLite file.

`.env` must set `FRONTEND_ORIGIN` and `STRAVA_REDIRECT_URI` to
`val.traxjourney.com`, or CORS rejects the client and Strava's callback lands
on prod. Add `val.traxjourney.com` to Google OAuth's authorized redirect URIs;
Strava allows only one callback domain per app, so val either gets its own
Strava app or does without Strava sync.

If the `alloy` service (§7) is running, `.env` must also set
`TRAXJOURNEY_ENV=validation` here (prod's is `TRAXJOURNEY_ENV=production`) — both
push to the same NAS Loki/Prometheus, and this is the only thing that keeps
their logs/metrics distinguishable there instead of colliding. Each
dashboard's `env` variable filters on it.

`.env` also sets `MARKETING_SITE=1` and leaves `SITE_INDEXABLE` unset, so val
serves the home page but tells every search engine not to index it (see
"Marketing pages and search indexing" in §3 for the checks).

**Use Stripe test keys and val's own webhook secret.** This matters more than it
looks once the section below is used: a database seeded from prod carries real
`stripe_customer_id` values, and val running unreleased code against live Stripe
keys can bill or mutate a real customer.

### Seeding val from the latest prod backup

Prod's nightly job writes `/opt/traxjourney/db/backups/traxjourney_<YYYY-MM-DD>.db`
(`src/backup/backup_service.py`). Each file is self-contained —
`wal_checkpoint(TRUNCATE)` folds the WAL in — so there is no sidecar to carry
along. Both stacks are on one host, so a bind mount reaches them:

```yaml
  # One-shot: seed val's DB from prod's newest nightly backup.
  # Behind a profile so a routine `docker compose up -d` can never clobber
  # val — see "Run it" below for the commands.
  db-seed:
    image: alpine:3.20
    profiles: ["seed"]
    volumes:
      - /opt/traxjourney/db/backups:/prod-backups:ro
      - ./db:/db
    command:
      - sh
      - -euc
      - |
        latest=$$(ls -1 /prod-backups/traxjourney_*.db 2>/dev/null | tail -n1)
        [ -n "$$latest" ] || { echo "no prod backup in /prod-backups"; exit 1; }
        echo "seeding val from $$latest"
        rm -f /db/traxjourney.db-wal /db/traxjourney.db-shm
        cp "$$latest" /db/traxjourney.db
        echo done
```

**Run it** (from `/opt/traxjourney-val`, in this order — val must be stopped
before the copy, per the first gotcha below):

```bash
docker compose down
docker compose --profile seed run --rm db-seed
docker compose up -d
```

The `--profile seed` flag is required on that middle command — `db-seed` is
in the `seed` profile specifically so it never runs as a side effect of a
plain `docker compose up -d` (see the third gotcha below). `--rm` cleans up
the one-shot container after it exits; it isn't a long-running service.

Three things about it are easy to get wrong:

- **Deleting the `-wal` / `-shm` sidecars is not optional.** If val has been
  running, `./db` holds a WAL belonging to *val's* database. Drop a different
  `.db` next to it and SQLite replays that WAL onto the new file — a corrupt
  database, not a clean copy.
- **Run it with val stopped** (`docker compose down` first). Overwriting a
  SQLite file under a live connection is the same hazard as §4 step 2.
- **The profile is what keeps it safe.** Wired as a `depends_on:
  service_completed_successfully` dependency instead, every `docker compose
  up -d` would silently reset val, which makes it useless for testing anything
  that spans a deploy.

Backups are ISO-dated, so `ls -1 | tail -n1` really is the newest. `$$` is
compose escaping — the shell receives a single `$`.

Schema drift needs no action: val's API runs `alembic upgrade head` in its
lifespan, so a prod DB on an older revision migrates forward on first boot.

The database references media under `data/`, so a DB-only seed leaves memories
pointing at files that do not exist. Add `/opt/traxjourney/data:/prod-data:ro` plus
`./data:/val-data` and `cp -a /prod-data/. /val-data/` if you want them — check
free space first, it is a full copy of prod's media onto a 40 GB disk.

## 6. `deploy.ps1`

`-Target Validation|Prod` (default `Validation`). Both targets SSH to the VPS
(the host, user and key from `deploy.env`) and run `docker compose pull`, then
`docker compose up -d`, then check that the deploy took effect. They differ in
directory, image tag and whether anything is built locally.

There is no `docker compose down` (issue #439). The pull runs while the old
containers keep serving, so a failed pull (a GHCR outage, an expired login)
leaves the environment exactly as it was, and `up -d` recreates only the
containers whose image or configuration changed; `redis` and `alloy` keep
running. The deploy prints how long the pull took, which is roughly the
downtime the old down-first order cost on every deploy, and how long after
`up -d` the new version first answered.

Once a deploy is verified, it runs `docker image prune -f` to remove the
images the pull left untagged; §8's webhook does the same after its own
check succeeds. Without it every deploy left a full old image behind until
the disk filled. It removes dangling images only, never one a tag or any
container still uses, so prod and val sharing the host can't remove each
other's. A failed deploy skips it, keeping the previous image on disk to go
back to, and a failed prune is only a warning.

Everything on the host happens over **one** SSH connection, so a key with a
passphrase and no agent asks for it once. Windows' OpenSSH cannot share a
connection (`ControlMaster` is not supported there), so
`scripts/deploy_verify.py` opens one remote shell and sends every command down
it: the compose-file check, the pull, `up -d` and every read of the containers.
A local build is pushed from inside that step too, once the host check has
passed, so nothing leaves the machine for a host that would not pull it.

| | `Validation` | `Prod` |
|---|---|---|
| Directory | `DEPLOY_VAL_DIR` (`/opt/traxjourney-val`) | `DEPLOY_PROD_DIR` (`/opt/traxjourney`) |
| Image tag | `:validation` | `:latest` |
| Builds locally | yes (unless `-SkipBuild`) | never |
| Tags a local build pushes | `:validation` only | none |
| URL | `DEPLOY_VAL_URL` (val.traxjourney.com) | `DEPLOY_PROD_URL` (traxjourney.com) |

```powershell
.\deploy.ps1                      # build working tree -> :validation -> val
.\deploy.ps1 -FromMain            # build a clean export of origin/main instead
.\deploy.ps1 -SkipBuild           # deploy the :validation CI already published
.\deploy.ps1 -Target Prod         # pull :latest, no build
.\deploy.ps1 -TagOnly             # move the validation tag to origin/main, then stop
```

`-FromMain` builds a pristine export of `origin/main` in a throwaway git
worktree, so the image is exactly what is on main, never contaminated by local
edits or untracked files.

**Release tags are CI's.** A local build is only ever pushed as `:validation`,
even when the commit it was built from carries a release tag. `vX.Y.Z` and
`:latest` are published by the `docker-build.yml` workflow when the tag is
pushed, so the image prod pulls for a release is always CI's reproducible
build, never a workstation's. A validation build of a tagged commit is still
stamped with that version (`v0.50.0-0-g3186c1b`), and its banner and checks
expect that.

**Uncommitted changes.** A validation build of a working tree with changes to
tracked files is versioned by `git describe --dirty` (`v0.50.0-3-g3186c1b-dirty`),
and warns and lists the files. `-Target Prod` refuses to start from such a tree at all: prod
runs CI's image, but this checkout runs the deploy and its checks. Untracked
files count in neither case, as with `git describe --dirty`.

The banner at the start shows the version the deploy will serve: the build's
own version, or for `-SkipBuild` and prod the one CI stamped on the image it
pulls, not the local HEAD.

Every path that skips the build first checks GitHub Actions for an in-progress
`docker-build.yml` run and refuses to deploy while one is going, since the tag
it is about to pull may be stale or only half-pushed.

### Configuration: `deploy.env`

The script is tracked in git; the details of the machine it deploys to are not.
They live in `deploy.env` next to the script, which is gitignored:

```powershell
Copy-Item deploy.env.example deploy.env   # then fill in the blanks
```

| Key | What |
|---|---|
| `DEPLOY_HOST`, `DEPLOY_SSH_PORT`, `DEPLOY_USER` | the SSH target: `<vps-host>`, `22`, `<ssh-user>` |
| `DEPLOY_SSH_KEY` | private key for that user; a leading `~` is your home directory |
| `DEPLOY_IMAGE` | repository without a tag: `ghcr.io/rui-nar/traxjourney` |
| `DEPLOY_VAL_DIR`, `DEPLOY_VAL_URL` | validation's compose directory on the host, and its public URL |
| `DEPLOY_PROD_DIR`, `DEPLOY_PROD_URL` | the same for prod |
| `MAPBOX_TOKEN` | public token baked into a local web build (same name as the CI secret); `-MapboxToken` overrides it |
| `APPLE_SERVICES_ID` | optional Apple Services ID baked into a local web build; empty hides Sign in with Apple on the web |

It is parsed with the same rules as `.env` (`Load-DotEnv.ps1`), but into a table
rather than `$env:`, so a variable left over in your shell can't stand in for a
missing value. A missing key stops the script, naming the key, before anything
is built or deployed. `MAPBOX_TOKEN` is only needed when the script builds the
web client.

A checkout that still has the old, untracked `deploy.ps1` must move it aside
before `git pull` can bring in the tracked one; the steps, and which old
variable goes to which key, are in `docs/plans/RENAME_TRAXJOURNEY_RUNBOOK.md` step B4.

### What "Deployed and verified" checks

`docker compose pull` pulls whatever `image:` the **host's** compose file names,
not the image the script means to deploy, and a container that starts and then
crash-loops still counts as up. So `scripts/deploy_verify.py` checks the deploy
(issue #423). When any check fails the script exits non-zero with a red `ERROR`
and one `FAIL:` line per problem:

| Check | When | Catches |
|---|---|---|
| The host's compose file names `DEPLOY_IMAGE:<tag>` (`docker compose config --images`), and no service is on another tag or another image from the same registry owner | before anything is pushed or changed on the host | a host compose file not updated after an image rename; a val host on `:latest` |
| Each container created from that image runs the image ID the tag was just pulled as (`docker inspect`) | after `up -d` | a container left on the previous image |
| Every service has a container that is running, is healthy if it has a healthcheck, and has not restarted since the deploy began (`docker compose ps --format json`; restart counts from `docker inspect`, less the count each kept container had before) | at least 15 s after `up -d`; a healthcheck still `starting` gets 60 s more | crash loops, including a container caught running between two crashes; exited or unhealthy containers; a service with no container |
| `<url>/api/version` reports the expected version | polled for up to 120 s after `up -d` | the old server still answering; a stale `:validation` or `:latest` |
| The container checks above, once more | 30 s after everything else passed | a container that crashes a little after start: a first job, a first scheduled run |

The expected version is the one the image was stamped with:

- **Local build:** `git describe --tags --long`. The script passes it to both
  the web build and `docker build --build-arg APP_VERSION`. Before, a locally
  built server reported `dev`.
- **`-SkipBuild`:** `validation-<sha>`, where `<sha>` is the commit the
  `validation` tag points at after a forced tag fetch. CI's short sha can be
  shorter than your clone's, so it is compared as a prefix.
- **`-Target Prod`:** the newest `vX.Y.Z` tag, which CI stamps `:latest` with.

If the version can't be worked out (no tags at all), the script says so before
deploying and only requires the served version to change from the one served
before the deploy. The summary then warns that the exact version was not
checked.

A failed check leaves the containers as they are, for inspection. The red
`ERROR` line says whether the deploy stopped before the running containers
were touched (host check, push or pull failed) or after `up -d`. The summary
lists the expected, previous and served versions, the registry digest and image
ID that were pulled, and every container's state.

The checks need Python 3 on the dev machine: the repository's `.venv` (from
`uv sync`) if it exists, otherwise `python` on `PATH`.

### The other way to cut `:validation`

A session with no local Docker — a web Claude Code session, say — produces the
same image by force-pushing the floating `validation` git tag:

```bash
git tag -f validation <commit-or-branch>
git push origin validation --force
```

`docker-build.yml` builds `ghcr.io/rui-nar/traxjourney:validation` on
`ubuntu-latest`. It is the **same tag** `deploy.ps1` pushes, so the val host
pulls it either way and needs no reconfiguration. Once §8's webhook is
installed, the VPS deploys it by itself. Otherwise deploy it with
`.\deploy.ps1 -SkipBuild`, or directly on the VPS:

```bash
cd /opt/traxjourney-val && docker compose pull && docker compose up -d
```

This path only ever produces `:validation` — never `:latest` or a `:<sha>` tag,
which stay reserved for real `v*` releases.

Building on Linux is also the only way to avoid issue #190: `deploy.ps1` builds
from a Windows working tree, which is how CRLF line endings on a `*.sh` file
baked a broken `#!/bin/sh\r` shebang into the image and crash-looped the worker
containers. `.gitattributes` pins shell scripts to LF, but only on a fresh
checkout of the affected path, not retroactively.

**One consequence of the shared tag:** two producers write `:validation`. If a
local build and a tag push race, last writer wins. The version check notices,
because a local build expects its `git describe` version and CI's image reports
`validation-<sha>`, and fails the deploy; it cannot undo the overwrite. Prefer
the tag route when it matters who built it.

## 7. Observability: Loki/Prometheus/Grafana on the NAS (issue #205)

Logs and metrics ship off this VPS to a stack colocated on the NAS —
generous disk there, no CPU contention with production traffic here. See
`docs/OBSERVABILITY.md` for the NAS-side compose, retention, and the
LogQL/PromQL an operator actually runs. This section is only the VPS-side
half: the tunnel and the shipper.

### Tailscale tunnel

Deliberately not a port-forward + DDNS + bearer token, the way `/metrics`
is secured today (`docs/METRICS.md`) — the NAS has never had an inbound
port opened for anything but SSH, and a second internet-facing ingestion
endpoint there is a materially different risk than this VPS's already
locked-down setup (§1). Install Tailscale on both hosts instead, so
Loki/Prometheus never touch the public internet at all:

```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
```

Same on the NAS — DSM's Package Center or Container Manager, depending on
DSM version. `tailscale status` on either host shows the other's Tailscale
IP/MagicDNS name — that's what `LOKI_PUSH_URL` and
`PROMETHEUS_REMOTE_WRITE_URL` below point at.

### Alloy (VPS side)

`docker-compose.yml.example`'s `alloy` service tails every container's logs
via the Docker socket (read-only), scrapes `traxjourney:8000/metrics` over
the compose-internal network — `/metrics` itself never needs to be reachable
from outside this host for this to work — and (issue #209) scrapes its own
`prometheus.exporter.unix` component for host memory/swap/CPU/disk. That
component reads the host's real `/proc`/`/sys`/`/`, mounted read-only into
the container (`/host/proc`, `/host/sys`, `/host/root` in the `alloy`
service's `volumes:`) — without those mounts it still runs, it just reports
the container's own namespaced view instead of the host's, which for memory
in particular is not what you want after issue #209. Copy the example config
and fill in `.env`:

```bash
cp config/alloy-config.river.example config/alloy-config.river
```

```
LOKI_PUSH_URL=http://<nas-tailscale-host>:3100/loki/api/v1/push
PROMETHEUS_REMOTE_WRITE_URL=http://<nas-tailscale-host>:9090/api/v1/write
```

**Not verified against a live Alloy binary** — `config/alloy-config.river.example`
is a documented starting point to adapt, the same spirit
`docker-compose.yml.example` itself already is. Confirm log lines, the
`traxjourney_*` metrics, and the `node_*` host metrics actually arrive in
Grafana on the NAS (`TraxJourney / Host Resources` dashboard) before relying
on it for an incident.

### `/metrics` and its token

Alloy reaches `/metrics` over the internal compose network, never the public
internet, but it still sends `METRICS_TOKEN`: the endpoint requires it on
every request and answers 404 when it is unset, so **keep the token set**.
The Caddyfile has no `/metrics` block, so the public path is guarded by the
token alone; `docs/METRICS.md` ("Scraping") has the one-line block that would
close it without affecting Alloy.

### Keep local rotation regardless

Every service in `docker-compose.yml.example` now sets `max-size`/`max-file`
on its `logging:` driver (previously unbounded — a latent disk-fill risk on
this 40GB host). This stays even with Loki live: if the NAS or the tunnel
is down during an incident, `docker compose logs` here must still answer
"what just happened" on its own.

## 8. Auto-deploy validation on new image (issues #205, #422)

`deploy.ps1` needs a human at a Windows dev machine to redeploy validation.
`vps/webhook/` closes that loop: `docker-build.yml` finishing successfully
off the `validation` tag triggers a `docker compose pull && up -d` on
`/opt/traxjourney-val` automatically, with no runner registered in GitHub and
no SSH key stored in GitHub's secrets — the trust boundary stays entirely
on this VPS. Deliberately scoped to **validation only**: auto-deploying
prod on every release would remove `deploy.ps1 -Target Prod`'s existing
manual gate, which is a bigger safety call than "keep val fresh" and not
something to fold in as a side effect of this.

**Status: live.** GitHub's webhook was configured under issue #422 (closed
2026-09-23); the owner confirmed on 2026-10-16 that step 10 below passes and
validation redeploys on its own.

**Do it after the rename cut-over** (`docs/plans/RENAME_TRAXJOURNEY_RUNBOOK.md`).
`hooks.yaml` only accepts runs of `rui-nar/TraxJourney`, and GitHub sends the
repository's current name, so installed earlier it never fires.

### How a build reaches val

1. The build finishes. GitHub POSTs a `workflow_run` delivery to
   `https://val.traxjourney.com/gh-webhook/hooks/deploy-validation`. It also
   does so when a run is `requested` and `in_progress`, and for every build,
   `v*` releases and failed runs included.
2. Caddy strips `/gh-webhook` and proxies to `webhook` on `127.0.0.1:9999`.
3. `webhook` runs `deploy-validation.sh <head_sha>` only if every rule in
   `hooks.yaml` holds: a valid `X-Hub-Signature-256`, event `workflow_run`,
   `action` `completed`, conclusion `success`, `head_branch` `validation` (a
   tag push puts the tag name there), repository `rui-nar/TraxJourney`, and
   workflow "Build and publish Docker image". It answers GitHub straight away
   and runs the script in the background: GitHub fails any delivery not
   answered within 10 seconds.
4. The script takes a lock (a second delivery waits for the first), runs
   `docker compose pull` and `up -d`, then polls
   `http://127.0.0.1:8001/api/version` for up to 5 minutes until it reports
   `validation-<short sha>` of the commit that was built. It writes a
   `SUCCESS` or `FAILED` line to `/opt/traxjourney-val/webhook/deploy.log` and
   exits non-zero on failure.

### Checklist

Run the VPS steps as `<deploy-user>`, the user `deploy.ps1` connects as (§1).
Replace `<deploy-user>` everywhere below with its name. The tracked
`webhook.service` says `User=<deploy-user>` too; step 5 writes the name of the
user running it into the installed copy.

**1. [VPS] Check the deploy user can run the val stack.**

```bash
id <deploy-user>                                        # groups must include docker
sudo -u <deploy-user> -H docker compose -f /opt/traxjourney-val/docker-compose.yml ps
sudo -u <deploy-user> -H docker pull ghcr.io/rui-nar/traxjourney:validation   # GHCR login works
```

The service runs as this user, with its groups and its `~/.docker/config.json`
(the GHCR login), so these must work before anything else.

**2. [VPS] Install `webhook` 2.8.0 or later.**

```bash
sudo apt update && sudo apt install -y webhook
webhook -version                                        # webhook version 2.8.0
```

Debian 12 and 13 both ship 2.8.0. Releases before 2.8.0 do not know
`payload-hmac-sha256` and silently never trigger. The package also installs
its own `webhook.service`, which does nothing without `/etc/webhook.conf`; the
unit from step 5, in `/etc/systemd/system`, replaces it.

**3. [VPS] Copy the files.**

```bash
sudo install -d -o <deploy-user> -g <deploy-user> -m 755 /opt/traxjourney-val/webhook
cd /opt/traxjourney-val/webhook
for f in deploy-validation.sh hooks.yaml.example webhook.service; do
  curl -fsSLo "$f" "https://raw.githubusercontent.com/rui-nar/TraxJourney/main/vps/webhook/$f"
done
chmod 755 deploy-validation.sh
```

**4. [VPS] Create `hooks.yaml` with a new secret.**

```bash
cd /opt/traxjourney-val/webhook
SECRET=$(openssl rand -hex 32)
(umask 077; sed "s/secret: \"\"/secret: \"$SECRET\"/" hooks.yaml.example > hooks.yaml)
grep -c "secret: \"$SECRET\"" hooks.yaml                # must print 1
ls -l hooks.yaml                                        # -rw------- <deploy-user>
echo "$SECRET"                                          # for step 7
```

`hooks.yaml` holds the secret, so only `<deploy-user>` can read it, and it is gitignored
in the repo. The example ships with an empty secret on purpose: `webhook`
refuses to check a signature against an empty secret, so a copy nobody filled
in rejects every delivery instead of accepting a key anyone can read on GitHub.

**5. [VPS] Install and start the unit.**

```bash
sed "s/^User=<deploy-user>$/User=$(id -un)/" /opt/traxjourney-val/webhook/webhook.service | sudo tee /etc/systemd/system/webhook.service >/dev/null
grep '^User=' /etc/systemd/system/webhook.service       # User=<your deploy user's name>
sudo systemctl daemon-reload
sudo systemctl enable --now webhook
systemctl status webhook --no-pager
journalctl -u webhook -n 20 --no-pager    # "loaded: deploy-validation" and
                                          # "serving hooks on http://127.0.0.1:9999/hooks/{id}"
ss -ltn | grep 9999                       # 127.0.0.1:9999 only, never 0.0.0.0
curl -s -X POST http://127.0.0.1:9999/hooks/deploy-validation \
  -H 'Content-Type: application/json' -d '{}'; echo     # Hook rules were not satisfied.
```

`Hook not found.` from that `curl` means `hooks.yaml` did not load; the journal
says why.

**6. [VPS] Route the hook through Caddy.**

In `/etc/caddy/Caddyfile`, give the `val.traxjourney.com` site from §2 this
shape, keeping anything else already in it:

```
val.traxjourney.com {
    handle_path /gh-webhook/* {
        reverse_proxy 127.0.0.1:9999
    }
    handle {
        reverse_proxy 127.0.0.1:8001
    }
}
```

```bash
caddy validate --config /etc/caddy/Caddyfile && sudo systemctl reload caddy
curl -s -X POST https://val.traxjourney.com/gh-webhook/hooks/deploy-validation \
  -H 'Content-Type: application/json' -d '{}'; echo     # Hook rules were not satisfied.
```

`handle_path` strips `/gh-webhook`, so `webhook` sees its own
`/hooks/deploy-validation`. `handle` and `handle_path` blocks are mutually
exclusive and the path-matched one is tried first, so neither the app's
`/api/*` nor its SPA fallback can take the hook's path. The route is on the
val site on purpose: the prod site never exposes it.

**7. [GitHub] Add the webhook.**

`rui-nar/TraxJourney` → Settings → Webhooks → Add webhook:

| Field | Value |
|---|---|
| Payload URL | `https://val.traxjourney.com/gh-webhook/hooks/deploy-validation` |
| Content type | `application/json` |
| Secret | the value from step 4 |
| SSL verification | Enable SSL verification |
| Which events | "Let me select individual events" → **Workflow runs** only (untick Pushes) |
| Active | ticked |

No change to `docker-build.yml` is needed: repository webhooks receive
workflow-run events regardless of the workflow's `permissions:` block.

**8. [GitHub] Check the ping.**

Adding the webhook sends a `ping`. Settings → Webhooks → the webhook → Recent
Deliveries → the `ping` delivery → Response: **200** with body
`Hook rules were not satisfied.` That proves the route and the secret (the
signature is checked first) and that a ping does not deploy. **Redeliver** it
once and expect the same.

**9. [VPS] Watch.**

```bash
tail -f /opt/traxjourney-val/webhook/deploy.log
journalctl -u webhook -f
```

**10. [Workstation → GitHub → VPS] End-to-end check.**

```bash
git fetch origin
git tag -f validation origin/main
git push origin validation --force
git rev-parse --short origin/main          # the sha to expect
```

- Actions: "Build and publish Docker image" for `validation` succeeds.
- Recent Deliveries: three `workflow_run` deliveries. `requested` and
  `in_progress` answer `Hook rules were not satisfied.`; `completed` answers
  `Deploying validation...`.
- `deploy.log`: `delivery for <sha> received`, the pull and up output, then
  `SUCCESS <short sha>: http://127.0.0.1:8001/api/version reports validation-<short sha>`.
- `curl -s https://val.traxjourney.com/api/version` returns the same version.
- Redeliver the `completed` delivery: it deploys again (nothing to pull) and
  logs `SUCCESS` again.

Then replace the status paragraph at the top of this section with the date.

### Pausing it

```bash
sudo systemctl stop webhook       # resume: sudo systemctl start webhook
```

While it is stopped, deliveries fail with a 502 and nothing deploys. Redeliver
the last `completed` delivery after starting it again if val should catch up.
The rename runbook's D1 does this during a cut-over. To stop GitHub sending
anything, untick **Active** on the webhook instead.

### Troubleshooting

Recent Deliveries shows each response's status and body:

| Response | Meaning |
|---|---|
| 502 | Caddy cannot reach `127.0.0.1:9999`: `systemctl status webhook`. |
| 404 `Hook not found.` | `hooks.yaml` did not load (`journalctl -u webhook`: `couldn't load hooks from file!`), or the URL path is wrong. |
| 500 `Error occurred while evaluating hook rules.` | Signature mismatch: the GitHub secret and `hooks.yaml`'s differ, or `hooks.yaml` still has the empty secret. `webhook` answers a bad signature with 500, not 403. |
| 200 `Hook rules were not satisfied.` | The signature is fine and a field did not match. Expected for `ping`, `requested`, `in_progress`, failed builds and `v*` builds. On a successful `completed` validation run, compare the payload with the rules: `repository.full_name` (still the old name?), the workflow name, and the content type (a form-encoded delivery has none of the fields). |
| 200 `Deploying validation...` | The script started. The outcome is in `deploy.log` and the journal, not in GitHub. |

`FAILED <short sha>: ... reports 'validation-<other sha>'` in `deploy.log`
usually means a newer `validation` build was pushed while this one deployed;
that build's own delivery follows and logs `SUCCESS`. `reports 'no version'`
means val did not answer within 5 minutes: `docker compose logs traxjourney`.

## 9. Rail data (issue #345)

Train route geometry is read either from Overpass (`RAIL_SOURCE` unset or
`overpass`) or from per-region SQLite stores on this box (`RAIL_SOURCE=local`).
The stores are not in the image and nothing fetches them at boot: they are a
deployment step, run here, against the `rail-data-<date>` prereleases the
`Rail extract` workflow publishes on GitHub.

A release only reaches GitHub after the route corpus (`config/route_corpus.yml`)
has passed against stores built from it: before uploading anything, the
workflow builds every region the corpus names — from that run's extracts, or
from the release it patches for the regions a subset run carries — and runs
`scripts/route_corpus.py` on them. A leg that routes wrong fails the run and
nothing is uploaded; the corpus lines are in the log of the publish job's
"Check the route corpus" step. Dispatching with `force_publish` skips the gate
and the run says so in a warning — use it only knowing which leg failed and
why it is acceptable, because the box installs whatever is published.

Which layers a run publishes is the repository variable `RAIL_PUBLISH_LAYERS`
(GitHub → Settings → Secrets and variables → Actions → Variables): space or
comma separated, from `rail ferry bus`. Unset or empty means `rail` alone, and
rail is always published; any other word fails the run. A layer that is off is
not built, not in the manifest and not uploaded, and its corpus legs are
skipped with a notice. **Switch ferry and bus on only once part 2 of #345 is
deployed to both boxes** — a box still on part 1 builds Germany's bus store
with the old builder, which does not fit in its worker, and every refresh
fails: `gh variable set RAIL_PUBLISH_LAYERS --body "rail ferry bus"` (or
`"rail ferry"`). Verify it on the next run: its release's `manifest.json` has
`ferry` / `bus` entries, and the plan job's "Resolve the layers to publish"
step prints the layers it used. Deleting the variable switches them off again,
from the next run on, including in the release a subset run patches.

Everything below is `docker compose run --rm` in the **prod** stack
(`/opt/traxjourney`); val is the same with `-f` pointed at `/opt/traxjourney-val`.
Starting a second refresh of the same directory is harmless: it takes an
exclusive lock on `.incoming/.lock`, so the second run prints that one is
already going, does nothing and exits 0.

### First install

```bash
cd /opt/traxjourney
docker compose run --rm --entrypoint python traxjourney \
    scripts/fetch_rail_data.py --dest /app/data/rail
```

`./data` is already a bind mount shared by the API and all three workers, so
`/app/data/rail` is the same directory for all of them and survives
`up -d`, image pulls and reboots.

That takes a while the first time — 49 European countries, each one downloaded
(single-digit MB) and built into a store (Germany, the largest, ~12 s). Expect
a few hundred MB and up to ~1 GB in `./data/rail` when it finishes; check
`df -h` first, the host has 40 GB for both stacks. Only one country's extract
and its store exist at a time, and the extract is deleted the moment the store
is built, so the peak is bounded whatever the coverage grows to.

Then, and only then, turn it on:

```bash
echo 'RAIL_SOURCE=local'            >> .env
echo 'RAIL_DATA_DIR=/app/data/rail' >> .env
docker compose up -d        # `restart` does NOT pick up .env changes
```

Setting the flag with no data is not an outage but it is pointless: every
resolve falls back to Overpass, which is the traffic this exists to avoid.

**This one time it needs the image to have been rebuilt since issue #345's
delivery step landed.** The builder needs `libexpat1`, which the Dockerfile now
installs and older images do not have — `docker compose pull` first if
`import osmium` fails. Data refreshes after that need no image at all.

### Refresh

**The box does this on its own, monthly.** Once `RAIL_SOURCE=local` is set,
the API queues a refresh at 04:10 UTC on day `RAIL_AUTO_REFRESH_DAY` of each
month (default the 5th) and a `default`-queue worker runs the same command as
below — the workflow rebuilds on the 2nd, so that installs the newest release a
few days after it is published. **Val sets the 4th** in its `.env`, so a bad
release reaches val a day before prod and the two stacks never build at once on
this shared host:

```bash
echo 'RAIL_AUTO_REFRESH_DAY=4' >> /opt/traxjourney-val/.env   # val only
cd /opt/traxjourney-val && docker compose up -d
```

It needs the job queue (`REDIS_URL` and a worker, see §3). Without one it does
not run in the API process — 49 store builds inside the API's memory limit is
what it exists to avoid — and logs a `WARNING` that the refresh is manual on
this deployment, every month, until it is. `RAIL_AUTO_REFRESH=0` turns it off.
The worker's log carries the step's per-region lines; a refused region fails
the RQ job, and `traxjourney_rail_data_age_days` is re-checked as soon as it
finishes, so the gauge moves that same day.

By hand it is the same command — the recovery path when a scheduled run
failed, and the way to refresh outside the schedule. It re-reads the newest
release, skips every region whose store it already holds at that release's
checksum, and fetches only what changed:

```bash
docker compose run --rm --entrypoint python traxjourney \
    scripts/fetch_rail_data.py --dest /app/data/rail
```

A manual run during a scheduled one is harmless (the lock above). Monthly is
ample — rail alignments change over years.

A line starting `WARNING: [<region>] is installed but <tag> does not publish
it` means the new release left a country — or one of its layers, named
`[<region> ferry]` / `[<region> bus]` — out. What happens next is in the line:

- **carried** — its store is on disk, so it stays in the installed manifest for
  this one release, marked `"carried": true`, and keeps routing; the age gauge
  keeps seeing it age. A layer that failed to build in CI one month is back the
  next.
- **retired** — a later release left it out *again*, so it leaves the installed
  manifest and its routes go to Overpass. This is what removing a region or
  layer from `config/rail_regions.yml` looks like on the box; nothing has to be
  done by hand.
- **leaves the installed manifest** — there was no store on disk to keep
  (an `empty` entry, or a store someone deleted), so it goes at once.

Re-running the same release does not count as "again". If a carried or retired
entry should not have been left out, find out why that release lacks it, and
roll back (below).

**A release that bumps the store schema also needs one of these runs**, and the
step notices on its own: the sidecar beside each store records the schema it
was built at as well as the asset digest, so a bump rebuilds every region even
though the published extract has not changed. Expect `49 installed, 0 up to
date` rather than the usual near-total skip, and roughly the time of a first
install. It is not urgent and there is no window to plan around — the reader
still serves the rail stores of older schemas, so the box keeps serving the
stores it already has until each is replaced. The one exception is a ferry or
bus store older than schema 4, which the reader refuses: that region's ferry or
bus resolves go to Overpass until the store is rebuilt, which is a fallback, not
an outage. Issue #359 was the first such bump (schema 1 → 2, member roles and
stop sequences); the image that taught the stores layers is the second (schema
2 → 3, `way.rail` becomes the `way.cls` class mask); the image that resolves
ferry and bus locally is the third (schema 3 → 4, same table layout, recording
that a ferry or bus store locates its relations' stops). The first scheduled or
manual refresh after each rebuilds every store this way. Rolling the image back
past any of them afterwards needs the recovery under *Rollback*.

**No restart is needed and none is wanted.** Every file is built elsewhere and
moved into place with an atomic rename, so a worker mid-resolve keeps reading
the file it opened, whole, while the new one takes its name. Each process
rebuilds its view of the directory at most every five minutes
(`_LOCAL_SOURCE_TTL_S`), so new data is live within that window.

### What to check

The step exits non-zero if any region was refused, and names them. Otherwise:

```bash
# 1. Every ok rail region in the manifest has a store beside it (entries with
#    no "layer" are rail; ferry and bus stores are *.ferry.sqlite, *.bus.sqlite).
ls /opt/traxjourney/data/rail/*.rail.sqlite | wc -l
python3 -c "import json;m=json.load(open('/opt/traxjourney/data/rail/manifest.json'));\
r=[e for e in m['regions'] if e.get('layer','rail')=='rail'];\
print(sum(1 for e in r if e['status']=='ok'), 'ok', \
      sum(1 for e in r if e['status']=='empty'), 'empty')"

# 2. How old the data is — per region, which is the number that matters.
python3 -c "import json;m=json.load(open('/opt/traxjourney/data/rail/manifest.json'));\
print(sorted({e.get('source_date') for e in m['regions']}))"

# 3. Nothing left mid-flight.
ls -A /opt/traxjourney/data/rail/.incoming   # must hold nothing but .lock

# 4. Resolves are actually using it: no Overpass traffic for European
#    segments, and no "local rail data ... is unusable" in the logs.
docker compose logs --since 10m traxjourney worker | grep -i "rail"
```

A count of ok regions that is lower than the manifest's is the failure that
looks like success: those countries silently fall back to Overpass. Re-run the
step; it retries only them.

`docker compose run` inherits the API service's memory limit (768 MB); the
scheduled refresh runs inside a worker's (1 GB), beside that worker's own
process. A full install of `rail-data-2026-10-05` (45 stores, 4 empty regions)
measured **361 MB peak RSS**, 162 s and 304 MB on disk on Linux, and a month
with nothing new 54 MB and 1.5 s — so the headroom is real but not enormous. An **OOM kill is the one
failure the step cannot clean up after itself**: everything else deletes its
own extract and part-built store on the way out. It costs nothing —
`RAIL_DATA_DIR` still holds only whole files, and the next run clears
`.incoming/` before it starts — but if check 3 shows a `run-*` directory,
that is what happened, and `--memory` on the `run` is the fix.

### Rollback

The previous month's release is still there, and installing it is the rollback:

```bash
docker compose run --rm --entrypoint python traxjourney \
    scripts/fetch_rail_data.py --dest /app/data/rail --tag rail-data-2026-09-06
```

It rebuilds every region whose checksum differs from what is installed and
leaves the rest alone, so this converges on the old data without a manual
cleanup. `gh release list --repo rui-nar/TraxJourney | grep rail-data-` lists
the tags to choose from; any of them works however old it is, because a tag
given here is fetched from GitHub by name rather than looked for among the
most recent hundred releases.

The other rollback, when the data itself is suspect rather than one region's:

```bash
# back to Overpass — no image, no data change, effective within 5 minutes
sed -i 's/^RAIL_SOURCE=local/RAIL_SOURCE=overpass/' /opt/traxjourney/.env
docker compose up -d
```

**Rolling the image back past a store schema change** is the one rollback that
needs a data step. Once a newer image has run a refresh, every store on the box
is at its schema, which an older image's reader refuses — so after the rollback
**every train resolve goes to Overpass** (and every ferry and bus resolve, once
there are such stores) until the stores are rebuilt. The rolled-back image
rebuilds them itself: its sidecar check sees the newer schema where it expects
its own and rebuilds every region, in either direction. Run, with the
rolled-back image:

```bash
docker compose run --rm --entrypoint python traxjourney \
    scripts/fetch_rail_data.py --dest /app/data/rail
```

Expect `N installed, 0 up to date`. Two cases:

- **Back from the ferry/bus image (store schema 4) to the layers image (schema
  3).** While no release with ferry or bus entries has been published
  (`RAIL_PUBLISH_LAYERS` still `rail`), the command above is all it takes: the
  layers image reads manifest schemas 2 and 3. Once ferry or bus are published,
  add `--tag <the last release with no ferry or bus entries>` — otherwise the
  layers image installs every layer of the latest manifest and tries to build
  Germany's bus store with the old builder, which runs out of memory — and
  switch the variable back so the next scheduled release does not reintroduce
  them: `gh variable set RAIL_PUBLISH_LAYERS --body rail`. The layers image
  never resolves ferry or bus locally, so it loses nothing by not installing
  them.
- **Back past the layers image as well, to an image at store schema 2.** Once
  part 2's workflow has published any release (it writes manifest schema 3,
  rail-only releases included), that older image refuses those manifests
  outright (`manifest schema 3, expected 2`) and installs nothing — add `--tag
  <the last release whose manifest is schema 2>` to the command.

To find the tag for either case, run the loop below, newest first. It prints
each release's manifest schema and the layers it carries: for the first case
take the newest release whose layers are only `['rail']`, for the second the
newest whose schema is 2.

```bash
for t in $(gh release list --repo rui-nar/TraxJourney --limit 100            --json tagName -q '.[].tagName' | grep '^rail-data-'); do
  echo "$t $(gh release download "$t" --repo rui-nar/TraxJourney               -p manifest.json -O - | python3 -c 'import json,sys;m=json.load(sys.stdin);print(m["schema"], sorted({e.get("layer","rail") for e in m["regions"]}))')"
done
```

The ferry and bus stores stay on disk, unread by the older image, as a dropped
region's do (below).

Note that a region dropped from a newer manifest keeps its old store file on
disk, unreferenced and unread — and so does a region that goes from `ok` to
`empty` (upstream stopped publishing rail for it), whose entry stays in the
manifest while its store is no longer read. Coverage drops correctly in both
cases; only the file lingers. Deleting a `*.rail.sqlite` the manifest does not
name as `ok`, together with its `.sha256`, is safe housekeeping; leaving them
is harmless.

## Open items

- [ ] Off-site backups independent of OVH (the VPS's datacenter, Strasbourg,
      is the same site that suffered OVH's 2021 fire — the in-house
      "Automated Backup" option isn't sufficient on its own).
- [x] Decommission the NAS as a deployment target. Validation moved to
      `/opt/traxjourney-val` on the VPS; `deploy.ps1` no longer reaches the NAS.
- [ ] Both environments now share one host, one disk and one 4 GB of RAM. A
      poster render in val competes with prod for memory — worth watching
      before assuming val is free. Confirmed a real constraint, not just a
      theoretical one (issue #209): a route resolution alone measured over
      512M in the API process. Sizing the per-container memory limits in
      `docker-compose.yml.example` generously enough to survive a real
      resolve/poster/video peak (4224 MiB, i.e. 4.125 GiB, for one full
      stack, now that `worker-video`'s 896M limit is in the total — sized
      from docs/VIDEO.md's measured peak RSS of 363 MB for the renderer plus
      318 MB for ffmpeg at 1080p) is already more than this 4 GB host has,
      for one stack, before the OS and before val (#642: Docker reads "M" as
      MiB, so the earlier "~4.2 GB" understated it). Unresolved; needs more
      host RAM. Not running val's workers at full concurrency only helps
      while prod's own containers do not peak together.
