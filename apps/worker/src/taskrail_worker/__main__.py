"""Entry point: ``taskrail-worker``."""

import sys


def main() -> None:
    # Every handler process imports this module again, so the worker's own dependencies,
    # such as the database driver, are imported only when a worker is really started.
    from taskrail_worker.handlers import registry
    from taskrail_worker.service import run_worker

    sys.exit(run_worker(registry))


if __name__ == "__main__":
    main()
