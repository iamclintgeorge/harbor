# Harbor

Run self-hosted apps (n8n, Immich, Jellyfin, your own containers) next to Pilot on one server, from a small web dashboard, without starving Frappe of memory and without giving any web process root.

Status: phases 0–7 of [specs/plan.md](specs/plan.md) are built. What's verified, and where, is in [specs/PROGRESS.md](specs/PROGRESS.md).

## What it does

- **Apps from a compose file or the app store.** Paste a `docker-compose.yml`, or install from the Runtipi app store (about 180 apps install as they are; the store says why the rest can't).
- **Memory and CPU caps that keep Frappe safe.** Each app gets its own systemd slice under `harbor.slice`, and Harbor keeps max(5.5 GB, 40% of RAM) for Frappe, MariaDB and Redis.
- **Names instead of ports.** `whoami-box.local` on the local network (mDNS through avahi), and `whoami.apps.example.com` over HTTPS with a Let's Encrypt certificate, through the nginx Pilot already runs.
- **Live usage and logs**, per app, without extra Docker load.
- **Hardware.** Size tiers, an over-budget warning when the host shrinks, zram on small boxes, and the iGPU (`/dev/dri`) for media apps such as Jellyfin.
- **Backups.** Snapshots of an app's settings, data folder and Docker volumes, restored with a rollback if the app doesn't start, plus `harbor backup --all --json` for host backup scripts.

## How it works

```text
browser ─▶ harbor-web (Flask, user harbor, :7100) ─▶ /run/harbor/harbor.sock ─▶ harbor-agent (root) ─▶ docker compose
                   └─▶ Pilot Admin /api/v1/auth/session (password check only)
```

- `harbor-agent` is the only process that touches Docker. It accepts a fixed list of JSON verbs on a Unix socket that only root and the `harbor` user can open, and it never runs a shell.
- `harbor-web` serves the dashboard and turns HTTP calls into agent verbs. It keeps no state.
- Sign-in uses your Pilot admin password: Harbor asks Pilot to check it, then drops Pilot's session and issues its own cookie. Pilot's code is not changed.

## What a deploy does

1. Validates the name, env variables and compose size.
2. Refuses limits beyond Harbor's memory budget, which keeps max(5.5 GB, 40% of RAM) for Frappe, MariaDB and Redis.
3. Runs `docker compose config` as the unprivileged `harbor` user to resolve the file, so any file it references is read without root.
4. Checks the result. It refuses privileged containers, host namespaces, capabilities, devices, binds outside `./data/`, the Docker socket, external volumes and networks, and reserved or busy host ports.
5. Writes `/var/lib/harbor/apps/<name>/docker-compose.json` with guardrails added: memory and CPU caps, `pids_limit`, log rotation (10 MB × 3), and a per-app systemd slice under `harbor.slice`, which caps all apps together.
6. Runs `docker compose up -d` on that file in the background. Root never reads the compose file you pasted.

## Install

On a Debian host (bookworm or newer) with systemd, cgroup v2 and Python 3.11+:

```bash
sudo apt-get install nginx avahi-daemon avahi-utils certbot git   # each one is optional, see below
(cd frontend && npm ci && npm run build)
sudo ./install.sh --pilot-url http://127.0.0.1:7001 --pilot-home /home/frappe/pilot --install-docker
```

`--pilot-url` is a Pilot bench Admin's internal address: `admin.port + 1` in that bench's `bench.toml`. `--pilot-home` is where Pilot lives, so Harbor can take Pilot's nginx lock. Then open `http://<server-ip>:7100`. Settings live in `/etc/harbor/harbor.toml`; see [system/harbor.toml.example](system/harbor.toml.example). Settings changed from the dashboard live in `/var/lib/harbor/preferences.toml`.

Without nginx apps open on IP:port only; without avahi there are no `.local` names; without certbot no HTTPS on your domain; without git no app store. `systemd-zram-generator` enables the zram button.

## CLI

```bash
sudo harbor ping
sudo harbor hardware
sudo harbor deploy whoami compose.yml --memory-mb 256 --proxy whoami:80   # opens at whoami-<box>.local
sudo harbor list
sudo harbor stats
sudo harbor logs whoami -f
sudo harbor update whoami            # pull newer images
sudo harbor stop whoami
sudo harbor backup whoami            # prints the tarball's path
sudo harbor backup --all --json      # for host backup scripts
sudo harbor snapshots whoami
sudo harbor restore whoami harbor-whoami-20270101T020000Z
sudo harbor remove whoami            # keeps ./data
sudo harbor remove whoami --delete-data
```

## Develop

```bash
uv venv -p 3.11 .venv && uv pip install -p .venv -e ".[web,test]" ruff
.venv/bin/pytest
.venv/bin/ruff check harbor tests
# Real catalog check: every installable store app through `docker compose config` and the guard.
HARBOR_CATALOG_CACHE=<synced catalog folder> .venv/bin/pytest -m integration tests/integration

# Run locally without root: point HARBOR_CONFIG at a file that sets [agent] socket_path,
# apps_dir and use_slices = false, and [web] secret_path, all under a writable folder.
HARBOR_CONFIG=dev/harbor.toml .venv/bin/python -m harbor.agent
HARBOR_CONFIG=dev/harbor.toml .venv/bin/flask --app harbor.web.wsgi run --port 7100
(cd frontend && npm run dev)   # http://localhost:5174, proxies /api to :7100
```

## Layout

| Path | What |
|---|---|
| `harbor/core` | Shared by both sides: socket protocol, client, validation, settings, errors |
| `harbor/agent` | Root daemon: `Harbor`, `Deployment`, `ComposeGuard`, `ResourceBudget`, `Slices`, `Router` (nginx `ProxyConfig`, `Avahi`, `Certificates`, `PublicAccess`), `Hardware`, `Backups`, `CgroupStats`, verbs, socket server |
| `harbor/web` | Flask app: API routes, Pilot login, session cookie, `catalog/` (Runtipi app store), built dashboard in `static/` |
| `frontend` | Vue 3 + frappe-ui dashboard |
| `system` | systemd units and example config |
| `specs` | Plan and progress |
