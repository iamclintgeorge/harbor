from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from harbor.core.client import AgentClient
from harbor.core.errors import HarborError
from harbor.core.settings import Settings
from harbor.dev import DevServer, is_checkout
from harbor.services import SystemdServices

NAME_VERBS = ("status", "update")
SERVICE_VERBS = ("start", "stop")


def main(argv: list[str] | None = None) -> int:
    """`harbor <verb>`: a thin client over the agent socket. Needs root or the harbor group."""
    arguments = _parser().parse_args(argv)
    try:
        if arguments.verb in SERVICE_VERBS and not arguments.name:
            return getattr(_get_services(), arguments.verb)()
        client = AgentClient(Settings.load().agent.socket_path)
        if arguments.verb == "logs" and arguments.follow:
            return _follow(client, arguments)
        result = client.call(_get_verb(arguments), **_verb_args(arguments))
    except HarborError as error:
        print(f"error ({error.code}): {error.message}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    _print(arguments, result)
    if arguments.verb == "deploy":
        _warn_if_overcommitted(client)
    return 0


def _warn_if_overcommitted(client: AgentClient) -> None:
    budget = client.call("budget")
    if budget["overcommitted"]:
        print(
            f"Warning: your apps may ask for {budget['allocated_mb']} MB but share {budget['harbor_mb']} MB. "
            "If they all need it at once, the server stops one of them. Frappe is not affected.",
            file=sys.stderr,
        )


def _get_services() -> DevServer | SystemdServices:
    return DevServer() if is_checkout() else SystemdServices(Settings.load())


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="harbor")
    verbs = parser.add_subparsers(dest="verb", required=True)
    verbs.add_parser("ping", help="Agent and Docker status")
    verbs.add_parser("budget", help="Memory budget for apps")
    verbs.add_parser("list", help="Installed apps")
    verbs.add_parser("hardware", help="CPU, memory, GPU and swap of this server")
    verbs.add_parser("stats", help="Memory and CPU per app").add_argument("name", nargs="?")
    for verb in SERVICE_VERBS:
        service = verbs.add_parser(verb, help=f"{verb.capitalize()} Harbor, or one app")
        service.add_argument("name", nargs="?", help="An installed app; without it, Harbor itself")
    for verb in NAME_VERBS:
        verbs.add_parser(verb).add_argument("name")
    remove = verbs.add_parser("remove")
    remove.add_argument("name")
    remove.add_argument("--delete-data", action="store_true")
    logs = verbs.add_parser("logs", help="Container output")
    logs.add_argument("name")
    logs.add_argument("--service")
    logs.add_argument("--tail", type=int, default=200)
    logs.add_argument("-f", "--follow", action="store_true")
    backup = verbs.add_parser("backup", help="Snapshot an app, or every app with --all")
    backup.add_argument("name", nargs="?")
    backup.add_argument("--all", action="store_true")
    backup.add_argument("--no-stop", action="store_true", help="Keep the app running (may be inconsistent for databases)")
    backup.add_argument("--json", action="store_true", help="Print JSON, for scripts")
    restore = verbs.add_parser("restore", help="Put an app back to a snapshot")
    restore.add_argument("name")
    restore.add_argument("snapshot")
    snapshots = verbs.add_parser("snapshots", help="List snapshots")
    snapshots.add_argument("name", nargs="?")
    snapshots.add_argument("--json", action="store_true")
    deploy = verbs.add_parser("deploy", help="Deploy a compose file")
    deploy.add_argument("name")
    deploy.add_argument("compose_file", type=Path)
    deploy.add_argument("--env", action="append", default=[], metavar="KEY=VALUE")
    deploy.add_argument("--memory-mb", type=int)
    deploy.add_argument("--cpus", type=float)
    deploy.add_argument("--subdomain")
    deploy.add_argument("--proxy", metavar="SERVICE:PORT", help="Container port nginx forwards to")
    deploy.add_argument("--gpu", action="store_true", help="Give the main service the iGPU (/dev/dri)")
    return parser


def _get_verb(arguments: argparse.Namespace) -> str:
    if arguments.verb == "backup":
        return "snapshot_all" if arguments.all else "snapshot"
    return arguments.verb


def _verb_args(arguments: argparse.Namespace) -> dict:
    if arguments.verb == "deploy":
        return _deploy_args(arguments)
    if arguments.verb == "remove":
        return {"name": arguments.name, "delete_data": arguments.delete_data}
    if arguments.verb == "logs":
        return {"name": arguments.name, "tail": arguments.tail, **_service(arguments)}
    if arguments.verb == "backup":
        return _backup_args(arguments)
    if arguments.verb == "restore":
        return {"name": arguments.name, "snapshot": arguments.snapshot}
    if getattr(arguments, "name", None):
        return {"name": arguments.name}
    return {}


def _deploy_args(arguments: argparse.Namespace) -> dict:
    args = {
        "name": arguments.name,
        "compose": arguments.compose_file.read_text(),
        "env": dict(item.split("=", 1) for item in arguments.env),
    }
    if arguments.memory_mb is not None:
        args["memory_mb"] = arguments.memory_mb
    if arguments.cpus is not None:
        args["cpus"] = arguments.cpus
    if arguments.gpu:
        args["gpu"] = True
    if arguments.proxy:
        service, _, port = arguments.proxy.rpartition(":")
        args["proxy"] = {"service": service, "port": int(port)}
        args["subdomain"] = arguments.subdomain or arguments.name
    return args


def _backup_args(arguments: argparse.Namespace) -> dict:
    if bool(arguments.all) == bool(arguments.name):
        raise SystemExit("harbor backup: give an app name or --all")
    args = {"stop": not arguments.no_stop}
    if not arguments.all:
        args["name"] = arguments.name
    return args


def _service(arguments: argparse.Namespace) -> dict:
    return {"service": arguments.service} if arguments.service else {}


def _follow(client: AgentClient, arguments: argparse.Namespace) -> int:
    for event in client.stream("logs", follow=True, **_verb_args(arguments)):
        if event:
            print(event["line"], flush=True)
    return 0


def _print(arguments: argparse.Namespace, result: object) -> None:
    if arguments.verb == "logs":
        print("\n".join(result["lines"]))
    elif arguments.verb in {"backup", "snapshots"} and not arguments.json:
        rows = result if isinstance(result, list) else [result]
        for row in rows:
            print(row.get("path") or f"{row['name']}: {row['error']}")
    else:
        print(json.dumps(result, indent=2))


if __name__ == "__main__":
    raise SystemExit(main())
