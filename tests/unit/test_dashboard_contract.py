"""The dashboard's types are generated from apps/dashboard/openapi.json.

Run this file to write the document again after the API changed, then run
``npm run api:types`` in apps/dashboard.
"""

import json

from pydantic import SecretStr

from support import REPO_ROOT
from taskrail_api.app import create_app
from taskrail_api.settings import ApiSettings

DOCUMENT = REPO_ROOT / "apps" / "dashboard" / "openapi.json"


def current_document() -> str:
    app = create_app(ApiSettings(database_url=SecretStr("postgresql+psycopg://u:p@127.0.0.1:1/x")))
    return json.dumps(app.openapi(), indent=2, sort_keys=True) + "\n"


def test_the_dashboard_has_the_current_api_document() -> None:
    assert DOCUMENT.read_text() == current_document(), f"run python {__file__}"


if __name__ == "__main__":
    DOCUMENT.write_text(current_document())
