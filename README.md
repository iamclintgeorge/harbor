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
- **Desktop apps** (Frappe Box only): programs such as Firefox open as native windows on the box's own screen
- **Apps share memory**: their limits may add up to more than there is. Harbor warns you, refuses new apps when memory is really full, and says so when an app ran out
- **Frappe goes first**: apps get only the CPU time Frappe leaves over, and an optional shared disk speed limit keeps database saves fast
- **Names instead of ports**: `whoami-box.local` on the local network, and `whoami.apps.example.com` over HTTPS with a Let's Encrypt certificate
- **Live usage and logs**: memory, CPU and container output for each app
- **Backups**: snapshot an app's settings, data folder and Docker volumes. A restore rolls back if the app doesn't start
- **Hardware support**: iGPU passthrough for media apps and zram on small servers (apps may move up to a quarter of their memory there)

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
sudo ./install.sh --install-docker
```

| Option | Meaning |
|---|---|
| `--pilot-home` | Where Pilot is installed, so Harbor and Pilot take turns changing nginx. Found by itself under `/home` |
| `--pilot-port` | `admin.port` from the `bench.toml` of the bench whose password you sign in with. Defaults to the first bench |
| `--pilot-url` | Only when Pilot's Admin is not on this server's loopback address |
| `--install-docker` | Install Docker from Docker's own apt repository if it is missing |
| `--image` | Building an OS image: install and enable everything, start nothing |

The installer waits until Harbor answers and prints its address. Sign in with your Pilot admin password. To change an option later, run the installer again with it; your other settings stay.

## Basic Usage

Deploy a compose file with a 256 MB cap and send its hostname to port 80 of the `whoami` service:

```bash
sudo harbor deploy whoami compose.yml --memory-mb 256 --proxy whoami:80
```

Common commands:

| Command | Purpose |
|---|---|
| `harbor start`, `harbor stop` | Start or stop Harbor itself. Installed apps keep running |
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
pilot_admin_port = 7000  # admin.port in the bench's bench.toml

[budget]
reserve_mb = 5632        # unset: the larger of 5.5 GB or 40% of RAM
default_app_mb = 512     # unset: chosen by the server's RAM
disk_mb_per_second = 0   # read and write speed all apps share; 0 means no limit

[routing]
nginx_lock_path = "/home/frappe/pilot/benches/.nginx.lock"
```

On a Frappe Box, set `desktop_domain = "box.localhost"` under `[routing]`. Each app then also answers at `<app>.box.localhost` on the box's own screen, and Box GUI opens the `desktop_url` that Harbor's API returns for it.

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

1. Harbor checks the app's name, variables and limits. It refuses the app if the running ones already use 85% of the memory apps share.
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

Start the agent, the API and the dashboard together, like `pilot start`:

```bash
.venv/bin/harbor start
```

The dashboard is at <http://localhost:5174>, and both it and the API reload when you change their code. Restart after changing the agent. Ctrl+C stops everything.

The first start writes `dev/harbor.toml`, which keeps all data in `dev/`. Set `HARBOR_CONFIG` to use another file. Deploying apps needs access to Docker: run it with `sudo`, and only the agent stays root. Memory and CPU caps also need `use_slices = true`.

The integration test runs every installable store app through `docker compose config` and Harbor's checks. It needs Docker and a synced copy of the app store:

```bash
HARBOR_CATALOG_CACHE=<catalog folder> .venv/bin/pytest -m integration tests/integration
```

</details>
