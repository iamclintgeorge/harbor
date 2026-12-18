<p align="center">
  <img src=".github/assets/harbor-logo.svg" alt="Harbor" height="72">
</p>

<h1 align="center">Harbor</h1>

<p align="center">
  <strong>Run self-hosted apps next to Pilot, without starving Frappe</strong>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/python-%3E=_3.11-green.svg" alt="Python >= 3.11">
  <img src="https://img.shields.io/badge/platform-debian%2012%2B-blue.svg" alt="Platform: Debian 12 or newer">
  <img src="https://img.shields.io/badge/version-0.1.0-lightgrey.svg" alt="Version 0.1.0">
</p>

Harbor runs Docker Compose apps such as n8n, Immich, Jellyfin or your own containers on the same server as [Pilot](https://github.com/frappe/pilot). Use the web dashboard to install, watch and back up apps, with a CLI for automation. Every app gets memory and CPU caps, and no web process runs as root.

## Key Features

- **App store and custom apps**: install from the [Runtipi app store](https://github.com/runtipi/runtipi-appstore), or paste a `docker-compose.yml`. The store says why an app can't be installed
- **Memory and CPU caps**: each app runs in its own systemd slice, and Harbor reserves the larger of 5.5 GB or 40% of RAM for Frappe, MariaDB and Redis
- **Names instead of ports**: `whoami-box.local` on the local network, and `whoami.apps.example.com` over HTTPS with a Let's Encrypt certificate
- **Live usage and logs**: memory, CPU and container output for each app
- **Backups**: snapshot an app's settings, data folder and Docker volumes. A restore rolls back if the app doesn't start
- **Hardware support**: iGPU passthrough for media apps, zram on small servers, and a warning when apps no longer fit the memory budget

## Requirements

- Debian 12 (bookworm) or newer, with systemd and cgroup v2
- Python 3.11+ with `python3-venv`
- Node.js and npm, to build the dashboard
- A running Pilot bench with its Admin, used to check your password
- Docker with the Compose plugin. The installer can add it for you

These packages are optional. Harbor runs without them, with fewer features:

| Package | Without it |
|---|---|
| `nginx` | Apps open on IP and port only |
| `avahi-daemon`, `avahi-utils` | No `.local` names |
| `certbot` | No HTTPS on your own domain |
| `git` | No app store |
| `systemd-zram-generator` | No zram swap |

## Installation

```bash
git clone https://github.com/iamclintgeorge/harbor
cd harbor
sudo apt-get install python3-venv nginx avahi-daemon avahi-utils certbot git
(cd frontend && npm ci && npm run build)
sudo ./install.sh --pilot-url http://127.0.0.1:7001 --pilot-home /home/frappe/pilot --install-docker
```

| Option | Meaning |
|---|---|
| `--pilot-url` | The bench Admin's internal address. Its port is `admin.port + 1` from that bench's `bench.toml` |
| `--pilot-home` | Where Pilot is installed, so Harbor and Pilot take turns changing nginx |
| `--install-docker` | Install Docker from Docker's own apt repository if it is missing |

Then open `http://<server-ip>:7100` and sign in with your Pilot admin password.

## Basic Usage

Deploy a compose file with a 256 MB cap and send its hostname to port 80 of the `whoami` service:

```bash
sudo harbor deploy whoami compose.yml --memory-mb 256 --proxy whoami:80
```

Common commands:

| Command | Purpose |
|---|---|
| `harbor ping` | Check the agent and Docker |
| `harbor list` | List installed apps |
| `harbor deploy <name> <file>` | Deploy a compose file |
| `harbor update <name>` | Pull newer images |
| `harbor start <name>`, `harbor stop <name>` | Start or stop an app |
| `harbor logs <name> -f` | Follow an app's logs |
| `harbor stats` | Show memory and CPU for each app |
| `harbor budget` | Show the memory available to apps |
| `harbor hardware` | Show CPU, memory, GPU and swap |
| `harbor backup <name>` | Snapshot an app and print the archive's path |
| `harbor backup --all --json` | Snapshot every app, for backup scripts |
| `harbor snapshots <name>` | List an app's snapshots |
| `harbor restore <name> <snapshot>` | Return an app to a snapshot |
| `harbor remove <name>` | Remove an app and keep its data. Add `--delete-data` to delete that too |

Run them with `sudo`. `harbor deploy --help` lists every deploy option.

## Configuration

Server settings live in `/etc/harbor/harbor.toml`. Every key is optional:

```toml
[web]
pilot_admin_url = "http://127.0.0.1:7001"

[budget]
reserve_mb = 5632        # unset: the larger of 5.5 GB or 40% of RAM
default_app_mb = 512     # unset: chosen by the server's RAM

[routing]
nginx_lock_path = "/home/frappe/pilot/benches/.nginx.lock"
```

See [harbor.toml.example](system/harbor.toml.example) for every key and its default. Settings changed in the dashboard are saved separately in `/var/lib/harbor/preferences.toml`.

## How It Works

```text
browser ─▶ harbor-web (Flask, user harbor, :7100) ─▶ /run/harbor/harbor.sock ─▶ harbor-agent (root) ─▶ docker compose
                   └─▶ Pilot Admin (password check only)
```

- **`harbor-agent`** is the only process that touches Docker. It accepts a fixed list of commands on a Unix socket that only root and the `harbor` user can open, and it never runs a shell.
- **`harbor-web`** serves the dashboard and passes requests to the agent. It runs unprivileged.
- **Sign-in** asks Pilot to check your password, then issues Harbor's own session cookie. Pilot's code is not changed.

### What happens on deploy

1. Harbor checks the app's name, variables and limits against the memory budget.
2. The unprivileged `harbor` user resolves the compose file, so any file it references is read without root.
3. Harbor refuses unsafe settings: privileged containers, host namespaces, added capabilities, devices, the Docker socket, mounts outside `./data/`, external volumes and networks, and reserved or busy ports.
4. Harbor writes a new compose file with memory, CPU and process limits and log rotation, then starts it with `docker compose up -d`.

## Project Status

Harbor is at v0.1. Deploys, resource caps, logs, GPU passthrough and backups have been tested against real Docker. These parts have automated tests but still need a check on a real server:

- the installer on a clean Debian machine
- hostnames through Pilot's nginx
- issuing a Let's Encrypt certificate
- zram setup

## Project Layout

| Path | Contents |
|---|---|
| `harbor/core` | Socket protocol, client, validation and settings shared by both processes |
| `harbor/agent` | The root agent: deploys, compose checks, budget, routing, hardware and backups |
| `harbor/web` | The Flask app: API, sign-in and app store |
| `frontend` | The dashboard, in Vue 3 and frappe-ui |
| `system` | systemd units and the example config |
| `tests` | Unit and integration tests |

## Development

<details>
<summary>Development setup and checks</summary>

Install the dependencies and run the checks:

```bash
uv venv -p 3.11 .venv && uv pip install -p .venv -e ".[web,test]" ruff
.venv/bin/pytest
.venv/bin/ruff check harbor tests
```

To run Harbor without root, create `dev/harbor.toml`. Set `socket_path`, `apps_dir` and `use_slices = false` under `[agent]`, and `secret_path` under `[web]`, with every path in a folder you can write to. Then start each process in its own terminal:

```bash
HARBOR_CONFIG=dev/harbor.toml .venv/bin/python -m harbor.agent
HARBOR_CONFIG=dev/harbor.toml .venv/bin/flask --app harbor.web.wsgi run --port 7100
cd frontend && npm ci && npm run dev
```

The dashboard is at <http://localhost:5174> and sends API calls to port 7100.

The integration test runs every installable store app through `docker compose config` and Harbor's checks. It needs Docker and a synced copy of the app store:

```bash
HARBOR_CATALOG_CACHE=<catalog folder> .venv/bin/pytest -m integration tests/integration
```

</details>
