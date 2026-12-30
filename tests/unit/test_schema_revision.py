from alembic.config import Config
from alembic.script import ScriptDirectory

from support import REPO_ROOT
from taskrail_core.persistence.engine import SCHEMA_REVISION


def test_code_expects_the_latest_migration() -> None:
    script = ScriptDirectory.from_config(Config(REPO_ROOT / "alembic.ini"))
    assert script.get_heads() == [SCHEMA_REVISION]
