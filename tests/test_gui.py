"""Temporary GUI tests."""

import os
import uuid
from pathlib import Path
from typing import Any

import autogeom
import numpy as np
import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from streamlit.testing.v1 import AppTest

from autostorage.database import Database
from autostorage.gui import cli
from autostorage.gui.database import DB_ENV, read_all, read_only_engine, tables
from autostorage.gui.labels import build_labels, readable_rows, summary
from autostorage.models import (
    CalculationRow,
    GeometryRow,
    ModelRow,
    PropertyValueRow,
    StageRow,
    StationaryPointRow,
    StepRow,
)

APP = Path(cli.__file__).with_name("app.py")


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    """Write a database with two isomers, an energy, and a barrierless step."""
    path = tmp_path / "test.db"
    with Database(path) as db, db.session() as session:
        calculation = CalculationRow(
            model=ModelRow(program="orca", method="hf", basis="def2-svp"),
            calc_type="optimization",
        )
        points = [
            StationaryPointRow(
                geometry=GeometryRow(**autogeom.from_smiles(smiles).model_dump()),
                calculation=calculation,
                order=0,
            )
            for smiles in ("CCO", "COC")
        ]
        session.add(
            PropertyValueRow(
                geometry=points[0].geometry,
                calculation=calculation,
                property_kind_name="energy",
                value=-154.0,
            )
        )
        stages = [StageRow.from_points([point]) for point in points]
        session.add_all(stages)
        session.flush()
        id1, id2 = sorted(stage.id for stage in stages if stage.id is not None)
        session.add(StepRow(stage_id1=id1, stage_id2=id2, is_barrierless=True))
        session.commit()
    return path


@pytest.fixture
def labels(db_path: Path) -> dict[str, dict[Any, str]]:
    """The labels of the test database's rows."""
    return build_labels(read_all(db_path))


class TestReadAll:
    """`read_all`."""

    def test_every_table(self, db_path: Path) -> None:
        """Every table is read, with values decoded."""
        data = read_all(db_path)
        assert set(data) == {table.name for table in tables()}
        (geo, *_) = data["geometry"]
        assert isinstance(geo["id"], uuid.UUID)
        assert isinstance(geo["coordinates"], np.ndarray)

    def test_missing_column(self, db_path: Path) -> None:
        """A column missing from an older file reads as `None`."""
        with Database(db_path) as db, db.engine.begin() as connection:
            connection.execute(text("ALTER TABLE calculation DROP COLUMN calc_type"))
        (calculation,) = read_all(db_path)["calculation"]
        assert calculation["calc_type"] is None

    def test_read_only(self, db_path: Path) -> None:
        """The engine can't write to the file."""
        engine = read_only_engine(db_path)
        with pytest.raises(OperationalError), engine.begin() as connection:
            connection.execute(text("DELETE FROM geometry"))
        engine.dispose()


class TestBuildLabels:
    """`build_labels`."""

    def test_every_row(self, labels: dict[str, dict[Any, str]], db_path: Path) -> None:
        """Every row with a single-column key gets a label."""
        data = read_all(db_path)
        for table in tables():
            if len(table.primary_key.columns) == 1:
                assert len(labels.get(table.name, {})) == len(data[table.name])

    def test_readable(self, labels: dict[str, dict[Any, str]]) -> None:
        """Labels name points by SMILES and steps by their stages."""
        assert any(
            text.startswith("CCO min ·") for text in labels["stationary_point"].values()
        )
        (step,) = labels["step"].values()
        assert step in {"CCO ⇌ COC (barrierless)", "COC ⇌ CCO (barrierless)"}
        (model,) = labels["model"].values()
        assert model == "orca hf/def2-svp"
        (energy,) = labels["property_value"].values()
        assert energy.startswith("energy = -154 (C2H6O) ·")

    def test_rows_use_labels(
        self, labels: dict[str, dict[Any, str]], db_path: Path
    ) -> None:
        """References show the label of the row they point to."""
        data = read_all(db_path)
        rows = readable_rows("stationary_point", data["stationary_point"], labels)
        assert {row["calculation_id"] for row in rows} == set(
            labels["calculation"].values()
        )


class TestSummary:
    """`summary`."""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            (np.array([1.5]), 1.5),
            (np.zeros((3, 3)), "array (3, 3)"),
            (uuid.UUID(int=0), "00000000"),
            ({"a": 1}, '{"a": 1}'),
            ("x" * 100, "x" * 59 + "…"),
            (None, None),
        ],
    )
    def test_summary(self, value: object, expected: object) -> None:
        """Values are shortened for table cells."""
        assert summary(value) == expected


class TestApp:
    """The Streamlit page."""

    def run(
        self, monkeypatch: pytest.MonkeyPatch, db_path: Path, **state: object
    ) -> AppTest:
        """Run the page on the test database, with session state seeded."""
        monkeypatch.setenv(DB_ENV, str(db_path))
        at = AppTest.from_file(str(APP), default_timeout=30)
        for key, value in state.items():
            at.session_state[key] = value
        at.run()
        assert not at.exception
        return at

    def test_tables(self, monkeypatch: pytest.MonkeyPatch, db_path: Path) -> None:
        """Choosing a table shows its rows."""
        at = self.run(monkeypatch, db_path)
        at.selectbox(key="table").select("step").run()
        assert not at.exception
        assert len(at.dataframe[0].value) == 1

    def test_detail(self, monkeypatch: pytest.MonkeyPatch, db_path: Path) -> None:
        """A focused row is shown in full, and its references move the focus."""
        at = self.run(
            monkeypatch,
            db_path,
            table="stationary_point",
            focus={"stationary_point": 0},
        )
        assert " min ·" in at.subheader[0].value
        keys = [button.key or "" for button in at.button]
        assert any(key.startswith("in_stage_stationary_link") for key in keys)
        to_geometry = next(b for b in at.button if b.label.startswith("geometry_id: "))
        to_geometry.click().run()
        assert not at.exception
        assert at.session_state.table == "geometry"
        assert at.subheader[0].value.startswith("C2H6O (9 atoms)")
        assert at.get("iframe")  # the 3D view

    def test_no_database(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Without a database the page says how to start it."""
        monkeypatch.delenv(DB_ENV, raising=False)
        at = AppTest.from_file(str(APP), default_timeout=30).run()
        assert at.error


class TestCli:
    """The `autostorage` command."""

    def test_view(self, monkeypatch: pytest.MonkeyPatch, db_path: Path) -> None:
        """`autostorage view` serves the page on localhost, passing the path."""
        runs: list[dict[str, Any]] = []
        monkeypatch.setenv(DB_ENV, "")  # restored after the test

        class FakeApp:
            def __init__(self, script: Path) -> None:
                assert script == APP

            def run(self, *, config: dict[str, Any]) -> None:
                runs.append(config)

        monkeypatch.setattr("streamlit.App", FakeApp)
        cli.main(["view", str(db_path), "--port", "9000", "--no-browser"])
        (config,) = runs
        assert config["server.port"] == 9000
        assert config["server.address"] == "127.0.0.1"
        assert config["server.headless"] is True
        assert Path(os.environ[DB_ENV]) == db_path.resolve()

    def test_missing_file(self, tmp_path: Path) -> None:
        """A missing file is a usage error."""
        with pytest.raises(SystemExit):
            cli.main(["view", str(tmp_path / "missing.db")])
