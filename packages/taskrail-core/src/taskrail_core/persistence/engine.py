import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from psycopg.errors import IdleInTransactionSessionTimeout, TransactionTimeout, UndefinedTable
from sqlalchemy import text
from sqlalchemy.exc import (
    DBAPIError,
    InterfaceError,
    OperationalError,
    ProgrammingError,
    SQLAlchemyError,
)
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from taskrail_core.settings import DatabaseSettings

type SessionFactory = async_sessionmaker[AsyncSession]

# Alembic revision this code was written against. A unit test keeps it equal to the head.
SCHEMA_REVISION = "0009"


class StorageDisconnectedError(SQLAlchemyError):
    """The driver invalidated the database connection during a transaction."""


# PostgreSQL can report a disconnect as InternalError, for example on idle transaction expiry.
STORAGE_UNAVAILABLE_ERRORS = (
    OperationalError,
    InterfaceError,
    PoolTimeoutError,
    TimeoutError,
    StorageDisconnectedError,
)

# Server-side safety nets. Every TaskRail transaction is short, so hitting one of these
# means a bug or an outage; PostgreSQL then releases the locks instead of us.
_SESSION_OPTIONS = (
    "-c timezone=UTC -c statement_timeout=15000 -c idle_in_transaction_session_timeout=15000"
)


def create_engine(settings: DatabaseSettings, *, application_name: str) -> AsyncEngine:
    return create_async_engine(
        settings.database_url.get_secret_value(),
        # The claim protocol relies on READ COMMITTED semantics; do not inherit a default.
        isolation_level="READ COMMITTED",
        pool_size=settings.db_pool_size,
        max_overflow=0,
        pool_timeout=5,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={
            "application_name": application_name,
            "connect_timeout": 5,
            "options": _SESSION_OPTIONS,
        },
    )


def create_session_factory(engine: AsyncEngine) -> SessionFactory:
    return async_sessionmaker(engine, expire_on_commit=False)


@asynccontextmanager
async def bounded_transaction(
    sessions: SessionFactory, *, seconds: float
) -> AsyncIterator[AsyncSession]:
    """Begin a transaction that raises ``TimeoutError`` if it takes longer than ``seconds``.

    The server-side timeouts do not help when the connection hangs instead of failing. After
    a timeout it is unknown whether the transaction was committed. The driver may need about
    ten more seconds to give up on a hanging connection.
    """
    async with sessions() as session:
        try:
            async with asyncio.timeout(seconds):
                try:
                    await session.begin()
                    yield session
                    # The transaction context manager shields its commit from cancellation.
                    await session.commit()
                except Exception as exc:
                    if isinstance(exc, DBAPIError) and (
                        exc.connection_invalidated
                        or isinstance(
                            exc.orig, (IdleInTransactionSessionTimeout, TransactionTimeout)
                        )
                    ):
                        await session.invalidate()
                        raise StorageDisconnectedError("database connection lost") from exc
                    await session.rollback()
                    raise
        except (TimeoutError, asyncio.CancelledError):
            # A dead connection cannot safely be returned to the pool or rolled back.
            await session.invalidate()
            raise


async def read_schema_revision(session: AsyncSession) -> str | None:
    """Return the applied Alembic revision, or ``None`` for an unmigrated database."""
    try:
        revision: str | None = await session.scalar(text("SELECT version_num FROM alembic_version"))
    except ProgrammingError as exc:
        if isinstance(exc.orig, UndefinedTable):
            return None
        raise
    return revision
