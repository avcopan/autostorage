"""Read every table of an autostorage database, without being able to modify it."""

import sqlite3
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, Table, create_engine, select
from sqlalchemy.pool import NullPool
from sqlmodel import SQLModel

from .. import models  # noqa: F401  (registers every table on `SQLModel.metadata`)
from ..database import schema_problem

Record = dict[str, Any]
"""One table row's values by column name (a plain dict, not an ORM row)."""

DB_ENV = "AUTOSTORAGE_GUI_DB"
"""Environment variable that passes the database path to the page."""


def read_all(path: str | Path) -> dict[str, list[Record]]:
    """Return the records of every table in the database at `path`, values decoded.

    A table or column missing from the file (an older schema) reads as empty or `None`.
    """
    engine = read_only_engine(path)
    try:
        with engine.connect() as connection:
            data = {}
            for table in tables():
                present = {
                    name
                    for (_, name, *_) in connection.exec_driver_sql(
                        f"PRAGMA table_info('{table.name}')"
                    )
                }
                columns = [c for c in table.columns if c.name in present]
                rows = connection.execute(select(*columns)) if columns else []
                data[table.name] = [
                    {c.name: row._mapping.get(c.name) for c in table.columns}  # noqa: SLF001
                    for row in rows
                ]
            return data
    finally:
        engine.dispose()


def schema_warning(path: str | Path) -> str | None:
    """Return a warning if the database at `path` has another schema version."""
    engine = read_only_engine(path)
    try:
        problem = schema_problem(engine)
    finally:
        engine.dispose()
    return problem and f"This page may be incomplete or wrong: {problem}"


def read_only_engine(path: str | Path) -> Engine:
    """Return an engine that opens the SQLite file at `path` read-only.

    Raises:
        FileNotFoundError: If there is no file at `path`.
    """
    uri = f"{Path(path).resolve(strict=True).as_uri()}?mode=ro"
    return create_engine(
        "sqlite://",
        creator=lambda: sqlite3.connect(uri, uri=True, check_same_thread=False),
        poolclass=NullPool,
    )


def tables() -> list[Table]:
    """Return autostorage's tables, each after the tables it references."""
    return list(SQLModel.metadata.sorted_tables)


def single_key(table: Table) -> str | None:
    """Return the primary-key column of `table`, or `None` for a composite key."""
    (key, *rest) = [column.name for column in table.primary_key.columns]
    return None if rest else key


def foreign_keys(table: Table) -> dict[str, str]:
    """Return each foreign-key column of `table` with the table it references."""
    return {
        column.name: fk.column.table.name
        for column in table.columns
        for fk in column.foreign_keys
    }
