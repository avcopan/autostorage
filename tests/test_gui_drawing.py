"""Tests of the temporary GUI's 2D graph drawings."""

from pathlib import Path

import protomol
import pytest
from protomol import examples
from sqlalchemy import create_engine, text
from streamlit.testing.v1 import AppTest

from autostorage.database import Database
from autostorage.gui import cli, drawing
from autostorage.gui.database import DB_ENV, read_all
from autostorage.gui.drawing import graph_svg
from autostorage.models import (
    CalculationRow,
    GeometryRow,
    GraphAssignmentRow,
    ModelRow,
    StageRow,
    StationaryPointRow,
)

APP = Path(cli.__file__).with_name("app.py")
RED, BLUE = "#FF0000", "#0000FF"


@pytest.fixture
def point_path(tmp_path: Path) -> Path:
    """Write a database with one stage of one stationary point, which has a graph."""
    path = tmp_path / "point.db"
    graph = examples.species()
    with Database(path) as db, db.session() as session:
        point = StationaryPointRow(
            geometry=GeometryRow(**protomol.embed(graph).model_dump()),
            calculation=CalculationRow(
                model=ModelRow(program="orca", method="hf", basis="def2-svp"),
                calc_type="optimization",
            ),
            order=0,
        )
        session.add_all([point, GraphAssignmentRow(stationary=point, graph=graph)])
        session.add(StageRow.from_points([point]))
        session.commit()
    return path


def open_page(monkeypatch: pytest.MonkeyPatch, path: Path, table: str) -> AppTest:
    """Open the page of the table's only record: a structure in 2D, or a raw record."""
    monkeypatch.setenv(DB_ENV, str(path))
    (record,) = read_all(path)[table]
    is_point = table == "stationary_point"
    at = AppTest.from_file(str(APP), default_timeout=30).run()
    at.switch_page(f"app_pages/{'structure' if is_point else 'tables'}.py")
    if is_point:
        at.query_params["id"] = str(record["id"])
        at.session_state.point_view = "2D"
    else:
        at.query_params["table"] = table
        at.query_params["record"] = str(record["id"])
    at.run()
    assert not at.exception
    return at


def edit_database(path: Path, statement: str) -> None:
    """Run SQL on a database, past autostorage's own checks."""
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as connection:
        connection.execute(text(statement))
    engine.dispose()


@pytest.mark.parametrize("numbered", [False, True])
def test_graph_svg_draws_every_graph_type(*, numbered: bool) -> None:
    """Species have no colored bonds; reactions have red and blue ones."""
    species, reaction = examples.species(), examples.abstraction_ts()
    for graph in (species, protomol.without_stereo(species)):
        svg = graph_svg(graph, numbered=numbered)
        assert svg is not None
        assert RED not in svg
        assert BLUE not in svg
    for graph in (reaction, protomol.without_stereo(reaction)):
        svg = graph_svg(graph, numbered=numbered)
        assert svg is not None
        assert RED in svg
        assert BLUE in svg


def test_graph_svg_numbers_atoms() -> None:
    """The numbers are drawn only on request."""
    graph = examples.species()
    plain, numbered = graph_svg(graph), graph_svg(graph, numbered=True)
    assert plain is not None
    assert numbered is not None
    assert "class='note'" not in plain
    assert "class='note'" in numbered


def test_graph_svg_transparent_keeps_the_drawing() -> None:
    """Only the white background is left out."""
    graph = examples.species()
    plain, transparent = graph_svg(graph), graph_svg(graph, transparent=True)
    assert plain is not None
    assert transparent is not None
    assert "<rect" in plain
    assert "<rect" not in transparent
    assert transparent.count("<path") == plain.count("<path")


def test_graph_svg_without_a_drawing(monkeypatch: pytest.MonkeyPatch) -> None:
    """A failed drawing is `None`, not an error."""

    def fail(*_: object, **__: object) -> str:
        raise RuntimeError

    monkeypatch.setattr(drawing, "_svg", fail)
    assert graph_svg(examples.species()) is None


@pytest.mark.parametrize("table", ["stationary_point", "graph_assignment", "stage"])
def test_page_draws_graph(
    monkeypatch: pytest.MonkeyPatch, point_path: Path, table: str
) -> None:
    """Each page has one drawing, with or without atom numbers."""
    at = open_page(monkeypatch, point_path, table)
    assert len(at.get("image")) == 1
    (toggle,) = (t for t in at.toggle if t.label == "Number the atoms")
    assert toggle.value is (table != "stage")
    toggle.set_value(not toggle.value).run()
    assert not at.exception
    assert len(at.get("image")) == 1


def test_point_page_switches_view(
    monkeypatch: pytest.MonkeyPatch, point_path: Path
) -> None:
    """A stationary point is shown in 3D or in 2D, not both."""
    at = open_page(monkeypatch, point_path, "stationary_point")
    assert (len(at.get("iframe")), len(at.get("image"))) == (0, 1)
    at.segmented_control(key="point_view").set_value("3D").run()
    assert not at.exception
    assert (len(at.get("iframe")), len(at.get("image"))) == (1, 0)


@pytest.mark.parametrize("table", ["stationary_point", "graph_assignment", "stage"])
def test_page_warns_of_inconsistent_graph(
    monkeypatch: pytest.MonkeyPatch, point_path: Path, table: str
) -> None:
    """A graph that disagrees with its geometry is drawn below a warning."""
    edit_database(point_path, "UPDATE graph_assignment SET \"check\" = 'INCONSISTENT'")
    at = open_page(monkeypatch, point_path, table)
    assert "doesn't agree with its geometry" in at.warning[0].value
    assert len(at.get("image")) == 1


@pytest.mark.parametrize("table", ["stationary_point", "stage"])
def test_page_without_graph(
    monkeypatch: pytest.MonkeyPatch, point_path: Path, table: str
) -> None:
    """A point without a graph says so."""
    edit_database(point_path, "DELETE FROM graph_assignment")
    at = open_page(monkeypatch, point_path, table)
    assert any("it has no graph" in info.value for info in at.info)
    assert not at.get("image")
