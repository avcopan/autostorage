"""What the page shows of a stage and a step: points, sides, and the TS's bonds.

Nothing here draws or is stored. The database doesn't say which end of a transition
state's graph is which side of its step, so `match_sides` compares them.
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

import protomol

from ..types import GraphCheck
from .database import Record
from .labels import Labels, PointName, label_of, short_id

Bond = tuple[int, int]
Data = Mapping[str, Sequence[Record]]


@dataclass(frozen=True)
class StagePoint:
    """A stationary point in a stage.

    Attributes:
        id: The point's ID.
        name: What the point is called.
        count: How many times it occurs in the stage.
        level: The level of theory it was found at.
        status: Whether it is validated, and whether it is a pseudo point.
        geometry: Its geometry record, or `None` if that is missing.
        graph: The graph of its current assignment, if that can be relied on.
        graph_problem: Why there is no `graph`.
        drawn_graph: The graph of its current assignment, reliable or not.
    """

    id: Any
    name: str
    count: int
    level: str
    status: str
    geometry: Record | None
    graph: protomol.AnyGraph | None
    graph_problem: str | None
    drawn_graph: protomol.AnyGraph | None = None


@dataclass(frozen=True)
class Stage:
    """A stage, with its label and its points by name."""

    id: Any
    label: str
    points: list[StagePoint]


class SideFit(Enum):
    """How the two ends of a transition state's graph fit the two sides of its step."""

    ONE_WAY = "one way"
    EITHER_WAY = "either way"
    NONE = "none"
    """They don't fit, or a side's graph is missing."""
    UNMARKED = "unmarked"
    """The transition state's graph has no bonds to mark."""


@dataclass(frozen=True)
class SideMatch:
    """The bonds that a transition state's graph says form or break.

    Attributes:
        fit: How the graph fits the step's sides.
        message: The fit in words, with the reason if there is none.
        breaking: The bonds that the graph calls breaking.
        forming: The bonds that the graph calls forming.
    """

    fit: SideFit
    message: str
    breaking: tuple[Bond, ...] = ()
    forming: tuple[Bond, ...] = ()


@dataclass(frozen=True)
class Step:
    """A step as it is shown.

    Attributes:
        sides: The two sides, in the order shown. It carries no direction.
        ts: The transition state's stage, or `None` for a barrierless step.
        match: How the transition state's graph fits the sides, if there is one.
        validations: Each validation's method, calculation label and calculation ID.
    """

    sides: tuple[Stage, Stage]
    ts: Stage | None
    match: SideMatch | None
    validations: list[tuple[str, str, Any]]


def read_step(
    record: Record,
    data: Data,
    labels: Labels,
    names: Mapping[Any, PointName],
    *,
    swap: bool = False,
) -> Step:
    """Return a step record as it is shown.

    The stored order of the sides is arbitrary (by ID), so they are ordered by label, or
    the other way around with `swap`.
    """
    first, second = sorted(
        (
            read_stage(record[column], data, labels, names)
            for column in ("stage_id1", "stage_id2")
        ),
        key=lambda stage: (stage.label, str(stage.id)),
        reverse=swap,
    )
    ts = match = None
    if record["stage_id_ts"] is not None:
        ts = read_stage(record["stage_id_ts"], data, labels, names)
        match = match_sides(ts, first, second)
    ids = {
        link["validation_id"]
        for link in data.get("step_validation_link", [])
        if link["step_id"] == record["id"]
    }
    validations = [
        (
            validation["method"],
            label_of(labels, "calculation", validation["calculation_id"]),
            validation["calculation_id"],
        )
        for validation in data.get("validation", [])
        if validation["id"] in ids
    ]
    return Step((first, second), ts, match, validations)


def read_stage(
    stage_id: object, data: Data, labels: Labels, names: Mapping[Any, PointName]
) -> Stage:
    """Return a stage with its points, sorted by name."""
    counts = {
        link["stationary_id"]: link["count"]
        for link in data.get("stage_stationary_link", [])
        if link["stage_id"] == stage_id
    }
    points = [
        _stage_point(record, counts[record["id"]], data, labels, names)
        for record in data.get("stationary_point", [])
        if record["id"] in counts
    ]
    points.sort(key=lambda point: (point.name, str(point.id)))
    label = label_of(labels, "stage", stage_id).removeprefix("[TS] ")
    return Stage(stage_id, label, points)


def match_sides(ts: Stage, first: Stage, second: Stage) -> SideMatch:
    """Compare the two ends of a transition state's graph with a step's sides.

    A side fits an end if they have the same molecules: the same connectivity and
    charge, whatever their stereo and spin.
    """
    gra = ts.points[0].graph if ts.points else None
    if not isinstance(gra, protomol.ReactionGraph | protomol.StereoReactionGraph):
        reason = "the transition state's graph isn't a reaction graph"
        if not ts.points:
            reason = "the transition state has no point"
        elif gra is None:
            reason = f"{ts.points[0].name}: {ts.points[0].graph_problem}"
        return SideMatch(SideFit.UNMARKED, f"No bonds are marked: {reason}.")

    breaking, forming = gra.breaking, gra.forming
    unknown = next(
        (p for s in (first, second) for p in s.points if p.graph is None), None
    )
    if unknown is not None:
        reason = f"{unknown.name}: {unknown.graph_problem}"
        message = f"The transition state can't be compared with the sides. {reason}."
        return SideMatch(SideFit.NONE, message, breaking, forming)

    ends = [_molecules(protomol.reactants(gra)), _molecules(protomol.products(gra))]
    fits = [
        [_same_molecules(_contents(s), end) for end in ends] for s in (first, second)
    ]
    forward = fits[0][0] and fits[1][1]
    backward = fits[0][1] and fits[1][0]
    if forward and backward:
        message = "The transition state's graph fits the sides either way around."
        return SideMatch(SideFit.EITHER_WAY, message, breaking, forming)
    if forward or backward:
        message = "The transition state's graph connects these two sides."
        return SideMatch(SideFit.ONE_WAY, message, breaking, forming)
    misfits = [
        s.label for s, fit in zip((first, second), fits, strict=True) if not any(fit)
    ]
    reason = (
        f"neither end of it is {' or '.join(dict.fromkeys(misfits))}"
        if misfits
        else "both sides are the same end of it"
    )
    message = f"The transition state's graph doesn't connect these two sides: {reason}."
    return SideMatch(SideFit.NONE, message, breaking, forming)


def current_graph(
    point_id: object, data: Data
) -> tuple[protomol.AnyGraph | None, str | None]:
    """Return a point's current graph, and why it can't be relied on, if it can't."""
    for record in data.get("graph_assignment", []):
        if record["stationary_id"] == point_id and record["is_current"]:
            return assigned_graph(record)
    return None, "it has no graph"


def assigned_graph(record: Record) -> tuple[protomol.AnyGraph | None, str | None]:
    """Return an assignment's graph, and why it can't be relied on, if it can't."""
    if record["graph"] is None:
        return None, "no graph could be read from its geometry"
    if record["check"] == GraphCheck.INCONSISTENT:
        return record["graph"], "its graph doesn't agree with its geometry"
    return record["graph"], None


def _stage_point(
    record: Record,
    count: int,
    data: Data,
    labels: Labels,
    names: Mapping[Any, PointName],
) -> StagePoint:
    calculation = _find(data, "calculation", record["calculation_id"])
    level = "unknown level"
    if calculation is not None:
        level = label_of(labels, "model", calculation["model_id"])
    status = "validated" if record["is_validated"] else "not validated"
    if record["is_pseudo"]:
        status = f"pseudo point, {status}"
    graph, problem = current_graph(record["id"], data)
    name = names.get(record["id"])
    return StagePoint(
        id=record["id"],
        name=short_id(record["id"]) if name is None else name.text,
        count=count,
        level=level,
        status=status,
        geometry=_find(data, "geometry", record["geometry_id"]),
        graph=graph if problem is None else None,
        graph_problem=problem,
        drawn_graph=graph,
    )


def _find(data: Data, table: str, key: object) -> Record | None:
    return next((r for r in data.get(table, []) if r["id"] == key), None)


def _contents(stage: Stage) -> list[protomol.MolGraph]:
    """Return every molecule in a stage, repeated by its point's count."""
    return [
        molecule
        for point in stage.points
        if isinstance(point.graph, protomol.MolGraph | protomol.StereoMolGraph)
        for molecule in _molecules(point.graph) * point.count
    ]


def _molecules(
    gra: protomol.MolGraph | protomol.StereoMolGraph,
) -> list[protomol.MolGraph]:
    """Return each connected piece of a graph as a graph of its own, without stereo."""
    molecules = []
    for fragment in gra.fragments:
        index = {atom: i for i, atom in enumerate(fragment.atoms)}
        molecules.append(
            protomol.MolGraph(
                symbols=tuple(gra.symbols[atom] for atom in fragment.atoms),
                bonds=tuple((index[i], index[j]) for i, j in gra.bonds if i in index),
                charge=fragment.charge,
                spin=fragment.spin,
            )
        )
    return molecules


def _same_molecules(
    first: Sequence[protomol.MolGraph], second: Sequence[protomol.MolGraph]
) -> bool:
    """Whether two collections hold the same molecules, in any order."""
    left = list(second)
    for molecule in first:
        i = next((i for i, m in enumerate(left) if _same_molecule(molecule, m)), None)
        if i is None:
            return False
        del left[i]
    return not left


def _same_molecule(first: protomol.MolGraph, second: protomol.MolGraph) -> bool:
    if Counter(first.symbols) != Counter(second.symbols):
        return False
    try:  # compared at one spin, since `isomorphism` tells spins apart
        second = protomol.MolGraph(
            symbols=second.symbols,
            bonds=second.bonds,
            charge=second.charge,
            spin=first.spin,
        )
    except protomol.GraphError:  # its bonds don't allow the first one's spin
        return False
    return protomol.isomorphism(first, second) is not None
