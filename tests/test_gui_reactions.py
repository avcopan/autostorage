"""Tests of how the temporary GUI shows stages and steps."""

import runpy
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

import autogeom
import protomol
import pytest
from streamlit.testing.v1 import AppTest

from autostorage.gui import cli
from autostorage.gui.database import DB_ENV, read_all
from autostorage.gui.labels import build_labels, point_names
from autostorage.gui.reactions import (
    SideFit,
    Stage,
    StagePoint,
    Step,
    match_sides,
    read_step,
)
from autostorage.gui.scene import geometry_html
from autostorage.types import GraphCheck

APP = Path(cli.__file__).with_name("app.py")
DEMO = Path(__file__).parents[1] / "scripts" / "gui-demo-db.py"

Demo = tuple[Path, dict[str, str]]
"""The demo database's path, and each step's ID by case."""


@pytest.fixture(scope="module")
def demo(tmp_path_factory: pytest.TempPathFactory) -> Demo:
    """The demo database of `pixi run gui-demo-db`."""
    path = tmp_path_factory.mktemp("gui") / "demo.db"
    return path, runpy.run_path(str(DEMO))["write_demo"](path)


def show(
    demo: Demo,
    case: str,
    edit: Callable[[dict[str, Any]], None] | None = None,
    *,
    swap: bool = False,
) -> Step:
    """Read one demo step, with `edit` applied to each graph assignment record."""
    path, step_ids = demo
    data = read_all(path)
    if edit is not None:
        for assignment in data["graph_assignment"]:
            edit(assignment)
    record = next(r for r in data["step"] if str(r["id"]) == step_ids[case])
    names = point_names(data)
    return read_step(record, data, build_labels(data, names), names, swap=swap)


def bare_stage(*graphs: protomol.AnyGraph) -> Stage:
    """Return a stage with one point per graph."""
    points = [
        StagePoint(i, f"point {i}", 1, "", "", None, graph, None)
        for i, graph in enumerate(graphs)
    ]
    return Stage(0, "stage", points)


@pytest.mark.parametrize(
    ("case", "fit"),
    [
        ("plain", SideFit.ONE_WAY),
        ("shared", SideFit.ONE_WAY),
        ("exchange", SideFit.EITHER_WAY),
        ("mismatch", SideFit.NONE),
        ("perceived", SideFit.UNMARKED),
    ],
)
def test_match_sides_tells_the_cases_apart(demo: Demo, case: str, fit: SideFit) -> None:
    """A TS graph is matched with its sides, counting repeated points (2 OH)."""
    match = show(demo, case).match
    assert match is not None
    assert match.fit is fit
    assert bool(match.breaking) == (fit is not SideFit.UNMARKED)


def test_read_step_marks_the_same_bonds_when_swapped(demo: Demo) -> None:
    """The breaking and forming bonds are the graph's, whichever side is on the left."""
    step, swapped = show(demo, "plain"), show(demo, "plain", swap=True)
    assert [side.label for side in step.sides] == ["C#N", "[C-]#[NH+]"]
    assert [side.label for side in swapped.sides] == ["[C-]#[NH+]", "C#N"]
    assert step.match is not None
    assert swapped.match is not None
    assert step.match.breaking == swapped.match.breaking == ((0, 2),)
    assert step.match.forming == swapped.match.forming == ((1, 2),)


@pytest.mark.parametrize(
    ("graph_type", "change", "fit"),
    [
        (
            protomol.ReactionGraph,
            {"check": GraphCheck.INCONSISTENT},
            SideFit.UNMARKED,
        ),
        (protomol.ReactionGraph, {"is_current": False}, SideFit.UNMARKED),
        (protomol.StereoMolGraph, {"graph": None}, SideFit.NONE),
    ],
)
def test_match_sides_needs_reliable_graphs(
    demo: Demo, graph_type: type, change: dict[str, Any], fit: SideFit
) -> None:
    """An unusable TS graph marks no bonds, and an unusable side is no match."""

    def edit(assignment: dict[str, Any]) -> None:
        if isinstance(assignment["graph"], graph_type):
            assignment.update(change)

    step = show(demo, "plain", edit)
    assert step.match is not None
    assert step.match.fit is fit
    assert step.ts is not None
    # An inconsistent graph is still drawn, but nothing else uses it
    inconsistent = "check" in change
    assert (step.ts.points[0].graph is None) == (fit is SideFit.UNMARKED)
    assert (step.ts.points[0].drawn_graph is None) == (
        fit is SideFit.UNMARKED and not inconsistent
    )


def test_match_sides_compares_ions_by_molecule() -> None:
    """H3O+ + OH- gives 2 H2O, whichever molecule holds which atom."""
    acid = protomol.MolGraph(
        symbols=("O", "H", "H", "H"), bonds=((0, 1), (0, 2), (0, 3)), charge=1, spin=0
    )
    base = protomol.MolGraph(symbols=("O", "H"), bonds=((0, 1),), charge=-1, spin=0)
    water = protomol.MolGraph(symbols=("H", "O", "H"), bonds=((0, 1), (1, 2)))
    transfer = protomol.ReactionGraph(
        symbols=("O", "H", "H", "H", "O", "H"),
        bonds=((0, 1), (0, 2), (0, 3), (3, 4), (4, 5)),
        breaking=((0, 3),),
        forming=((3, 4),),
        spin=0,
        reactant_fragments=(
            protomol.Fragment(atoms=(0, 1, 2, 3), charge=1, spin=0),
            protomol.Fragment(atoms=(4, 5), charge=-1, spin=0),
        ),
    )
    ts, ions, waters = (
        bare_stage(transfer),
        bare_stage(base, acid),
        bare_stage(water, water),
    )
    assert match_sides(ts, ions, waters).fit is SideFit.ONE_WAY
    assert match_sides(ts, waters, ions).fit is SideFit.ONE_WAY
    assert match_sides(ts, ions, bare_stage(water)).fit is SideFit.NONE


def test_geometry_html_draws_marked_bonds_only_dashed() -> None:
    """A marked bond isn't also drawn solid, which would hide the dashes."""
    water = autogeom.from_smiles("O")
    html = geometry_html(water, {"red": [(0, 1)]}, [(0, 1), (0, 2)])
    assert html.count('"dashed": true') == 1
    assert "  1  3  1  0" in html
    assert "  1  2  1  0" not in html


@pytest.mark.parametrize(
    ("case", "views"),
    [
        ("plain", 3),
        ("perceived", 3),
        ("mismatch", 3),
        ("barrierless", 2),
        ("exchange", 5),
    ],
)
def test_page_shows_each_step(
    monkeypatch: pytest.MonkeyPatch, demo: Demo, case: str, views: int
) -> None:
    """The page draws every point of a step, and swaps its sides on request."""
    path, step_ids = demo
    at = open_step(monkeypatch, path, step_ids[case])
    assert len(at.get("iframe")) == views
    at.toggle(key=f"swap_{step_ids[case]}").set_value(True).run()
    assert not at.exception
    assert len(at.get("iframe")) == views


def test_title_reads_as_the_panels_do(
    monkeypatch: pytest.MonkeyPatch, demo: Demo
) -> None:
    """The left side of the title is the left panel."""
    path, step_ids = demo
    for case in ("plain", "barrierless", "shared"):
        at = open_step(monkeypatch, path, step_ids[case])
        title = next(m.value for m in at.markdown if "⇌" in m.value)
        labels = [link.proto.label for link in at.get("page_link")]
        panel = labels[1].replace(" ×", "")  # noqa: RUF001  (the first is the home link)
        assert panel in title.split(" ⇌ ")[0].split(" + ")


def test_page_links_a_validation_to_its_calculation(
    monkeypatch: pytest.MonkeyPatch, demo: Demo
) -> None:
    """The IRC of the plain step has a link that opens the IRC calculation."""
    path, step_ids = demo
    at = open_step(monkeypatch, path, step_ids["plain"])
    (link,) = (x for x in at.get("page_link") if x.proto.label.startswith("irc: "))
    params = dict(parse_qsl(link.proto.query_string))
    at.switch_page("app_pages/tables.py")
    for name, value in params.items():
        at.query_params[name] = value
    at.run()
    assert not at.exception
    assert at.session_state.table == "calculation"
    assert at.subheader[0].value.startswith("irc")


def open_step(monkeypatch: pytest.MonkeyPatch, path: Path, step_id: str) -> AppTest:
    """Open the page of a reaction."""
    monkeypatch.setenv(DB_ENV, str(path))
    at = AppTest.from_file(str(APP), default_timeout=30).run()
    at.switch_page("app_pages/reaction.py")
    at.query_params["id"] = step_id
    at.run()
    assert not at.exception
    return at
