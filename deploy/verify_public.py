"""Try to get around the ingress of a running public stack, and check that nothing does.

    python deploy/verify_public.py HOST --ca-file CERT [--https-port 443] [--http-port 80]

HOST is TASKRAIL_PUBLIC_HOST and has to resolve to this computer. Needs Docker, the Compose
project started with deploy/compose.public.yaml, and the key of an administrator in
TASKRAIL_API_KEY. It uses up the limits for its own address, so do not run it against a stack
that others are using. Takes about a minute. Standard library only.
"""

import argparse
import json
import os
import socket
import ssl
import subprocess
import sys
import time
import warnings
from collections import Counter
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from http.client import HTTPConnection, HTTPSConnection
from typing import Any

from smoke_test import check

SESSION = "/api/v1/session"
SPOOFED = "203.0.113.77"

# Runs in a service's container with that service's own credentials.
PROBE = """
import os, psycopg
url = os.environ["TASKRAIL_DATABASE_URL"].replace("+psycopg", "")
with psycopg.connect(url, autocommit=True) as connection:
    for statement in {statements!r}:
        try:
            connection.execute(statement)
            print("allowed", statement)
        except psycopg.errors.InsufficientPrivilege:
            print("refused")
"""
SCHEMA_CHANGES = (
    "CREATE TABLE intruder (id int)",
    "ALTER TABLE jobs DISABLE TRIGGER ALL",
    "DROP TABLE job_attempts",
    "DELETE FROM execution_events",
    "CREATE ROLE intruder",
)


class Reply:
    def __init__(self, status: int, headers: list[tuple[str, str]], body: bytes) -> None:
        self.status = status
        self.headers = {name.lower(): value for name, value in headers}
        self.body = body


class Ingress:
    def __init__(self, arguments: argparse.Namespace) -> None:
        self.host: str = arguments.host
        self.port: int = arguments.https_port
        self.http_port: int = arguments.http_port
        self.origin = f"https://{self.host}" + (f":{self.port}" if self.port != 443 else "")
        self.trust = ssl.create_default_context(cafile=arguments.ca_file)

    def request(
        self,
        path: str,
        method: str = "GET",
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> Reply:
        connection = HTTPSConnection(self.host, self.port, timeout=15, context=self.trust)
        return self._answer(connection, path, method, body, headers)

    def plain(self, path: str) -> Reply:
        return self._answer(HTTPConnection(self.host, self.http_port, timeout=15), path)

    @staticmethod
    def _answer(
        connection: HTTPConnection,
        path: str,
        method: str = "GET",
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> Reply:
        try:
            named = {name.replace("_", "-"): value for name, value in (headers or {}).items()}
            connection.request(method, path, body, named)
            response = connection.getresponse()
            return Reply(response.status, response.getheaders(), response.read())
        finally:
            connection.close()

    def handshake(self, name: str, version: ssl.TLSVersion | None = None) -> str:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        if version is not None:
            context.set_ciphers("ALL:@SECLEVEL=0")
            with warnings.catch_warnings(action="ignore", category=DeprecationWarning):
                context.minimum_version = context.maximum_version = version
        try:
            with (
                socket.create_connection((self.host, self.port), timeout=10) as raw,
                context.wrap_socket(raw, server_hostname=name) as secured,
            ):
                return str(secured.version())
        except (ssl.SSLError, ConnectionError):
            return "refused"

    def sign_in(self, key: str, **headers: str) -> Reply:
        body = json.dumps({"api_key": key}).encode()
        sent = {"Origin": self.origin, "Content-Type": "application/json", **headers}
        return self.request(SESSION, "POST", body, sent)


def docker(*arguments: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["docker", *arguments],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    return done.stdout


class Project:
    def __init__(self, name: str) -> None:
        self.filter = ("--filter", f"label=com.docker.compose.project={name}")
        ids = docker("ps", "--quiet", *self.filter).split()
        if not ids:
            raise SystemExit(f"Compose project {name!r} is not running")
        self.containers: list[dict[str, Any]] = json.loads(docker("inspect", *ids))

    def services(self, *names: str) -> Iterable[tuple[str, dict[str, Any]]]:
        for container in self.containers:
            service = container["Config"]["Labels"]["com.docker.compose.service"]
            if not names or service in names:
                yield service, container

    def published(self) -> dict[str, set[str]]:
        found: dict[str, set[str]] = {}
        for service, container in self.services():
            for bindings in (container["NetworkSettings"]["Ports"] or {}).values():
                for binding in bindings or []:
                    found.setdefault(service, set()).add(binding["HostIp"])
        return found


def check_isolation(project: Project) -> None:
    published = project.published()
    monitoring = {name: published.pop(name, set()) for name in ("prometheus", "grafana")}
    check("only the ingress has public ports", set(published), {"ingress"})
    check(
        "monitoring listens on loopback only",
        set().union(*monitoring.values()) - {"127.0.0.1"},
        set(),
    )
    for service, container in project.services("api", "dashboard", "db", "maintenance"):
        networks = json.loads(
            docker("network", "inspect", *container["NetworkSettings"]["Networks"])
        )
        check(f"{service} has no route out", all(item["Internal"] for item in networks), True)
    for service, container in project.services(
        "ingress", "api", "dashboard", "worker", "maintenance"
    ):
        host, user = container["HostConfig"], container["Config"]["User"]
        hardened = (
            host["ReadonlyRootfs"]
            and host["CapDrop"] == ["ALL"]
            and "no-new-privileges:true" in host["SecurityOpt"]
            and user not in ("", "0", "root")
            and host["Memory"] > 0
            and host["PidsLimit"] > 0
        )
        check(f"{service} runs unprivileged, read-only and bounded", hardened, True)


def check_database_roles(project: Project) -> None:
    for service, container in project.services("api", "worker", "maintenance"):
        statements: tuple[str, ...] = SCHEMA_CHANGES
        if service != "api":
            statements += ("SELECT * FROM api_credentials", "SELECT * FROM browser_sessions")
        probe = PROBE.format(statements=statements)
        answers = docker("exec", container["Id"], "python", "-c", probe).splitlines()
        check(f"{service} cannot use the schema or other data", set(answers), {"refused"})


def check_transport(ingress: Ingress) -> None:
    redirect = ingress.plain("/jobs?state=READY")
    check(
        "plain HTTP only redirects pages",
        (redirect.status, redirect.headers.get("location")),
        (301, f"{ingress.origin}/jobs?state=READY"),
    )
    check("plain HTTP is no way to the API", ingress.plain("/api/v1/jobs").status, 403)
    check("TLS 1.3", ingress.handshake(ingress.host, ssl.TLSVersion.TLSv1_3), "TLSv1.3")
    check("TLS 1.2", ingress.handshake(ingress.host, ssl.TLSVersion.TLSv1_2), "TLSv1.2")
    check("TLS 1.1 is refused", ingress.handshake(ingress.host, ssl.TLSVersion.TLSv1_1), "refused")
    check("no certificate for other names", ingress.handshake("other.example"), "refused")
    check(
        "no answer for another Host",
        ingress.request("/", headers={"Host": "other.example"}).status,
        421,
    )
    page = ingress.request("/")
    check("the dashboard answers", page.status, 200)
    check("HSTS", page.headers.get("strict-transport-security"), "max-age=31536000")
    check("content security policy", "content-security-policy" in page.headers, True)


def check_hidden_pages(ingress: Ingress) -> None:
    for path in ("/docs", "/openapi.json", "/metrics", "/healthz"):
        check(f"{path} is not public", ingress.request(path).status, 404)
    check("the API is closed to strangers", ingress.request("/api/v1/jobs").status, 401)
    huge = ingress.request("/api/v1/jobs", "POST", b"x" * (1024 * 1024 + 1))
    check("a large body is refused", huge.status, 413)


def check_client_address(ingress: Ingress, project: Project) -> None:
    """Forwarding headers of a client must not reach the API as the truth."""
    marker = "do-not-log-this"
    ingress.request(f"/api/v1/jobs?note={marker}")
    lies = {
        "X_Forwarded_For": SPOOFED,
        "X_Forwarded_Proto": "http",
        "X_Forwarded_Host": "evil.example",
        "X_Real_IP": SPOOFED,
        "Forwarded": f"for={SPOOFED};proto=http",
    }
    reply = ingress.sign_in("trk_" + "0" * 43, **lies)
    # 403 https_required if the API had believed X-Forwarded-Proto, 403 cross_site_request if
    # it had not believed the ingress.
    check("a wrong key is refused, not the transport", reply.status, 401)
    time.sleep(1)
    logs = "".join(
        docker("logs", container["Id"]) + _errors(container["Id"])
        for _, container in project.services("api", "ingress")
    )
    check("the request reached the log", reply.headers["x-request-id"] in logs, True)
    check("the spoofed address did not", SPOOFED in logs, False)
    check("nor did the URL of another request", marker in logs, False)
    for _, container in project.services("ingress"):
        check(
            "ingress error logs omit request lines", 'request: "' in _errors(container["Id"]), False
        )


def _errors(container: str) -> str:
    return subprocess.run(  # noqa: S603
        ["docker", "logs", container],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    ).stderr


def check_session(ingress: Ingress, key: str) -> None:
    reply = ingress.sign_in(key)
    cookie = reply.headers.get("set-cookie", "")
    check("signing in over HTTPS", reply.status, 200)
    attributes = {"Secure", "HttpOnly", "SameSite=strict", "Path=/"}
    parts = {part.strip() for part in cookie.split(";")[1:]}
    check(
        "the cookie is bound to the host",
        cookie.startswith("__Host-taskrail_session=") and attributes <= parts,
        True,
    )
    session = {"Cookie": cookie.partition(";")[0]}
    check("the session works", ingress.request("/api/v1/jobs", headers=session).status, 200)
    foreign = ingress.request(
        SESSION, "DELETE", headers={"Origin": "https://evil.example", **session}
    )
    check("another site cannot end it", foreign.status, 403)
    own = ingress.request(SESSION, "DELETE", headers={"Origin": ingress.origin, **session})
    check("signing out", own.status, 204)
    check("the session is over", ingress.request("/api/v1/jobs", headers=session).status, 401)


def check_limits(ingress: Ingress, key: str) -> None:
    authorization = {"Authorization": f"Bearer {key}"}
    working = ingress.request("/api/v1/tasks", headers=authorization)
    check("a client at work", working.status, 200)
    with ThreadPoolExecutor(16) as pool:
        # A new forged address each time must not buy new attempts.
        attempts = Counter(
            pool.map(
                lambda n: (
                    ingress.sign_in("trk_" + "1" * 43, X_Forwarded_For=f"198.51.100.{n}").status
                ),
                range(60),
            )
        )
        check("sign-in attempts are limited", attempts[401] > 0 and attempts[429] >= 30, True)
        flood = Counter(pool.map(lambda _: ingress.request("/api/v1/jobs").status, range(400)))
        check("anonymous requests are limited", set(flood) == {401, 429}, True)
        # Each API replica counts failures itself, so this is enough for several of them.
        guesses = Counter(
            pool.map(
                lambda n: (
                    ingress.request(
                        "/api/v1/jobs", headers={"Authorization": f"Bearer trk_{n:043d}"}
                    ).status
                ),
                range(600),
            )
        )
        check("guessed keys stop being looked up", guesses[429] >= 100, True)
    working = ingress.request("/api/v1/tasks", headers=authorization)
    check("the client at work is not affected", working.status, 200)
    sys.stdout.write(
        f"    answers: anonymous {dict(flood)}, sign-in {dict(attempts)}, keys {dict(guesses)}\n"
    )


def check_slow_client(ingress: Ingress) -> None:
    started = time.monotonic()
    with (
        socket.create_connection((ingress.host, ingress.port), timeout=30) as raw,
        ingress.trust.wrap_socket(raw, server_hostname=ingress.host) as secured,
    ):
        secured.sendall(b"GET / HTTP/1.1\r\nHost: ")
        # Raises TimeoutError if the connection stays open.
        with suppress(ssl.SSLError, ConnectionError):
            check("a client that sends slowly gets no answer", secured.recv(100), b"")
    check("and is cut off after about ten seconds", 5 < time.monotonic() - started < 20, True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.partition("\n")[0] if __doc__ else None)
    parser.add_argument("host")
    parser.add_argument("--ca-file", help="certificate to trust, if no public authority signed it")
    parser.add_argument("--https-port", type=int, default=443)
    parser.add_argument("--http-port", type=int, default=80)
    parser.add_argument("--project", default=os.environ.get("COMPOSE_PROJECT_NAME", "taskrail"))
    arguments = parser.parse_args()
    key = os.environ.get("TASKRAIL_API_KEY")
    if not key:
        raise SystemExit("set TASKRAIL_API_KEY to the key of an administrator")
    ingress, project = Ingress(arguments), Project(arguments.project)
    check_isolation(project)
    check_database_roles(project)
    check_transport(ingress)
    check_hidden_pages(ingress)
    check_client_address(ingress, project)
    check_session(ingress, key)
    check_slow_client(ingress)
    check_limits(ingress, key)


if __name__ == "__main__":
    main()
