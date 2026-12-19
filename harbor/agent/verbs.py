from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from harbor.agent.harbor import DeployRequest, Harbor
from harbor.agent.stream import Stream
from harbor.core import protocol
from harbor.core.errors import HarborError, Invalid, Unavailable

DEFAULT_LOG_TAIL = 200
# Without cgroup v2 Harbor can't cap apps, so only these answer.
CGROUP_V1_VERBS = frozenset({"ping", "hardware", "settings_get"})
MAX_LOG_TAIL = 2000


@dataclass(frozen=True)
class Arg:
    kind: type | tuple[type, ...]
    required: bool = False


class Verb:
    """One allow-listed action. `args` is the full schema: unknown keys and wrong types are refused."""

    name: ClassVar[str]
    args: ClassVar[dict[str, Arg]] = {}

    def run(self, harbor: Harbor, args: dict) -> object:
        raise NotImplementedError


class Ping(Verb):
    name = "ping"

    def run(self, harbor, args):
        return harbor.get_info()


class Budget(Verb):
    name = "budget"

    def run(self, harbor, args):
        return harbor.get_budget()


class List(Verb):
    name = "list"

    def run(self, harbor, args):
        return [harbor.get_status(deployment) for deployment in harbor.get_deployments()]


class Status(Verb):
    name = "status"
    args: ClassVar = {"name": Arg(str, required=True)}

    def run(self, harbor, args):
        return harbor.get_status(harbor.get_existing_deployment(args["name"]), detail=True)


class Deploy(Verb):
    name = "deploy"
    args: ClassVar = {
        "name": Arg(str, required=True),
        "compose": Arg(str, required=True),
        "env": Arg(dict),
        "memory_mb": Arg(int),
        "cpus": Arg((int, float)),
        "subdomain": Arg(str),
        "proxy": Arg(dict),
        "validate_only": Arg(bool),
        "files": Arg(list),
        "source": Arg(dict),
        "data_owner": Arg(dict),
        "gpu": Arg(bool),
    }

    def run(self, harbor, args):
        defaults = harbor.settings.budget
        request = DeployRequest(
            name=args["name"],
            compose=args["compose"],
            env=args.get("env") or {},
            memory_mb=args.get("memory_mb", harbor.budget.default_app_mb),
            cpus=float(args.get("cpus", defaults.default_app_cpus)),
            subdomain=args.get("subdomain") or None,
            proxy=args.get("proxy") or None,
            files=args.get("files"),
            source=args.get("source"),
            data_owner=args.get("data_owner"),
            gpu=args.get("gpu", False),
        )
        if args.get("validate_only"):
            return harbor.validate(request)
        return harbor.deploy(request)


class Lifecycle(Verb):
    args: ClassVar = {"name": Arg(str, required=True)}
    command: ClassVar[str]

    def run(self, harbor, args):
        deployment = harbor.get_existing_deployment(args["name"])
        harbor.run_locked(deployment.name, lambda: deployment.run(self.command))
        return harbor.get_status(deployment)


class Start(Lifecycle):
    name = "start"
    command = "start"


class Stop(Lifecycle):
    name = "stop"
    command = "stop"


class Remove(Verb):
    name = "remove"
    args: ClassVar = {"name": Arg(str, required=True), "delete_data": Arg(bool)}

    def run(self, harbor, args):
        return harbor.remove(args["name"], args.get("delete_data", False))


class RouteSet(Verb):
    """Put an app on the public domain, or take it off. Turning it on starts certificate issuing."""

    name = "route_set"
    args: ClassVar = {"name": Arg(str, required=True), "public": Arg(bool, required=True)}

    def run(self, harbor, args):
        return harbor.public.set_app(args["name"], args["public"])


class CertStatus(Verb):
    name = "cert_status"
    args: ClassVar = {"name": Arg(str, required=True)}

    def run(self, harbor, args):
        return harbor.public.get_app_status(args["name"])


class HardwareInfo(Verb):
    name = "hardware"

    def run(self, harbor, args):
        return harbor.hardware.get_info()


class HardwareSet(Verb):
    """Turn GPU passthrough on or off for one app; the app is recreated."""

    name = "hardware_set"
    args: ClassVar = {"name": Arg(str, required=True), "gpu": Arg(bool, required=True)}

    def run(self, harbor, args):
        return harbor.set_gpu(args["name"], args["gpu"])


class ZramEnable(Verb):
    name = "zram_enable"
    args: ClassVar = {"size_percent": Arg(int), "algorithm": Arg(str)}

    def run(self, harbor, args):
        info = harbor.hardware.enable_zram(args.get("size_percent", 50), args.get("algorithm", "zstd"))
        harbor.apply_limits()
        return info


class ZramDisable(Verb):
    name = "zram_disable"

    def run(self, harbor, args):
        info = harbor.hardware.disable_zram()
        harbor.apply_limits()
        return info


class Snapshot(Verb):
    """Archive one app (stopped for consistency unless stop is false) and print the tarball's path."""

    name = "snapshot"
    args: ClassVar = {"name": Arg(str, required=True), "stop": Arg(bool)}

    def run(self, harbor, args):
        return harbor.backups.create(args["name"], args.get("stop", True))


class SnapshotAll(Verb):
    name = "snapshot_all"
    args: ClassVar = {"stop": Arg(bool)}

    def run(self, harbor, args):
        return harbor.backups.create_all(args.get("stop", True))


class Snapshots(Verb):
    name = "snapshots"
    args: ClassVar = {"name": Arg(str)}

    def run(self, harbor, args):
        name = args.get("name")
        return harbor.backups.list(harbor.deployment(name).name if name else None)


class Restore(Verb):
    name = "restore"
    args: ClassVar = {"name": Arg(str, required=True), "snapshot": Arg(str, required=True)}

    def run(self, harbor, args):
        return harbor.backups.restore(harbor.deployment(args["name"]).name, args["snapshot"])


class SnapshotDelete(Verb):
    name = "snapshot_delete"
    args: ClassVar = {"snapshot": Arg(str, required=True)}

    def run(self, harbor, args):
        return harbor.backups.delete(args["snapshot"])


class Stats(Verb):
    name = "stats"
    args: ClassVar = {"name": Arg(str), "containers": Arg(bool)}

    def run(self, harbor, args):
        if args.get("containers"):
            if not args.get("name"):
                raise Invalid("bad_args", "Per-container stats need an app name.")
            return harbor.get_container_stats(args["name"])
        return harbor.get_stats(args.get("name"))


class Logs(Verb):
    name = "logs"
    args: ClassVar = {
        "name": Arg(str, required=True),
        "service": Arg(str),
        "tail": Arg(int),
        "follow": Arg(bool),
    }

    def run(self, harbor, args):
        tail = args.get("tail", DEFAULT_LOG_TAIL)
        if not 0 <= tail <= MAX_LOG_TAIL:
            raise Invalid("bad_args", f"tail must be between 0 and {MAX_LOG_TAIL}.")
        return harbor.get_logs(args["name"], args.get("service") or None, tail, args.get("follow", False))


class Update(Verb):
    name = "update"
    args: ClassVar = {"name": Arg(str, required=True)}

    def run(self, harbor, args):
        return harbor.update(args["name"])


class SettingsGet(Verb):
    name = "settings_get"

    def run(self, harbor, args):
        return harbor.get_settings()


class SettingsSet(Verb):
    name = "settings_set"
    args: ClassVar = {
        "lan_name": Arg(str),
        "lan_enabled": Arg(bool),
        "hostname_style": Arg(str),
        "storage_roots": Arg(list),
        "base_domain": Arg(str),
        "letsencrypt_email": Arg(str),
        "dashboard_public": Arg(bool),
        "backup_keep": Arg(int),
        "backup_nightly": Arg(bool),
    }

    def run(self, harbor, args):
        return harbor.update_settings(args)


class RouteApply(Verb):
    """Rewrite one app's vhost and .local name from its harbor.toml, to repair a hand-edited host."""

    name = "route_apply"
    args: ClassVar = {"name": Arg(str, required=True)}

    def run(self, harbor, args):
        deployment = harbor.get_existing_deployment(args["name"])
        harbor.router.apply(deployment.config)
        harbor.router.publish_mdns(harbor.get_deployments())
        return harbor.get_status(deployment)


class RouteRemove(Verb):
    name = "route_remove"
    args: ClassVar = {"name": Arg(str, required=True)}

    def run(self, harbor, args):
        deployment = harbor.get_existing_deployment(args["name"])
        harbor.router.remove(deployment.name)
        return {"name": deployment.name, "routed": False}


class DesktopList(Verb):
    """Programs that can open on this server's own screen."""

    name = "desktop_list"

    def run(self, harbor, args):
        return harbor.desktop_apps.get_status()


class DesktopOpen(Verb):
    name = "desktop_open"
    args: ClassVar = {"name": Arg(str, required=True)}

    def run(self, harbor, args):
        return harbor.desktop_apps.open(args["name"])


class DesktopHide(Verb):
    name = "desktop_hide"

    def run(self, harbor, args):
        return harbor.desktop_apps.hide_all()


class DesktopClose(Verb):
    name = "desktop_close"

    def run(self, harbor, args):
        return harbor.desktop_apps.close_all()


VERBS: dict[str, Verb] = {
    verb.name: verb
    for verb in (
        Ping(),
        Budget(),
        List(),
        Status(),
        Deploy(),
        Start(),
        Stop(),
        Remove(),
        SettingsGet(),
        SettingsSet(),
        RouteApply(),
        RouteRemove(),
        RouteSet(),
        CertStatus(),
        HardwareInfo(),
        HardwareSet(),
        ZramEnable(),
        ZramDisable(),
        Snapshot(),
        SnapshotAll(),
        Snapshots(),
        Restore(),
        SnapshotDelete(),
        Stats(),
        Logs(),
        Update(),
        DesktopList(),
        DesktopOpen(),
        DesktopHide(),
        DesktopClose(),
    )
}


class Dispatcher:
    def __init__(self, harbor: Harbor, verbs: dict[str, Verb] = VERBS):
        self.harbor = harbor
        self.verbs = verbs

    def dispatch(self, message: dict) -> dict | Stream:
        try:
            verb, args = self._parse(message)
            if self.harbor.host.cgroup_version != 2 and verb.name not in CGROUP_V1_VERBS:
                raise Unavailable(
                    "cgroup_v2_required", "This server uses cgroup v1. Harbor needs cgroup v2 to cap app resources."
                )
            result = verb.run(self.harbor, args)
        except HarborError as error:
            return protocol.failure(error)
        return result if isinstance(result, Stream) else protocol.success(result)

    def _parse(self, message: dict) -> tuple[Verb, dict]:
        verb = self.verbs.get(message.get("verb"))
        if verb is None:
            raise Invalid("unknown_verb", f"Unknown verb {message.get('verb')!r}.")
        args = message.get("args") or {}
        if not isinstance(args, dict):
            raise Invalid("bad_args", "args must be an object.")
        _check_args(verb, args)
        return verb, args


def _check_args(verb: Verb, args: dict) -> None:
    unknown = set(args) - set(verb.args)
    if unknown:
        raise Invalid("bad_args", f"{verb.name} does not take {', '.join(sorted(unknown))}.")
    for key, spec in verb.args.items():
        if key not in args:
            if spec.required:
                raise Invalid("bad_args", f"{verb.name} needs {key}.")
            continue
        value = args[key]
        # bool is an int subclass; only accept it where the schema asks for bool.
        if not isinstance(value, spec.kind) or (isinstance(value, bool) and spec.kind is not bool):
            raise Invalid("bad_args", f"{key} has the wrong type.")
