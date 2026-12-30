"""GUI tests."""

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
from autostorage.gui.labels import (
    ANY_IDENTITY,
    NO_IDENTITY,
    algorithm_coverage,
    build_labels,
    filter_entries,
    is_selected,
    point_names,
    readable_rows,
    summary,
    truncate_middle,
)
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
TABLES = "app_pages/tables.py"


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
def mixed_path(db_path: Path) -> Path:
    """Add a saddle point (no SMILES) and a cation to the test database."""
    with Database(db_path) as db, db.session() as session:
        calculation = CalculationRow(
            model=ModelRow(program="orca", method="hf", basis="sto-3g"),
            calc_type="optimization",
        )
        for smiles, order in (("CO", 1), ("[OH3+]", 0)):
            geometry = GeometryRow(**autogeom.from_smiles(smiles).model_dump())
            session.add(
                StationaryPointRow(
                    geometry=geometry, calculation=calculation, order=order
                )
            )
        session.commit()
    return db_path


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


class TestPointNames:
    """`point_names`, and the filter on them."""

    @staticmethod
    def texts(path: Path, algorithm: str | None) -> set[str]:
        """The names of the points in the database."""
        return {name.text for name in point_names(read_all(path), algorithm).values()}

    def test_not_available(self, mixed_path: Path) -> None:
        """A point without the identity is N/A with its formula."""
        texts = self.texts(mixed_path, "rdkit_smiles@1")
        assert {"CCO", "COC", "N/A (CH4O)"} <= texts

    def test_charge(self, mixed_path: Path) -> None:
        """Hill formulas show the charge, which the stored identity lacks."""
        texts = self.texts(mixed_path, "hill_formula@1")
        assert texts == {"C2H6O", "CH4O", "H3O+"}

    def test_graphs(self, db_path: Path) -> None:
        """Graph identities are a formula and a hash, different for isomers."""
        texts = self.texts(db_path, "pm_conn@0")
        assert len(texts) == 2
        assert all(text.startswith("C2H6O #") for text in texts)

    def test_labels(self, mixed_path: Path) -> None:
        """The names are used in the labels of other tables."""
        data = read_all(mixed_path)
        labels = build_labels(data, point_names(data, "hill_formula@1"))
        assert set(labels["stage"].values()) == {"C2H6O"}

    def test_coverage(self, mixed_path: Path) -> None:
        """Coverage counts the points with each identity."""
        coverage = algorithm_coverage(read_all(mixed_path))
        assert coverage["hill_formula@1"] == 4
        assert coverage["rdkit_smiles@1"] == 3

    def test_filter(self, mixed_path: Path) -> None:
        """Entries count their points, and any selected one matches."""
        algorithm = "rdkit_smiles@1"
        names = list(point_names(read_all(mixed_path), algorithm).values())
        entries = filter_entries(names, algorithm)
        assert entries[ANY_IDENTITY] == "Any identity (3)"
        assert entries[NO_IDENTITY] == "N/A (any) (1)"
        assert entries["N/A: CH4O"] == "N/A (CH4O) (1)"

        def matches(*selected: str) -> int:
            return sum(is_selected(name, selected) for name in names)

        assert matches() == 4
        assert matches(ANY_IDENTITY) == 3
        assert matches(NO_IDENTITY) == matches("N/A: CH4O") == 1
        assert matches(f"{algorithm}: CCO", NO_IDENTITY) == 2

    def test_same_text(self, db_path: Path) -> None:
        """A SMILES and a formula that look the same are different entries."""
        data = read_all(db_path)
        smiles = next(i for i in data["identity"] if i["value"] == "CCO")
        smiles["value"] = "C2H6O"
        other = next(i for i in data["identity"] if i["value"] == "COC")
        data["identity_stationary_link"] = [
            link
            for link in data["identity_stationary_link"]
            if link["identity_id"] == smiles["id"]
        ]
        assert other["id"] != smiles["id"]
        names = point_names(data).values()
        assert {name.text for name in names} == {"C2H6O"}
        assert len(set(filter_entries(names, None).values())) == 2

    def test_truncate_middle(self) -> None:
        """Long names keep both ends."""
        assert truncate_middle("abcdefghij", 5) == "ab…ij"
        assert truncate_middle("abcde", 5) == "abcde"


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


class TestTablesPage:
    """The raw tables page."""

    def run(
        self, monkeypatch: pytest.MonkeyPatch, db_path: Path, **state: object
    ) -> AppTest:
        """Run the page on the test database, with session state seeded."""
        monkeypatch.setenv(DB_ENV, str(db_path))
        at = AppTest.from_file(str(APP), default_timeout=30).run()
        at.switch_page(TABLES)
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

    def test_algorithm(self, monkeypatch: pytest.MonkeyPatch, mixed_path: Path) -> None:
        """The chosen algorithm renames points, clears the filter, and is in the URL."""
        at = self.run(monkeypatch, mixed_path, table="stationary_point")
        at.multiselect(key="identities").select("rdkit_smiles: CCO").run()
        assert len(at.dataframe[0].value) == 1
        at.selectbox(key="algorithm").select("rdkit_smiles@1").run()
        assert not at.exception
        assert at.multiselect(key="identities").value == []
        labels = at.dataframe[0].value["label"]
        assert len(labels) == 4
        assert sum(label.startswith("N/A (CH4O) order-1") for label in labels) == 1
        assert at.query_params["algorithm"] == "rdkit_smiles@1"

    def test_algorithm_from_url(
        self, monkeypatch: pytest.MonkeyPatch, db_path: Path
    ) -> None:
        """The algorithm is read from the URL, and an unknown one is ignored."""
        monkeypatch.setenv(DB_ENV, str(db_path))
        for name, expected in (
            ("hill_formula@1", "hill_formula@1"),
            ("no", "Automatic"),
        ):
            at = AppTest.from_file(str(APP), default_timeout=30).run()
            at.switch_page(TABLES)
            at.query_params["algorithm"] = name
            at.run()
            assert not at.exception
            assert at.selectbox(key="algorithm").value == expected

    def test_filter_and_detail(
        self, monkeypatch: pytest.MonkeyPatch, db_path: Path
    ) -> None:
        """Filtering closes a hidden point; a link to a hidden point clears it."""
        data = read_all(db_path)
        (first, second) = [name.key for name in point_names(data).values()]
        geometry_id = data["stationary_point"][0]["geometry_id"]
        geometry = [g["id"] for g in data["geometry"]].index(geometry_id)
        at = self.run(
            monkeypatch,
            db_path,
            table="stationary_point",
            focus={"stationary_point": 0},
        )
        at.multiselect(key="identities").select(first).run()
        assert at.subheader  # still open
        at.multiselect(key="identities").set_value([second]).run()
        assert not at.exception
        assert not at.subheader
        assert len(at.dataframe[0].value) == 1

        # The filter survives a visit to another table
        at.selectbox(key="table").select("stage").run()
        at.selectbox(key="table").select("stationary_point").run()
        assert at.multiselect(key="identities").value == [second]

        at.session_state.table = "geometry"
        at.session_state.focus = {"geometry": geometry}
        at.run()
        button = next(
            b for b in at.button if (b.key or "").startswith("in_stationary_point")
        )
        button.click().run()
        assert not at.exception
        assert at.session_state.table == "stationary_point"
        assert at.subheader
        assert at.session_state.focus["stationary_point"] == 0
        assert at.multiselect(key="identities").value == []

    def test_reload(self, monkeypatch: pytest.MonkeyPatch, db_path: Path) -> None:
        """A changed file is loaded again."""
        at = self.run(monkeypatch, db_path, table="model")
        assert len(at.dataframe[0].value) == 1
        with Database(db_path) as db, db.session() as session:
            session.add(ModelRow(program="orca", method="hf", basis="sto-3g"))
            session.commit()
        at.run()
        assert len(at.dataframe[0].value) == 2

    def test_other_schema_version(
        self, monkeypatch: pytest.MonkeyPatch, db_path: Path
    ) -> None:
        """A file without a schema version opens, with a warning."""
        assert not self.run(monkeypatch, db_path).warning
        with Database(db_path) as db, db.engine.begin() as connection:
            connection.exec_driver_sql("PRAGMA user_version = 0")
        (warning,) = self.run(monkeypatch, db_path).warning
        assert "no schema version" in warning.value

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
