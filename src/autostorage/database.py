"""SQLite database connection management."""

import json
from functools import partial
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from sqlalchemy import URL, Engine, create_engine, event, inspect
from sqlmodel import SQLModel

# Importing `events` also imports `models`, registering every table on
# `SQLModel.metadata` and every ORM listener before the schema is created.
from . import events
from ._version import __version__

__all__ = ["SCHEMA_VERSION", "Database", "SchemaVersionError"]

SCHEMA_VERSION = 1
"""Version of the database schema, stamped in every file (SQLite's `user_version`).

Raise it with any change that makes older files unreadable, or read differently.
"""


class SchemaVersionError(RuntimeError):
    """A database file whose schema version isn't the one this autostorage uses."""


def schema_problem(engine: Engine) -> str | None:
    """Return why this autostorage can't use a database, or `None` if it can.

    A database without tables is new, so it has no problem.
    """
    # Tables first: a new file is stamped before it gets any, so a file that another
    # process is creating is never mistaken for an unstamped one
    has_tables = bool(inspect(engine).get_table_names())
    with engine.connect() as connection:
        version = connection.exec_driver_sql("PRAGMA user_version").scalar_one()
    if version == SCHEMA_VERSION or (version == 0 and not has_tables):
        return None
    found = f"schema version {version}" if version else "no schema version"
    return (
        f"it has {found}, but autostorage {__version__} uses version {SCHEMA_VERSION}. "
        "Open it with the autostorage release that wrote it, or rebuild it: "
        "there is no migration."
    )


def _enable_foreign_keys(dbapi_connection: Any, _connection_record: Any) -> None:  # noqa: ANN401
    """Enable foreign-key enforcement, which SQLite disables by default."""
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


class Database:
    """Database connection manager.

    Attributes:
        path: Path to SQLite database file.
        engine: SQLAlchemy engine instance.
    """

    def __init__(self, path: str | Path, *, echo: bool = False) -> None:
        """Initialize database connection manager.

        Args:
            path: Path to the SQLite database file.
            echo: If True, SQL statements will be logged to the standard output.
                If False, no logging is performed.

        Raises:
            SchemaVersionError: If the file was written with another schema version, or
                before files had one. The file is left as it was.
        """
        self.path = Path(path)
        self.engine = create_engine(
            URL.create("sqlite", database=str(self.path)),
            echo=echo,
            # Canonicalize dict key order so JSON-column equality filters (e.g.
            # `CalculationRow.input_provenance == prov`) match regardless of the
            # key insertion order used to build the Python dict being compared.
            json_serializer=partial(json.dumps, sort_keys=True),
            # Let the connection pool hand connections to other threads. Sessions
            # are not thread-safe: use a separate `session()` per thread.
            connect_args={"check_same_thread": False},
        )
        event.listen(self.engine, "connect", _enable_foreign_keys)

        try:
            self._check_schema_version()
            SQLModel.metadata.create_all(self.engine)
            with self.session() as seed_session:
                events.create_identity_algorithms(seed_session)
                events.create_model_hash_algorithms(seed_session)
                events.create_property_kinds(seed_session)
        except BaseException:
            self.close()
            raise

    def _check_schema_version(self) -> None:
        """Stamp a new file, or raise if this autostorage can't use an existing one."""
        if problem := schema_problem(self.engine):
            msg = f"Can't open {self.path}: {problem}"
            raise SchemaVersionError(msg)
        with self.engine.connect() as connection:
            version = connection.exec_driver_sql("PRAGMA user_version").scalar_one()
            if version != SCHEMA_VERSION:  # only a new file: stamping locks it
                connection.exec_driver_sql(f"PRAGMA user_version = {SCHEMA_VERSION}")
                connection.commit()

    def session(self) -> events.AutostorageSession:
        """Return a fresh session bound to this database's engine.

        Note:
            A new session is created per call; use it as a context manager
            (`with database.session() as session: ...`) to close it on exit.
            Nothing is committed automatically — call `session.commit()` explicitly.
            Validation and automatic identities are only applied by sessions of
            type `AutostorageSession`, such as the ones returned here.
        """
        return events.AutostorageSession(self.engine)

    def close(self) -> None:
        """Close the database connection."""
        self.engine.dispose()

    def __enter__(self) -> Self:
        """Return this database, to be closed on exiting the context."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Close the database connection."""
        self.close()
