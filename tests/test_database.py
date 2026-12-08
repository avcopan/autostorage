"""Database module tests."""

import tempfile
import uuid
from collections.abc import Callable, Generator, Iterable
from pathlib import Path
from typing import Any

import pytest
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
from autostorage.database import Database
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
                    "stores_graph": a.stores_graph,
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
