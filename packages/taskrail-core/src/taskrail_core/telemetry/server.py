"""A private HTTP listener for monitoring: ``/metrics`` and ``/healthz``.

It runs in a thread, so it still answers when the event loop of the process hangs, which is
exactly when ``/healthz`` has something to say. It has no authentication. Metrics hold no
payloads and no identifiers of jobs, but they do show how much work a deployment does.
"""

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from prometheus_client import CollectorRegistry, ProcessCollector
from prometheus_client.exposition import choose_encoder

from taskrail_core.settings import ServiceSettings

logger = logging.getLogger(__name__)


def new_registry() -> CollectorRegistry:
    registry = CollectorRegistry()
    ProcessCollector(registry=registry)
    return registry


@contextmanager
def operations_server(
    settings: ServiceSettings, registry: CollectorRegistry, *, healthy: Callable[[], bool]
) -> Iterator[int | None]:
    """Serve while the context is open. Yields the port, or ``None`` without a listener.

    That is the case if none is configured, and also if the port is taken: jobs matter more
    than their metrics. The missing target and a failing health check make it visible.
    """
    if settings.metrics_port is None:
        yield None
        return

    class Handler(BaseHTTPRequestHandler):
        # Ends connections that send nothing.
        timeout = 10

        def do_GET(self) -> None:
            path = self.path.partition("?")[0]
            if path == "/metrics":
                encode, content_type = choose_encoder(self.headers.get("Accept", ""))
                try:
                    body = encode(registry)
                except Exception as exc:
                    logger.error("metrics failed", extra={"error_type": type(exc).__name__})
                    self._send(500, "text/plain", b"metrics are unavailable\n")
                    return
                self._send(200, content_type, body)
            elif path == "/healthz":
                ok = healthy()
                self._send(200 if ok else 503, "text/plain", b"ok\n" if ok else b"unhealthy\n")
            else:
                self._send(404, "text/plain", b"not found\n")

        def _send(self, status: int, content_type: str, body: bytes) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    class Server(ThreadingHTTPServer):
        daemon_threads = True

        def handle_error(self, request: object, client_address: object) -> None:
            pass  # A scraper that hung up. The default prints a traceback.

    try:
        server = Server((settings.metrics_host, settings.metrics_port), Handler)
    except OSError as exc:
        logger.error(
            "metrics listener could not start",
            extra={"port": settings.metrics_port, "error_type": type(exc).__name__},
        )
        yield None
        return
    thread = threading.Thread(target=server.serve_forever, name="operations", daemon=True)
    thread.start()
    logger.info("metrics listener started", extra={"port": server.server_port})
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
