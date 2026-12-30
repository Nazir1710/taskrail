"""The ``taskrail`` command. It needs the ``cli`` extra and does everything through the SDK."""

import sys


def main() -> None:
    try:
        from taskrail_sdk.cli.app import app
    except ModuleNotFoundError as exc:
        if exc.name != "typer":
            raise
        sys.stderr.write("the taskrail command needs its extra: install 'taskrail-sdk[cli]'\n")
        raise SystemExit(2) from None
    app()
