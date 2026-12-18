#!/usr/bin/env bash
set -euo pipefail

SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX=/opt/harbor
CONFIG_DIR=/etc/harbor
SYSTEMD_DIR=/etc/systemd/system
HARBOR_USER=harbor
COMMAND=/usr/local/bin/harbor
PILOT_URL=""
PILOT_PORT=""
PILOT_HOME=""
INSTALL_DOCKER=0
IMAGE=0

main() {
    parse_arguments "$@"
    require_root
    require_host
    ensure_docker
    create_user
    install_package
    write_config
    enable_nginx
    install_units
    allow_pilot_logs
    start_units
    install_command
    [ "$IMAGE" -eq 1 ] || "$PREFIX/venv/bin/harbor" start
}

parse_arguments() {
    while [ $# -gt 0 ]; do
        case "$1" in
            --pilot-url) PILOT_URL="$2"; shift 2 ;;
            --pilot-port) PILOT_PORT="$2"; shift 2 ;;
            --pilot-home) PILOT_HOME="$2"; shift 2 ;;
            --install-docker) INSTALL_DOCKER=1; shift ;;
            # Building an OS image: nothing is running here, so only install and enable.
            --image) IMAGE=1; shift ;;
            *) fail "Unknown option: $1" ;;
        esac
    done
}

require_root() {
    [ "$(id -u)" -eq 0 ] || fail "Run as root: sudo $0"
}

require_host() {
    command -v systemctl >/dev/null || fail "Harbor needs systemd."
    [ "$IMAGE" -eq 1 ] || [ -f /sys/fs/cgroup/cgroup.controllers ] || fail "Harbor needs cgroup v2 to cap app memory and CPU."
    python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || fail "Harbor needs Python 3.11 or newer."
    python3 -c 'import venv' 2>/dev/null || fail "Install python3-venv first."
    [ -f "$SOURCE_DIR/harbor/web/static/index.html" ] || fail "Build the dashboard first: (cd frontend && npm ci && npm run build)"
    command -v nginx >/dev/null || warn "nginx is missing: apps get IP:port only, no hostnames."
    command -v certbot >/dev/null || warn "certbot is missing: apps can't get HTTPS on your domain. Install it with: apt-get install certbot"
    command -v git >/dev/null || warn "git is missing: the app store can't sync. Install it with: apt-get install git"
    command -v avahi-publish >/dev/null || warn "avahi-publish is missing: no .local names. Install it with: apt-get install avahi-daemon avahi-utils"
}

ensure_docker() {
    if ! docker compose version >/dev/null 2>&1; then
        [ "$INSTALL_DOCKER" -eq 1 ] || fail "Docker with the compose plugin is missing. Rerun with --install-docker, or install Docker CE."
        install_docker_from_docker_repo
        systemctl enable --now docker
    fi
    [ "$IMAGE" -eq 0 ] || return 0
    local driver
    driver="$(docker info --format '{{.CgroupDriver}}')"
    [ "$driver" = "systemd" ] || fail "Docker uses the $driver cgroup driver; Harbor needs systemd (the default on cgroup v2)."
}

# Debian's own packages lack Compose v2 on bookworm, so use Docker's apt repository.
install_docker_from_docker_repo() {
    local codename
    codename="$(. /etc/os-release && echo "$VERSION_CODENAME")"
    apt-get update -q
    apt-get install -y -q ca-certificates curl
    install -d -m 0755 /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $codename stable" \
        > /etc/apt/sources.list.d/docker.list
    apt-get update -q
    apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-compose-plugin
}

create_user() {
    getent group "$HARBOR_USER" >/dev/null || groupadd --system "$HARBOR_USER"
    id -u "$HARBOR_USER" >/dev/null 2>&1 || useradd --system --gid "$HARBOR_USER" \
        --home-dir /var/lib/harbor-web --no-create-home --shell /usr/sbin/nologin "$HARBOR_USER"
    # Never add harbor to the docker group: that would be root. Only the agent touches Docker.
    if id -nG "$HARBOR_USER" | tr ' ' '\n' | grep -qx docker; then
        fail "The harbor user is in the docker group. Remove it: gpasswd -d harbor docker"
    fi
}

install_package() {
    [ -x "$PREFIX/venv/bin/python" ] || python3 -m venv "$PREFIX/venv"
    "$PREFIX/venv/bin/pip" install --quiet --upgrade pip
    "$PREFIX/venv/bin/pip" install --quiet --upgrade "$SOURCE_DIR[web]"
}

# A first install finds Pilot by itself. A rerun changes only what its options name.
write_config() {
    local config="$CONFIG_DIR/harbor.toml" changes=()
    install -d -m 0755 "$CONFIG_DIR"
    if [ ! -f "$config" ]; then
        PILOT_HOME="${PILOT_HOME:-$(find_pilot_home)}"
        [ -n "$PILOT_URL" ] || PILOT_PORT="${PILOT_PORT:-$(find_pilot_port)}"
    fi
    [ -z "$PILOT_PORT" ] || changes+=("web.pilot_admin_port=$PILOT_PORT" "web.pilot_admin_url=")
    [ -z "$PILOT_URL" ] || changes+=("web.pilot_admin_url=$PILOT_URL")
    [ -z "$PILOT_HOME" ] || changes+=("routing.nginx_lock_path=$PILOT_HOME/benches/.nginx.lock")
    "$PREFIX/venv/bin/python" -m harbor.core.config_file "$config" "${changes[@]}"
}

find_pilot_home() {
    local home
    for home in /home/frappe/pilot /home/*/pilot; do
        if [ -d "$home/benches" ]; then
            echo "$home"
            return
        fi
    done
    warn "No Pilot found under /home. Harbor needs it to sign in; rerun with --pilot-home when it is installed."
    echo /home/frappe/pilot
}

# admin.port of the first bench, or Pilot's default before any bench exists.
find_pilot_port() {
    "$PREFIX/venv/bin/python" - "$PILOT_HOME" <<'PYTHON'
import sys, tomllib
from pathlib import Path

benches = sorted(Path(sys.argv[1], "benches").glob("*/bench.toml"))
print(tomllib.loads(benches[0].read_text()).get("admin", {}).get("port", 7000) if benches else 7000)
PYTHON
}

# sudo only searches the system folders, so the command needs a link there.
install_command() {
    if [ -e "$COMMAND" ] && [ "$(readlink "$COMMAND")" != "$PREFIX/venv/bin/harbor" ]; then
        warn "$COMMAND is another program, so use $PREFIX/venv/bin/harbor."
        return
    fi
    ln -sfn "$PREFIX/venv/bin/harbor" "$COMMAND"
}

# Pilot's installer turns nginx off until a bench goes to production, but app hostnames need it now.
enable_nginx() {
    command -v nginx >/dev/null || return 0
    enable_unit nginx || warn "nginx did not start, so apps get IP:port only. See: journalctl -u nginx -n 50"
}

install_units() {
    install -m 0644 "$SOURCE_DIR/system/harbor-agent.service" "$SYSTEMD_DIR/harbor-agent.service"
    install -m 0644 "$SOURCE_DIR/system/harbor-web.service" "$SYSTEMD_DIR/harbor-web.service"
    install -m 0644 "$SOURCE_DIR/system/harbor-catalog.service" "$SYSTEMD_DIR/harbor-catalog.service"
    install -m 0644 "$SOURCE_DIR/system/harbor-catalog.timer" "$SYSTEMD_DIR/harbor-catalog.timer"
    # Installed off; Harbor's settings switch nightly snapshots on.
    install -m 0644 "$SOURCE_DIR/system/harbor-backup.service" "$SYSTEMD_DIR/harbor-backup.service"
    install -m 0644 "$SOURCE_DIR/system/harbor-backup.timer" "$SYSTEMD_DIR/harbor-backup.timer"
}

# nginx checks its whole config before each change, and for that it opens Pilot's log files for writing.
allow_pilot_logs() {
    local lock
    lock="$("$PREFIX/venv/bin/python" -c 'from harbor.core.settings import Settings; print(Settings.load("/etc/harbor/harbor.toml").routing.nginx_lock_path)')"
    install -d -m 0755 "$SYSTEMD_DIR/harbor-agent.service.d"
    printf '[Service]\nReadWritePaths=-%s\n' "${lock%/benches/*}" > "$SYSTEMD_DIR/harbor-agent.service.d/pilot.conf"
}

start_units() {
    enable_unit harbor-catalog.timer
    enable_unit harbor-agent.service
    enable_unit harbor-web.service
}

# Enable a unit and, except in an image build, run its current version.
enable_unit() {
    systemctl enable "$1"
    [ "$IMAGE" -eq 0 ] || return 0
    systemctl daemon-reload
    case "$1" in
        nginx) systemctl start "$1" ;;
        *) systemctl restart "$1" ;;
    esac
}

warn() {
    echo "Warning: $*" >&2
}

fail() {
    echo "Error: $*" >&2
    exit 1
}

main "$@"
