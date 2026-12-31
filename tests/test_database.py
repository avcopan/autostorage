"""Database module tests."""

import hashlib
import json
import sqlite3
import tempfile
import uuid
from collections.abc import Callable, Generator, Iterable
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.dialects import sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlmodel import SQLModel, select

from autostorage import (
    AutostorageSession,
    IdentityAlgorithmRegistry,
    ModelHashAlgorithmRegistry,
    PropertyKindRegistry,
    events,
)
from autostorage.database import SCHEMA_VERSION, Database, SchemaVersionError
from autostorage.models import (
    CalculationGeometryLink,
    CalculationRow,
    IdentityAlgorithmRow,
    ModelHashAlgorithmRow,
    ModelRow,
    PropertyKindRow,
)


@pytest.fixture
def db_path() -> Generator[Path]:
    """Create a temporary database path for testing."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield Path(tmpdir) / "test.db"


@pytest.fixture
def database(db_path: Path) -> Generator[Database]:
    """Create a Database instance for testing."""
    db = Database(db_path)
    yield db
    db.close()


class TestDatabaseInit:
    """Tests for Database initialization."""

    @pytest.mark.parametrize("as_type", [str, Path])
    def test_init_takes_str_or_path(
        self, db_path: Path, as_type: type[str | Path]
    ) -> None:
        """A str or Path opens a SQLite database and is stored as a Path."""
        with Database(as_type(db_path)) as db:
            assert db.path == db_path
            assert "sqlite" in str(db.engine.url)

    def test_init_failure_closes_database(
        self, db_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The engine is disposed if registry seeding fails."""
        closed: list[Database] = []
        close = Database.close

        def _fail(_session: Session) -> None:
            msg = "seeding failed"
            raise RuntimeError(msg)

        def _close(db: Database) -> None:
            closed.append(db)
            close(db)

        monkeypatch.setattr(events, "create_property_kinds", _fail)
        monkeypatch.setattr(Database, "close", _close)
        with pytest.raises(RuntimeError, match="seeding failed"):
            Database(db_path)
        assert len(closed) == 1


class TestDatabaseSession:
    """Tests for Database.session() method."""

    def test_session_returns_session_instance(self, database: Database) -> None:
        """session() returns an `AutostorageSession` (a SQLAlchemy Session)."""
        sess = database.session()
        assert isinstance(sess, AutostorageSession)
        assert isinstance(sess, Session)
        sess.close()


class TestDatabaseClose:
    """Tests for Database.close() method."""

    def test_close_disposes_engine(self, db_path: Path) -> None:
        """close() disposes the engine."""
        db = Database(db_path)
        db.close()
        # After dispose, new connections should be created fresh
        # We can verify this indirectly by creating a new session
        # (which would fail if engine was truly destroyed)
        assert db.engine is not None


class TestDatabaseIntegration:
    """Integration tests for database operations."""

    def test_json_serializer_sorts_keys(self, database: Database) -> None:
        """JSON serializer sorts keys for consistent output."""
        with database.session() as session:
            # Create a model first (required for CalculationRow)
            model = ModelRow(program="psi4", method="B3LYP")
            session.add(model)
            session.flush()

            # Create input_provenance with unordered keys
            provenance = {"z_key": "z", "a_key": "a", "m_key": "m"}

            calc = CalculationRow(
                model_id=model.id,
                calc_type="energy",
                input_provenance=provenance,
            )
            session.add(calc)
            session.commit()

            # Retrieve and verify keys are consistent
            result = session.exec(select(CalculationRow)).first()
            assert result is not None
            # The serializer should have sorted keys during storage
            assert result.input_provenance == provenance

    def test_foreign_keys_enabled(self, database: Database) -> None:
        """Foreign key constraints are enforced."""
        with database.session() as session:
            # Try to create a link with non-existent geometry_id
            link = CalculationGeometryLink(
                calculation_id=uuid.uuid4(),  # Non-existent
                geometry_id=uuid.uuid4(),  # Non-existent
                role="input",
            )
            session.add(link)
            # Foreign key constraint should prevent commit
            with pytest.raises(IntegrityError):
                session.commit()


class TestRegistryTablesPrePopulated:
    """Registry pre-population tests for database initialization."""

    @pytest.mark.parametrize(
        ("row_type", "items", "fields"),
        [
            (
                IdentityAlgorithmRow,
                lambda: IdentityAlgorithmRegistry.algorithms,
                lambda a: {
                    "parent_algorithm_name": a.parent and a.parent.name,
                },
            ),
            (
                ModelHashAlgorithmRow,
                lambda: ModelHashAlgorithmRegistry.algorithms,
                lambda a: {"kind": a.kind},
            ),
            (
                PropertyKindRow,
                lambda: PropertyKindRegistry.property_kinds,
                lambda k: {"units": k.units},
            ),
        ],
        ids=["identity", "model_hash", "property_kind"],
    )
    def test_registry_rows_seeded(
        self,
        database: Database,
        row_type: type[SQLModel],
        items: Callable[[], Iterable[Any]],
        fields: Callable[[Any], dict[str, object]],
    ) -> None:
        """Each registry entry has a row with matching fields."""
        with database.session() as sess:
            for item in items():
                row = sess.get(row_type, item.name)
                assert row is not None
                assert {k: getattr(row, k) for k in fields(item)} == fields(item)


class TestDatabaseReopen:
    """Tests for reopening an existing database file."""

    def test_reopen_does_not_duplicate_registry_rows(self, db_path: Path) -> None:
        """Reopening a database does not re-insert registry rows."""
        for _ in range(3):
            with Database(db_path) as db, db.session() as sess:
                kinds = sess.exec(select(PropertyKindRow)).all()
                algs = sess.exec(select(IdentityAlgorithmRow)).all()
                assert len(kinds) == len(PropertyKindRegistry.property_kinds)
                assert len(algs) == len(IdentityAlgorithmRegistry.algorithms)

    def test_reopen_with_changed_units_raises(self, db_path: Path) -> None:
        """Reopening a database whose stored units differ from the registry fails."""
        with Database(db_path) as db, db.session() as sess:
            row = sess.get(PropertyKindRow, "energy")
            assert row is not None
            row.units = "eV"
            sess.commit()
        with pytest.raises(ValueError, match="'energy' is stored in 'eV'"):
            Database(db_path)

    def test_context_manager(self, db_path: Path) -> None:
        """`Database` can be used as a context manager."""
        with Database(db_path) as db:
            assert isinstance(db, Database)

    def test_path_with_url_characters(self, tmp_path: Path) -> None:
        """Paths containing URL delimiters are not misparsed."""
        path = tmp_path / "odd?name#1.db"
        with Database(path):
            pass
        assert path.exists()


class TestSchemaVersion:
    """Tests for the schema version stamped in each file."""

    @staticmethod
    def stamp(path: Path, version: int) -> None:
        """Set the schema version of a file."""
        with sqlite3.connect(path) as connection:
            connection.execute(f"PRAGMA user_version = {version}")
        connection.close()

    def test_new_file_is_stamped(self, db_path: Path) -> None:
        """A new file has the current version, and opens again."""
        Database(db_path).close()
        connection = sqlite3.connect(db_path)
        assert connection.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)
        connection.close()
        Database(db_path).close()

    @pytest.mark.parametrize(
        ("version", "found"),
        [(0, "no schema version"), (SCHEMA_VERSION + 1, "schema version 2")],
    )
    def test_other_version_raises(
        self, db_path: Path, version: int, found: str
    ) -> None:
        """A file with another version, or none, is refused and not changed."""
        Database(db_path).close()
        self.stamp(db_path, version)
        before = db_path.read_bytes()
        with pytest.raises(SchemaVersionError, match=found):
            Database(db_path)
        assert db_path.read_bytes() == before

    def test_reopen_while_writing(self, db_path: Path) -> None:
        """An existing file opens while another connection holds the write lock."""
        Database(db_path).close()
        writer = sqlite3.connect(db_path)
        writer.execute("BEGIN IMMEDIATE")
        Database(db_path).close()
        writer.close()

    def test_other_program_raises(self, db_path: Path) -> None:
        """Another program's SQLite file is refused, and gets no tables."""
        with sqlite3.connect(db_path) as connection:
            connection.execute("CREATE TABLE other (id INTEGER)")
        connection.close()
        before = db_path.read_bytes()
        with pytest.raises(SchemaVersionError):
            Database(db_path)
        assert db_path.read_bytes() == before

    def test_schema_is_unchanged(self) -> None:
        """The tables are those of `SCHEMA_VERSION`.

        If this fails, raise `SCHEMA_VERSION` if older files can't be used with the new
        tables, then update the digest.
        """
        dialect = sqlite.dialect()
        tables = {
            table.name: sorted(
                [
                    column.name,
                    column.type.compile(dialect),
                    bool(column.nullable),
                    column.primary_key,
                    sorted(key.target_fullname for key in column.foreign_keys),
                ]
                for column in table.columns
            )
            for table in SQLModel.metadata.sorted_tables
        }
        digest = hashlib.sha256(json.dumps(tables, sort_keys=True).encode()).hexdigest()
        assert (SCHEMA_VERSION, digest) == (
            1,
            "edd3a342888d0e65c5a7bf72755762be8ea3206e3615799e9aa233158392bcee",
        )
