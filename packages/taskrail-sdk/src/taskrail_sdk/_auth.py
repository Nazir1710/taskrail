"""Finding the API key, and keeping it where it belongs."""

import ipaddress
import os
import re
from collections.abc import Generator
from pathlib import Path

import httpx

KEY_VARIABLE = "TASKRAIL_API_KEY"
KEY_FILE_VARIABLE = "TASKRAIL_API_KEY_FILE"

_KEY = re.compile(r"trk_[A-Za-z0-9_-]{43}")


class ApiKeyAuth(httpx.Auth):
    """Sends the key as a bearer token. The key does not show up in ``repr``."""

    def __init__(self, key: str) -> None:
        self._key = key

    def auth_flow(self, request: httpx.Request) -> Generator[httpx.Request, httpx.Response]:
        request.headers["Authorization"] = f"Bearer {self._key}"
        yield request


def key_auth(
    api_key: str | None, url: httpx.URL, *, allow_insecure_http: bool
) -> ApiKeyAuth | None:
    """Use the given key or the one from the environment. ``ValueError`` never contains it."""
    source = "api_key"
    if api_key is None:
        api_key, source = _from_environment()
    if api_key is None:
        return None
    if not _KEY.fullmatch(api_key):
        raise ValueError(f"{source} does not hold a TaskRail API key, which looks like trk_...")
    if url.scheme != "https" and not allow_insecure_http and not _is_loopback(url.host):
        raise ValueError(
            f"refusing to send an API key to {url.host} without encryption: use an https"
            " address, or allow_insecure_http on a network that you trust"
        )
    return ApiKeyAuth(api_key)


def _from_environment() -> tuple[str | None, str]:
    if key := os.environ.get(KEY_VARIABLE):
        return key.strip(), KEY_VARIABLE
    if path := os.environ.get(KEY_FILE_VARIABLE):
        try:
            return Path(path).read_text(encoding="ascii").strip(), KEY_FILE_VARIABLE
        except (OSError, UnicodeDecodeError) as error:
            raise ValueError(
                f"cannot read the file named by {KEY_FILE_VARIABLE} ({type(error).__name__})"
            ) from None
    return None, ""


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
