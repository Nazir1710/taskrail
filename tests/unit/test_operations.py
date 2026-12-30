"""Limits, settings and health of the processes, without a database."""

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr, ValidationError

from support import REPO_ROOT
from taskrail_api.limits import RateLimiter, UnprovenCredentials, client_network
from taskrail_api.settings import ApiSettings
from taskrail_core.logs import JsonFormatter, TelemetryNoiseFilter
from taskrail_core.settings import ServiceSettings
from taskrail_core.telemetry import tracing
from taskrail_maintenance import metrics

URL = SecretStr("postgresql+psycopg://user:hunter2@127.0.0.1:1/none")


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [1000.0]
    monkeypatch.setattr("time.monotonic", lambda: now[0])
    return now


def test_a_bucket_allows_a_burst_and_then_the_rate(clock: list[float]) -> None:
    limiter = RateLimiter(per_second=2, burst=3)
    assert [limiter.acquire("a") for _ in range(4)] == [None, None, None, 1]
    assert limiter.acquire("b") is None
    clock[0] += 0.5
    assert [limiter.acquire("a"), limiter.acquire("a")] == [None, 1]
    clock[0] += 3600
    assert [limiter.acquire("a") for _ in range(4)] == [None, None, None, 1]
    assert [RateLimiter(per_second=0, burst=1).acquire("a") for _ in range(9)] == [None] * 9


def test_a_limiter_does_not_grow_without_bound(
    clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(RateLimiter, "_MAX_KEYS", 3)
    limiter = RateLimiter(per_second=1, burst=1)
    for caller in range(10):
        limiter.acquire(caller)
    assert len(limiter._buckets) == 3


def test_wrong_credentials_stop_being_looked_up_but_proven_ones_do_not(clock: list[float]) -> None:
    guard = UnprovenCredentials(failures_per_minute=2, lookups_per_second=100)
    guard.succeeded("at work")
    for guess in ("1", "2"):
        assert guard.admit(guess, "192.0.2.1") is None
        guard.failed(guess, "192.0.2.1")
    assert guard.admit("3", "192.0.2.1") == 30
    # Looking does not make the wait longer, and nobody else has to wait.
    assert guard.admit("4", "192.0.2.1") == 30
    assert guard.admit("5", "192.0.2.2") is None
    assert guard.admit("at work", "192.0.2.1") is None
    clock[0] += 30
    assert guard.admit("6", "192.0.2.1") is None
    # A revoked credential loses its privilege with the first refusal, any other after a while.
    guard.failed("at work", "192.0.2.1")
    assert guard.admit("at work", "192.0.2.1") == 30


def test_many_addresses_together_cannot_exceed_the_lookup_rate(clock: list[float]) -> None:
    guard = UnprovenCredentials(failures_per_minute=60, lookups_per_second=5)
    guard.succeeded("at work")
    admitted = [guard.admit(str(n), f"198.51.100.{n}") for n in range(100)]
    assert admitted.count(None) == 10  # one burst
    assert guard.admit("at work", "192.0.2.1") is None
    clock[0] += 601
    assert guard.admit("at work", "192.0.2.1") is None  # Now one of the unproven, but in time.


def test_memory_for_credentials_is_bounded(
    clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(UnprovenCredentials, "_MAX_PROVEN", 3)
    monkeypatch.setattr(RateLimiter, "_MAX_KEYS", 3)
    guard = UnprovenCredentials(failures_per_minute=1, lookups_per_second=0)
    for number in range(10):
        guard.succeeded(f"good {number}")
        guard.failed(f"bad {number}", f"192.0.2.{number}")
    assert (len(guard._proven), len(guard._failures._buckets)) == (3, 3)


@pytest.mark.parametrize(
    ("address", "expected"),
    [
        ("192.0.2.7", "192.0.2.7"),
        ("::ffff:192.0.2.7", "192.0.2.7"),
        ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
        ("2001:db8:1:2::ffff", "2001:db8:1:2::/64"),
        ("testclient", "testclient"),
        (None, None),
    ],
)
def test_an_ipv6_network_counts_as_one_client(address: str | None, expected: str | None) -> None:
    assert client_network(address) == expected


def test_a_hanging_loop_is_unhealthy_and_a_failing_one_is_not(
    clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(metrics, "_last_progress", {})
    # Also a loop that hangs in its first pass.
    metrics.note_progress("reaper")
    metrics.note_progress("scheduler")
    assert metrics.is_healthy(5)
    clock[0] += 100
    metrics.note_pass("reaper", failed=True)
    assert metrics.is_healthy(5)
    clock[0] += 100
    metrics.note_pass("reaper")
    assert not metrics.is_healthy(5)


@pytest.mark.parametrize("proxies", [["0.0.0.0/0"], ["::/0"], ["proxy.internal"], ["*"]])
def test_not_everybody_can_be_a_trusted_proxy(proxies: list[str]) -> None:
    with pytest.raises(ValidationError):
        ApiSettings.model_validate({"database_url": URL, "trusted_proxies": proxies})


@pytest.mark.parametrize(
    "endpoint", ["collector:4318", "ftp://x/y", "http://me:s3cret@x/v1/traces"]
)
def test_unusable_collector_addresses_are_refused(endpoint: str) -> None:
    with pytest.raises(ValidationError) as caught:
        ServiceSettings.model_validate({"database_url": URL, "otlp_traces_endpoint": endpoint})
    assert "s3cret" not in str(caught.value)


def test_nothing_is_exposed_by_default() -> None:
    settings = ApiSettings(database_url=URL)
    assert (settings.api_host, settings.metrics_host) == ("127.0.0.1", "127.0.0.1")
    assert settings.metrics_port is None
    assert settings.otlp_traces_endpoint is None
    assert not settings.api_docs
    assert settings.trusted_proxies == ()


def test_local_demo_client_refuses_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(REPO_ROOT / "deploy"))
    from smoke_test import read_local_json

    paths: list[str] = []

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            paths.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()

    with ThreadingHTTPServer(("127.0.0.1", 0), Redirect) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            request = Request(f"http://127.0.0.1:{server.server_port}/original")
            with pytest.raises(HTTPError) as response:
                read_local_json(request, timeout=3)
            assert response.value.code == 302
            response.value.close()
        finally:
            server.shutdown()
            thread.join()
    assert paths == ["/original"]


def _record(message: str, name: str = "taskrail", **extra: object) -> logging.LogRecord:
    return logging.getLogger(name).makeRecord(
        name, logging.ERROR, __file__, 1, message, (), None, extra=extra
    )


def test_keys_and_tokens_are_removed_from_diagnostics(monkeypatch: pytest.MonkeyPatch) -> None:
    key, token = "trk_" + "k" * 43, "trs_" + "t" * 43
    line = JsonFormatter().format(_record(f"bad header Bearer {key}", cookie={"value": token}))
    assert key[4:] not in line
    assert token[4:] not in line
    assert "trk_[redacted]" in line
    # Words that only look alike stay.
    assert "strk_abcdefghijk" in JsonFormatter().format(_record("strk_abcdefghijk"))

    exporter = InMemorySpanExporter()
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(tracing, "_tracer", provider.get_tracer(__name__))
    try:
        with tracing.traced(f"diagnostic {key}", {"description": token}):
            pass
        (span,) = exporter.get_finished_spans()
        assert span.name == "diagnostic trk_[redacted]"
        assert span.attributes == {"description": "trs_[redacted]"}
    finally:
        provider.shutdown()


def test_terminal_colors_of_uvicorn_stay_out_of_log_lines() -> None:
    line = JsonFormatter().format(_record("started", color_message="\x1b[36mstarted\x1b[0m"))
    assert json.loads(line)["message"] == "started"
    assert "color_message" not in line


def test_repeated_messages_of_the_exporter_are_dropped(clock: list[float]) -> None:
    noise = TelemetryNoiseFilter()
    exporter = "opentelemetry.exporter"
    assert [noise.filter(_record("failed", exporter)) for _ in range(3)] == [True, False, False]
    assert [noise.filter(_record("job failed")) for _ in range(3)] == [True, True, True]
    clock[0] += 61
    assert noise.filter(_record("failed", exporter))
