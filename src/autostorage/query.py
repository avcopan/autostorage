"""Query statement factories for the AutoStorage schema.

Each function returns a statement to run with `session.exec(...)`. Filters are
optional, and combine with AND. A row is selected once, however many ways it matches,
and in no particular order: add `.order_by(...)` before paging with `.limit(...)`.
"""

from collections.abc import Iterable
from typing import Any

from autogeom import Geometry
from sqlalchemy import ColumnElement, inspect
from sqlmodel import col, or_, select
from sqlmodel.sql.expression import SelectOfScalar

from .domain import Model
from .identity import IdentityAlgorithm
from .model_hash import ModelHashAlgorithm, exact_hash
from .models import (
    CalculationGeometryLink,
    CalculationRow,
    GeometryRow,
    GraphAssignmentRow,
    IdentityAlgorithmRow,
    IdentityRow,
    IdentityStationaryLink,
    ModelHashAlgorithmRow,
    ModelHashLink,
    ModelHashRow,
    ModelRow,
    PropertyKindRow,
    PropertyValueRow,
    StageStationaryLink,
    StationaryPointRow,
    StepRow,
    geometry_hash,
    identity_value_hash,
)
from .property import PropertyKind
from .types import GraphCheck, GraphSource, Role

__all__ = [
    "calculations",
    "graph_assignments",
    "identities",
    "model_by_hash",
    "property_values",
    "stationary_points",
    "steps",
]

type AnyIdentityAlgorithm = IdentityAlgorithm | IdentityAlgorithmRow | str
"""An identity algorithm, its row, or its name."""

type Identity = IdentityRow | tuple[AnyIdentityAlgorithm, str]
"""An identity row, or an algorithm and a value."""


def stationary_points(  # noqa: PLR0913
    *,
    identity: Identity | None = None,
    unidentified_by: AnyIdentityAlgorithm | None = None,
    level: Model | None = None,
    calc_type: str | None = None,
    order: int | None = None,
    has_steps: bool | None = None,
    graph_source: GraphSource | None = None,
    include_pseudo: bool = False,
) -> SelectOfScalar[StationaryPointRow]:
    """Select stationary points.

    Args:
        identity: Identity of the points, as an `IdentityRow` or an algorithm and
            value, e.g. ``(rdkit_inchi, "InChI=1S/H2O/h1H2")``.
        unidentified_by: Algorithm that gave the points no identity.
        level: Level of theory of the calculation that found the points (see
            `calculations`). Their geometries can have properties at other levels.
        calc_type: Type of the calculation that found the points.
        order: Order of the points: 0 for minima, 1 for saddle points.
        has_steps: Whether the points are in any stage of a step.
        graph_source: Source of the points' current graph assignment, e.g.
            `GraphSource.PERCEIVED` with ``order=1`` for saddle points whose graph
            is only perceived. `CALLER` matches a caller's own graph, current
            because nothing corrects it or it is forced. `CORRECTION` matches any
            graph correction. `PERCEIVED` matches a perception, and a graph
            correction whose chain of `corrects` leads back to one, so it overlaps
            `CORRECTION` but never `CALLER`.
        include_pseudo: Whether to also select pseudo stationary points.
    """
    stmt = select(StationaryPointRow)
    point_id = col(StationaryPointRow.id)
    if identity is not None:
        stmt = stmt.where(point_id.in_(_point_ids(identity)))
    if unidentified_by is not None:
        identified = (
            select(IdentityStationaryLink.stationary_id)
            .join(
                target=IdentityRow,
                onclause=col(IdentityRow.id) == col(IdentityStationaryLink.identity_id),
            )
            .where(col(IdentityRow.algorithm_name) == _name(unidentified_by))
        )
        stmt = stmt.where(point_id.not_in(identified))
    if level is not None or calc_type is not None:
        found_by = calculations(level=level, calc_type=calc_type)
        stmt = stmt.where(
            col(StationaryPointRow.calculation_id).in_(
                found_by.with_only_columns(col(CalculationRow.id))
            )
        )
    if order is not None:
        stmt = stmt.where(col(StationaryPointRow.order) == order)
    if has_steps is not None:
        in_step = (
            select(StageStationaryLink.stationary_id)
            .join(
                target=StepRow,
                onclause=or_(
                    *(stage == col(StageStationaryLink.stage_id) for stage in _STAGES)
                ),
            )
            .where(col(StageStationaryLink.stationary_id) == point_id)
            .exists()
        )
        stmt = stmt.where(in_step if has_steps else ~in_step)
    if graph_source is not None:
        stmt = stmt.where(point_id.in_(_points_with_current_from(graph_source)))
    if not include_pseudo:
        stmt = stmt.where(col(StationaryPointRow.is_pseudo).is_(False))
    return stmt


def graph_assignments(
    *,
    check: GraphCheck | None = None,
    is_corrected: bool | None = None,
    source: GraphSource | None = None,
) -> SelectOfScalar[GraphAssignmentRow]:
    """Select graph assignments, current or not.

    For example, ``graph_assignments(check=GraphCheck.INCONSISTENT)`` selects the
    assignments whose graph disagrees with their point's geometry: missing or extra
    bonds, flipped stereo sites, reaction graphs the saddle point doesn't fit, and
    failed perceptions.

    Args:
        check: Result of the assignments' check against the geometry.
        is_corrected: Whether another assignment corrects them.
        source: Where their graph came from, e.g. `GraphSource.CORRECTION` for
            graph corrections.
    """
    stmt = select(GraphAssignmentRow)
    if check is not None:
        stmt = stmt.where(col(GraphAssignmentRow.check) == check)
    if is_corrected is not None:
        corrected = select(GraphAssignmentRow.corrects_id).where(
            col(GraphAssignmentRow.corrects_id).is_not(None)
        )
        assignment_id = col(GraphAssignmentRow.id)
        stmt = stmt.where(
            assignment_id.in_(corrected)
            if is_corrected
            else assignment_id.not_in(corrected)
        )
    if source is not None:
        stmt = stmt.where(col(GraphAssignmentRow.source) == source)
    return stmt


def calculations(
    *,
    geometry: Geometry | None = None,
    level: Model | None = None,
    calc_type: str | None = None,
) -> SelectOfScalar[CalculationRow]:
    """Select calculations, e.g. to check whether one was already run.

    Args:
        geometry: Input geometry. Any equal geometry matches, stored or not.
        level: Model at the same level of theory, stored or not: the program, method,
            basis and keywords are equal (`exact_hash`), but the program version can
            differ. A stored model without that hash matches only itself.
        calc_type: Type of the calculation.
    """
    stmt = select(CalculationRow)
    if geometry is not None:
        started = (
            select(CalculationGeometryLink.calculation_id)
            .join(
                target=GeometryRow,
                onclause=col(GeometryRow.id)
                == col(CalculationGeometryLink.geometry_id),
            )
            .where(
                col(CalculationGeometryLink.role) == Role.INPUT,
                col(GeometryRow.hash) == geometry_hash(geometry),
            )
        )
        stmt = stmt.where(col(CalculationRow.id).in_(started))
    if level is not None:
        stmt = stmt.where(_is_at_level(level))
    if calc_type is not None:
        stmt = stmt.where(col(CalculationRow.calc_type) == calc_type)
    return stmt


def property_values(
    kind: PropertyKind | PropertyKindRow | str | None = None,
    *,
    geometry: Geometry | Iterable[Geometry] | None = None,
    level: Model | None = None,
) -> SelectOfScalar[PropertyValueRow]:
    """Select property values.

    Values are stored compressed, so they can't be compared or sorted in a statement.

    Args:
        kind: Property kind, its row, or its name, e.g. ``"energy"``.
        geometry: One or more geometries that the values belong to. Any equal
            geometry matches, stored or not.
        level: Level of theory of the values (see `calculations`).
    """
    stmt = select(PropertyValueRow)
    if kind is not None:
        stmt = stmt.where(col(PropertyValueRow.property_kind_name) == _name(kind))
    if geometry is not None:
        geos = [geometry] if isinstance(geometry, Geometry) else geometry
        geo_ids = select(GeometryRow.id).where(
            col(GeometryRow.hash).in_([geometry_hash(geo) for geo in geos])
        )
        stmt = stmt.where(col(PropertyValueRow.geometry_id).in_(geo_ids))
    if level is not None:
        calc_ids = select(CalculationRow.id).where(_is_at_level(level))
        stmt = stmt.where(col(PropertyValueRow.calculation_id).in_(calc_ids))
    return stmt


def steps(
    *, point: StationaryPointRow | None = None, identity: Identity | None = None
) -> SelectOfScalar[StepRow]:
    """Select reaction steps, including those that involve pseudo stationary points.

    Args:
        point: Stationary point in any stage of the steps: reactants, products, or
            transition state.
        identity: Identity of a point in any stage of the steps (see
            `stationary_points`).
    """
    stmt = select(StepRow)
    link_point_id = col(StageStationaryLink.stationary_id)
    conditions: list[ColumnElement[bool]] = []
    if point is not None:
        conditions.append(link_point_id == point.id)
    if identity is not None:
        conditions.append(link_point_id.in_(_point_ids(identity)))
    for condition in conditions:
        stage_ids = select(StageStationaryLink.stage_id).where(condition)
        stmt = stmt.where(or_(*(stage.in_(stage_ids) for stage in _STAGES)))
    return stmt


def identities(
    algorithm: AnyIdentityAlgorithm,
    *,
    order: int | None = None,
    include_pseudo: bool = False,
) -> SelectOfScalar[IdentityRow]:
    """Select the identities that an algorithm gave to stored stationary points.

    For example, ``identities(rdkit_smiles, order=0)`` selects the species.

    Args:
        algorithm: Identity algorithm, its row, or its name.
        order: Order of the points: 0 for minima, 1 for saddle points.
        include_pseudo: Whether to also select identities that only pseudo stationary
            points have.
    """
    points = stationary_points(order=order, include_pseudo=include_pseudo)
    identity_ids = select(IdentityStationaryLink.identity_id).where(
        col(IdentityStationaryLink.stationary_id).in_(
            points.with_only_columns(col(StationaryPointRow.id))
        )
    )
    return select(IdentityRow).where(
        col(IdentityRow.algorithm_name) == _name(algorithm),
        col(IdentityRow.id).in_(identity_ids),
    )


def model_by_hash(
    algorithm: ModelHashAlgorithm | ModelHashAlgorithmRow | str,
    value: str,
) -> SelectOfScalar[ModelRow]:
    """Select models with a given hash value.

    Args:
        algorithm: Model hash algorithm, e.g. `autostorage.minimal_hash`, a
            `ModelHashAlgorithmRow`, or an algorithm name.
        value: Hash value, e.g. ``"b3lyp/6-31g*"``.
    """
    return (
        select(ModelRow)
        .join(
            target=ModelHashLink,
            onclause=col(ModelHashLink.model_id) == col(ModelRow.id),
        )
        .join(
            target=ModelHashRow,
            onclause=col(ModelHashRow.id) == col(ModelHashLink.hash_id),
        )
        .where(
            col(ModelHashRow.value) == value,
            col(ModelHashRow.algorithm_name) == _name(algorithm),
        )
    )


_STAGES = (col(StepRow.stage_id1), col(StepRow.stage_id2), col(StepRow.stage_id_ts))
"""Columns for the stages of a step."""


def _name(
    item: AnyIdentityAlgorithm
    | ModelHashAlgorithm
    | ModelHashAlgorithmRow
    | PropertyKind
    | PropertyKindRow,
) -> str:
    """Return the name of a registry entry or its row."""
    return item if isinstance(item, str) else item.name


def _points_with_current_from(source: GraphSource) -> SelectOfScalar[Any]:
    """Select the IDs of the points whose current assignment is from `source`.

    For `GraphSource.PERCEIVED`, follows a graph correction's `corrects` back to
    the assignment it started from, in a recursive query.
    """
    assignment_id = col(GraphAssignmentRow.id)
    stmt = select(GraphAssignmentRow.stationary_id).where(
        col(GraphAssignmentRow.is_current).is_(True)
    )
    if source != GraphSource.PERCEIVED:
        return stmt.where(col(GraphAssignmentRow.source) == source)
    # Each assignment with the source of the first in its chain of `corrects`
    chain = (
        select(assignment_id, col(GraphAssignmentRow.source).label("origin"))
        .where(col(GraphAssignmentRow.corrects_id).is_(None))
        .cte("graph_assignment_chain", recursive=True)
    )
    chain = chain.union_all(
        select(assignment_id, chain.c.origin).join(
            chain, col(GraphAssignmentRow.corrects_id) == chain.c.id
        )
    )
    from_perception = select(chain.c.id).where(chain.c.origin == source)
    return stmt.where(assignment_id.in_(from_perception))


def _point_ids(identity: Identity) -> SelectOfScalar[Any]:
    """Select the IDs of the stationary points with an identity."""
    stmt = select(IdentityStationaryLink.stationary_id)
    if isinstance(identity, IdentityRow):
        return stmt.where(col(IdentityStationaryLink.identity_id) == identity.id)
    algorithm, value = identity
    return stmt.join(
        target=IdentityRow,
        onclause=col(IdentityRow.id) == col(IdentityStationaryLink.identity_id),
    ).where(
        col(IdentityRow.value_hash) == identity_value_hash(value),
        col(IdentityRow.algorithm_name) == _name(algorithm),
    )


def _is_at_level(model: Model) -> ColumnElement[bool]:
    """Return the condition that a calculation is at the level of theory of `model`."""
    model_id = col(CalculationRow.model_id)
    if isinstance(model, ModelRow) and inspect(model).has_identity:
        # Use its stored hash: without one, it is a level of its own
        hash_ids = (
            select(ModelHashLink.hash_id)
            .join(
                target=ModelHashRow,
                onclause=col(ModelHashRow.id) == col(ModelHashLink.hash_id),
            )
            .where(
                col(ModelHashLink.model_id) == model.id,
                col(ModelHashRow.algorithm_name) == exact_hash.name,
            )
        )
        same = select(ModelHashLink.model_id).where(
            col(ModelHashLink.hash_id).in_(hash_ids)
        )
        return or_(model_id == model.id, model_id.in_(same))
    same = model_by_hash(exact_hash, exact_hash.hash(model))
    return model_id.in_(same.with_only_columns(col(ModelRow.id)))
