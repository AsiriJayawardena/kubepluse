"""Engine set-up and migrations for the findings store.

SQLite (the default, on the core PVC) runs in WAL mode with a busy timeout; writes are serialised
by the `Store` (one writer at a time, core-service skill). Postgres goes through the same models
and migrations once its DSN handling lands (Phase 2; see docs/specs/config.md `core.storage`).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Final

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine, event

MIGRATIONS_DIR: Final = Path(__file__).resolve().parent / "migrations"
DB_FILE: Final = "kubepulse.db"


def sqlite_engine(path: str | Path) -> Engine:
    """An engine on a SQLite file, in WAL mode, usable from several threads."""
    engine = create_engine(
        f"sqlite:///{Path(path).as_posix()}",
        connect_args={"check_same_thread": False, "timeout": 30},
        pool_pre_ping=True,
    )

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_connection: Any, _: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=30000")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


def alembic_config() -> Config:
    config = Config()
    config.set_main_option("script_location", MIGRATIONS_DIR.as_posix())
    return config


def upgrade(engine: Engine, revision: str = "head") -> None:
    """`alembic upgrade <revision>` on this engine (idempotent)."""
    config = alembic_config()
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, revision)


def downgrade(engine: Engine, revision: str) -> None:
    config = alembic_config()
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.downgrade(config, revision)


def current_revision(engine: Engine) -> str | None:
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def head_revision() -> str | None:
    return ScriptDirectory.from_config(alembic_config()).get_current_head()
