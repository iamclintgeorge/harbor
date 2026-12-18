from __future__ import annotations

import logging
import signal
import sys
import threading
import time

from harbor.agent.harbor import Harbor
from harbor.agent.server import AgentServer
from harbor.agent.verbs import Dispatcher
from harbor.core.settings import Settings

MDNS_REFRESH_SECONDS = 60


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stdout)
    settings = Settings.load()
    harbor = Harbor(settings)
    harbor.prepare()
    threading.Thread(target=refresh_mdns, args=(harbor,), daemon=True).start()
    server = AgentServer(settings.agent.socket_path, Dispatcher(harbor), settings.agent.web_user)
    # shutdown() waits for serve_forever(), so it must not run on the serving thread.
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    logging.getLogger("harbor.agent").info("listening on %s", settings.agent.socket_path)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        harbor.router.avahi.stop_all()


def refresh_mdns(harbor: Harbor) -> None:
    """Republish .local names when the LAN IP changes; avahi's file holds a fixed address."""
    while True:
        time.sleep(MDNS_REFRESH_SECONDS)
        try:
            harbor.router.publish_mdns(harbor.get_deployments())
        except Exception:
            logging.getLogger("harbor.agent").exception("mDNS refresh failed")


if __name__ == "__main__":
    main()
