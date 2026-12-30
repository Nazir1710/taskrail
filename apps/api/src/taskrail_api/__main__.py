"""Entry point: ``taskrail-api``."""

import asyncio
from collections.abc import Callable
from socket import socket

import uvicorn
from fastapi import FastAPI

from taskrail_api.app import create_app
from taskrail_api.settings import ApiSettings
from taskrail_core.logs import configure_logging
from taskrail_core.telemetry.tracing import configure_tracing

SERVICE = "taskrail-api"


class Server(uvicorn.Server):
    """Ends the event streams before waiting for open requests to finish."""

    def __init__(
        self, app: FastAPI, settings: ApiSettings, *, stop_tracing: Callable[[], None]
    ) -> None:
        super().__init__(
            uvicorn.Config(
                app,
                host=settings.api_host,
                port=settings.api_port,
                timeout_graceful_shutdown=15,
                limit_concurrency=settings.api_max_concurrency,
                proxy_headers=bool(settings.trusted_proxies),
                forwarded_allow_ips=list(settings.trusted_proxies),
                server_header=False,
                # RequestContextMiddleware writes the access log, without query strings.
                access_log=False,
                log_config=None,
            )
        )
        self._app = app
        self._stop_tracing = stop_tracing

    async def shutdown(self, sockets: list[socket] | None = None) -> None:
        self._app.state.feed.close()
        await super().shutdown(sockets)
        # Here, because Uvicorn ends the process with the signal that stopped it.
        await asyncio.to_thread(self._stop_tracing)


def main() -> None:
    settings = ApiSettings()
    configure_logging(SERVICE, level=settings.log_level)
    stop_tracing = configure_tracing(settings, service=SERVICE)
    Server(create_app(settings), settings, stop_tracing=stop_tracing).run()


if __name__ == "__main__":
    main()
