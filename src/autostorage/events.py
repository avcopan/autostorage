"""SQLAlchemy ORM event listeners for validation and auto-managed identities.

The session-level listeners in this module are registered on `AutostorageSession`
(returned by `Database.session()`), so they do not affect unrelated SQLAlchemy
sessions in the same process.
"""

import warnings
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any

import numpy as np
import pint
import protomol
from amchi import AmchiError
from autogeom import GeometryConversionError, ureg
from autogeom.vib import PESPoint, stationary_point_order, vibrational_analysis
from protomol import (
    AnyGraph,
    MolGraph,
    StereoMolGraph,
    StereoReactionGraph,
    from_geometry,
)
from rdkit import __version__ as rdkit_version
from sqlalchemy import event, inspect
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Mapper, UOWTransaction, aliased
from sqlmodel import Session, col, select

from ._version import __version__
from .identity import (
    IdentityAlgorithm,
    IdentityAlgorithmRegistry,
    IdentityResult,
    _is_reaction,
)
from .model_hash import ModelHashAlgorithm, ModelHashAlgorithmRegistry
from .models import (
    GeometryRow,
    GeometryTrajectoryLink,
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
    StageRow,
    StageStationaryLink,
    StationaryPointRow,
    StepRow,
    TrajectoryAxisRow,
    TrajectoryRow,
    geometry_hash,
    identity_value_hash,
    stage_hash,
)
from .property import PropertyKindRegistry, hessian_property_kind
from .types import AxisKind, GraphCheck, GraphSource


class AutostorageSession(Session):
    """`sqlmodel.Session` with autostorage's validation and identity listeners."""


class IdentityGenerationWarning(UserWarning):
    """An identity algorithm could not generate an identity for a geometry."""


class ModelHashGenerationWarning(UserWarning):
    """A model hash algorithm could not hash a model."""


class StationaryOrderWarning(UserWarning):
    """A stationary point's Hessian does not have the point's `order`."""


# Errors that the built-in identity functions raise for unsupported or unperceivable
# geometries (e.g. metals, no valid Lewis structure, failed InChI generation, a charge
# or an ill-defined stereo parity in amchi), and that graph perception raises
# (`protomol.GraphError` is a `ValueError`).
_IDENTITY_ERRORS = (
    AmchiError,
    GeometryConversionError,
    NotImplementedError,
    ValueError,
)

# Errors that a model hash function raises for a model it can't hash (e.g.
# keywords that aren't JSON-serializable).
_MODEL_HASH_ERRORS = (TypeError, ValueError, NotImplementedError)

# Model hash values must be shorter than this (portable as an indexed VARCHAR).
MAX_MODEL_HASH_LENGTH = 255

# Atoms closer than this (Angstrom) are taken for an error. The shortest bond, H2, is
# 0.74 Angstrom, so this leaves room for compressed structures.
MIN_ATOM_DISTANCE = 0.1

# Columns of a stored graph assignment that can't be edited: its claim (except
# `is_forced`, which isn't enforced) and where it came from
_FROZEN_FIELDS = (
    "graph",
    "source",
    "corrects_id",
    "stationary_id",
    "autostorage_version",
    "rdkit_version",
    "created_at",
)


def create_identity_algorithms(session: Session) -> None:
    """Create or update a row for every registered identity algorithm."""
    for alg in _ordered_algorithms():
        parent_name = alg.parent.name if alg.parent is not None else None
        row = session.get(IdentityAlgorithmRow, alg.name)
        if row is None:
            row = IdentityAlgorithmRow(name=alg.name, kind=alg.kind)
            session.add(row)
        row.kind = alg.kind
        row.parent_algorithm_name = parent_name
    session.commit()


def create_model_hash_algorithms(session: Session) -> None:
    """Create or update a row for every registered model hash algorithm."""
    for alg in ModelHashAlgorithmRegistry.algorithms:
        row = session.get(ModelHashAlgorithmRow, alg.name)
        if row is None:
            row = ModelHashAlgorithmRow(name=alg.name, kind=alg.kind)
            session.add(row)
        row.kind = alg.kind
    session.commit()


def create_property_kinds(session: Session) -> None:
    """Create a row for every registered property kind that is missing one.

    Raises:
        ValueError: If a stored kind's units differ from the registered ones, since
            its stored values would then be misread.
    """
    for prop_kind in PropertyKindRegistry.property_kinds:
        row = session.get(PropertyKindRow, prop_kind.name)
        if row is None:
            session.add(PropertyKindRow(name=prop_kind.name, units=prop_kind.units))
        elif row.units != prop_kind.units:
            msg = (
                f"Property kind {prop_kind.name!r} is stored in {row.units!r}, but "
                f"registered with units {prop_kind.units!r}."
            )
            raise ValueError(msg)
    session.commit()


@event.listens_for(GeometryRow, "before_insert")
@event.listens_for(GeometryRow, "before_update")
def set_geometry_hash(
    mapper: Mapper[GeometryRow],  # noqa: ARG001
    connection: Connection,  # noqa: ARG001
    target: GeometryRow,
) -> None:
    """Set `hash`, whose unique index rejects duplicate geometries."""
    target.hash = geometry_hash(target)


@event.listens_for(IdentityRow, "before_insert")
@event.listens_for(IdentityRow, "before_update")
def set_identity_value_hash(
    mapper: Mapper[IdentityRow],  # noqa: ARG001
    connection: Connection,  # noqa: ARG001
    target: IdentityRow,
) -> None:
    """Set `value_hash`, which identities are unique and looked up by."""
    target.value_hash = identity_value_hash(target.value)


@event.listens_for(StepRow, "before_insert")
@event.listens_for(StepRow, "before_update")
def sort_step_stage_ids(
    mapper: Mapper[StepRow],  # noqa: ARG001
    connection: Connection,  # noqa: ARG001
    target: StepRow,
) -> None:
    """Auto-sort stage_id1 and stage_id2 so stage_id1 <= stage_id2."""
    if (
        target.stage_id1 is not None
        and target.stage_id2 is not None
        and target.stage_id1 > target.stage_id2
    ):
        target.stage_id1, target.stage_id2 = target.stage_id2, target.stage_id1


@event.listens_for(StepRow, "before_insert")
@event.listens_for(StepRow, "before_update")
def verify_step_barrierless_consistency(
    mapper: Mapper[StepRow],  # noqa: ARG001
    connection: Connection,  # noqa: ARG001
    target: StepRow,
) -> None:
    """Verify that `is_barrierless` is True exactly when `stage_id_ts` is None."""
    has_ts = target.stage_id_ts is not None
    if target.is_barrierless == has_ts:
        msg = (
            "Step with transition state (stage_id_ts!=None) must have "
            "is_barrierless=False"
            if has_ts
            else "Barrierless step (stage_id_ts=None) must have is_barrierless=True"
        )
        raise ValueError(msg)


@event.listens_for(StepRow, "before_insert")
@event.listens_for(StepRow, "before_update")
def verify_step_no_barrierless_self_reaction(
    mapper: Mapper[StepRow],  # noqa: ARG001
    connection: Connection,  # noqa: ARG001
    target: StepRow,
) -> None:
    """Verify that a step from a stage to itself has a transition state.

    A conformational TS between copies of one point is a self-reaction, but A -> A
    with no barrier is no step.
    """
    if target.stage_id1 == target.stage_id2 and target.stage_id_ts is None:
        msg = (
            f"Self-reaction step (stage_id1 == stage_id2 == {target.stage_id1}) "
            "must have a transition state (stage_id_ts!=None)"
        )
        raise ValueError(msg)


# Registered before the listeners that compute something from the geometries
@event.listens_for(AutostorageSession, "before_flush")
def verify_geometry_coordinates_before_flush(
    session: Session,
    flush_context: UOWTransaction,  # noqa: ARG001
    instances: object,  # noqa: ARG001
) -> None:
    """Verify that new or changed geometries have finite, distinct atom positions."""
    for geo_row in _pending(session, GeometryRow):
        problem = _coordinates_problem(geo_row)
        if problem is not None:
            msg = f"GeometryRow {geo_row.id} {problem}"
            raise ValueError(msg)


@event.listens_for(AutostorageSession, "before_flush")
def verify_stage_points_before_flush(
    session: Session,
    flush_context: UOWTransaction,  # noqa: ARG001
    instances: object,  # noqa: ARG001
) -> None:
    """Verify that each new or changed stage has a point, and a TS stage just one.

    A TS stage holds exactly one point, with count 1.
    """
    for stage in _changed_stages(session):
        links = _live_stage_links(session, stage)
        if not links:
            msg = f"StageRow {stage.id} has no stationary points."
            raise ValueError(msg)
        if stage.is_ts and (len(links) != 1 or links[0].count != 1):
            counts = [link.count for link in links]
            msg = (
                f"TS StageRow {stage.id} must hold exactly one stationary point "
                f"with count 1, but has counts {counts}."
            )
            raise ValueError(msg)


@event.listens_for(AutostorageSession, "before_flush")
def set_stage_hash_before_flush(
    session: Session,
    flush_context: UOWTransaction,  # noqa: ARG001
    instances: object,  # noqa: ARG001
) -> None:
    """Set `hash` on new or changed stages; its unique index rejects duplicates.

    Runs before the flush, since a stage's links are separate rows that a mapper
    "before_insert" hook can't see.
    """
    for stage in _changed_stages(session):
        links = _live_stage_links(session, stage)
        pairs = [(link.point_id, link.count) for link in links]
        stage.hash = stage_hash(pairs, is_ts=stage.is_ts)


@event.listens_for(AutostorageSession, "before_flush")
def verify_step_stage_roles_before_flush(
    session: Session,
    flush_context: UOWTransaction,  # noqa: ARG001
    instances: object,  # noqa: ARG001
) -> None:
    """Verify that a step's `stage_ts` is a TS stage, and its other stages aren't."""
    for step in _steps_to_verify(session):
        for which in ("1", "2", "_ts"):
            stage = _step_stage(session, step, which)
            if stage is not None and stage.is_ts != (which == "_ts"):
                msg = (
                    f"StepRow {step.id} has StageRow {stage.id} as its stage{which}, "
                    f"which must have is_ts={which == '_ts'}."
                )
                raise ValueError(msg)


@event.listens_for(AutostorageSession, "before_flush")
def verify_step_balance_before_flush(
    session: Session,
    flush_context: UOWTransaction,  # noqa: ARG001
    instances: object,  # noqa: ARG001
) -> None:
    """Verify that a step's stages have the same elements and total charge.

    Elements and charges are summed over each stage's points, times their counts. Spin
    is not checked, since steps may be spin-forbidden.
    """
    for step in _steps_to_verify(session):
        stages = {
            which: _step_stage(session, step, which) for which in ("1", "2", "_ts")
        }
        compositions = {
            which: _stage_composition(session, stage)
            for which, stage in stages.items()
            if stage is not None
        }
        reference = compositions.get("1")
        if reference is None:
            continue
        for which in ("2", "_ts"):
            other = compositions.get(which)
            if other is not None and other != reference:
                diff = _composition_difference(reference, other)
                msg = (
                    f"StepRow {step.id} is unbalanced: stage{which} differs from "
                    f"stage1 by {diff}."
                )
                raise ValueError(msg)


@event.listens_for(AutostorageSession, "before_flush")
def verify_property_values_before_flush(
    session: Session,
    flush_context: UOWTransaction,  # noqa: ARG001
    instances: object,  # noqa: ARG001
) -> None:
    """Convert property values to their kind's native units and dtype, and validate.

    A `pint.Quantity` is converted to the kind's units; other values are assumed
    to be in those units already. NaN and infinite values are rejected.
    """
    for obj in _pending(session, PropertyValueRow):
        name = _property_kind_name(obj)
        geo_row = _resolve_geometry(session, obj)
        if name is None or geo_row is None:
            # Missing foreign keys are rejected by the database
            continue

        prop_kind = PropertyKindRegistry.get(name)
        where = (
            f"Property {name!r} for GeometryRow {geo_row.id} and "
            f"CalculationRow {obj.calculation_id}"
        )
        try:
            value = prop_kind.to_native(obj.value)
        except ValueError as err:
            msg = f"{where}: {err}"
            raise ValueError(msg) from err
        if not prop_kind.validation_fn(value, geo_row):
            msg = f"{where} does not match the expected shape."
            raise ValueError(msg)
        if not np.isfinite(value).all():
            msg = f"{where} has NaN or infinite values."
            raise ValueError(msg)
        obj.value = value


@event.listens_for(AutostorageSession, "before_flush")
def verify_valid_stationary_has_hessian(
    session: Session,
    flush_context: UOWTransaction,  # noqa: ARG001
    instances: object,  # noqa: ARG001
) -> None:
    """Verify that stationary points marked as validated have a Hessian."""
    for obj in _pending(session, StationaryPointRow):
        if not obj.is_validated:
            continue

        geo_row = _resolve_geometry(session, obj)
        if geo_row is not None and not _hessians(session, geo_row):
            msg = (
                "StationaryPointRow cannot be marked as validated without a "
                f"Hessian attached to its geometry (geometry_id={geo_row.id})"
            )
            raise ValueError(msg)


@event.listens_for(AutostorageSession, "before_flush")
def validate_stationary_order_before_flush(
    session: Session,
    flush_context: UOWTransaction,  # noqa: ARG001
    instances: object,  # noqa: ARG001
) -> None:
    """Set `is_validated` from whether the Hessians have the stationary point's order.

    Runs for new or modified stationary points, and for those whose geometry gains,
    changes, or loses a Hessian. A point is validated if every Hessian of its geometry
    has `order` negative eigenvalues (`autogeom.vib.stationary_point_order`);
    otherwise it is not, with a `StationaryOrderWarning`. Pseudo stationary points are
    skipped.
    """
    pending = _pending(session, StationaryPointRow)
    points = {id(stp): stp for stp in pending}
    for obj in (*session.new, *session.dirty, *session.deleted):
        if _is_hessian(obj) and (geo_row := _resolve_geometry(session, obj)):
            points.update({id(stp): stp for stp in geo_row.stationary_points})

    for stp in points.values():
        geo_row = _resolve_geometry(session, stp)
        if stp.is_pseudo or geo_row is None or stp in session.deleted:
            continue
        hessians = _hessians(session, geo_row)
        if not hessians:
            # A pending point marked as validated is rejected by
            # `verify_valid_stationary_has_hessian`
            if stp not in pending:
                stp.is_validated = False
            continue
        orders = [_hessian_order(geo_row, hess) for hess in hessians]
        stp.is_validated = all(order == stp.order for order in orders)
        if not stp.is_validated:
            msg = (
                f"StationaryPointRow {stp.id} has order {stp.order}, but the "
                f"Hessians of GeometryRow {geo_row.id} have orders {orders}; "
                "it is not validated."
            )
            warnings.warn(msg, StationaryOrderWarning, stacklevel=2)


@event.listens_for(AutostorageSession, "before_flush")
def verify_trajectory_geometry_ndim(
    session: Session,
    flush_context: UOWTransaction,  # noqa: ARG001
    instances: object,  # noqa: ARG001
) -> None:
    """Ensure each linked geometry's index length matches its trajectory's ndim.

    A trajectory without an ndim adopts the index length of its first indexed link.
    When its ndim changes, its stored links are checked too, so a trajectory never
    mixes geometries with and without an index.
    This runs before the flush (rather than in a mapper-level "before_insert"
    hook) so that the inferred `TrajectoryRow.ndim` is persisted too.
    """
    links = {id(link): link for link in _pending(session, GeometryTrajectoryLink)}
    for link in links.values():
        traj = _resolve_trajectory(session, link)
        if traj is not None and traj.ndim is None and link.index is not None:
            traj.ndim = len(link.index)
    for traj in _pending(session, TrajectoryRow):
        if _has_changes(traj, "ndim"):
            links.update((id(link), link) for link in traj.geometry_links)

    for link in links.values():
        traj = _resolve_trajectory(session, link)
        if traj is None or link in session.deleted:
            continue
        index_len = None if link.index is None else len(link.index)
        if index_len == traj.ndim:
            continue
        if index_len is None:
            msg = f"Geometry index is missing but trajectory ndim is {traj.ndim}"
        else:
            msg = (
                f"Geometry index length {index_len} does not match "
                f"trajectory ndim {traj.ndim}"
            )
        raise ValueError(msg)


@event.listens_for(AutostorageSession, "before_flush")
def fill_trajectory_axis_values(
    session: Session,
    flush_context: UOWTransaction,  # noqa: ARG001
    instances: object,  # noqa: ARG001
) -> None:
    """Validate trajectory axes, and fill in the values of their geometries.

    Missing values of measurable axes (distances, angles, dihedrals) are measured
    from each geometry, and `pint.Quantity` values are converted to the axis's
    units. Adding an axis to a trajectory fills in the values of its existing
    geometries. Registered after `verify_trajectory_geometry_ndim`, so that the
    inferred ndim is available.
    """
    # Rows aren't hashable, so they are keyed by `id()`
    axes_by_traj: dict[int, dict[int, TrajectoryAxisRow]] = {}

    def _axes(traj: TrajectoryRow) -> dict[int, TrajectoryAxisRow]:
        key = id(traj)
        if key not in axes_by_traj:
            axes_by_traj[key] = {axis.axis: axis for axis in traj.axes}
        return axes_by_traj[key]

    links = {id(link): link for link in _pending(session, GeometryTrajectoryLink)}
    for axis in _pending(session, TrajectoryAxisRow):
        traj = _resolve_trajectory(session, axis)
        _check_axis(axis, traj)
        if traj is not None:
            # Include axes linked only by foreign key
            _axes(traj)[axis.axis] = axis
            links.update((id(link), link) for link in traj.geometry_links)

    for link in links.values():
        traj = _resolve_trajectory(session, link)
        if traj is not None:
            _fill_link_values(session, link, traj, _axes(traj))


# Registered before the listener that reads the graphs
@event.listens_for(AutostorageSession, "before_flush")
def verify_graph_claims_unchanged_before_flush(
    session: Session,
    flush_context: UOWTransaction,  # noqa: ARG001
    instances: object,  # noqa: ARG001
) -> None:
    """Verify that what a stored graph assignment records as claimed isn't edited."""
    for assignment in session.dirty:
        if not isinstance(assignment, GraphAssignmentRow):
            continue
        changed = _changed_frozen_fields(session, assignment)
        if changed:
            msg = (
                f"GraphAssignmentRow {assignment.id} is stored, so its "
                f"{', '.join(changed)} can't be changed: add a new assignment instead."
            )
            raise ValueError(msg)


@event.listens_for(AutostorageSession, "before_flush")
def resolve_graphs_and_identities_before_flush(
    session: Session,
    flush_context: UOWTransaction,  # noqa: ARG001
    instances: object,  # noqa: ARG001
) -> None:
    """Set each point's current graph assignment, check it, then add identities.

    One listener, so that the steps run in this order: each reads what the one
    before it set (`is_current`).
    """
    _add_perceived_graph_assignments(session)
    _set_current_graph_assignments(session)
    _verify_graph_assignments(session)
    _check_graph_assignments(session)
    _add_registry_identities(session)


@event.listens_for(AutostorageSession, "before_flush")
def verify_identity_atom_maps_before_flush(
    session: Session,
    flush_context: UOWTransaction,  # noqa: ARG001
    instances: object,  # noqa: ARG001
) -> None:
    """Check that a new or changed link's `atom_map` permutes its point's atoms.

    Raises:
        ValueError: If an `atom_map` isn't a permutation of the point geometry's
            atom indices.
    """
    for link in _pending(session, IdentityStationaryLink):
        if link.atom_map is None:
            continue
        if link not in session.new and not _has_changes(link, "atom_map"):
            continue
        point = _resolve_point(session, link)
        if point is None:
            continue
        geo_row = _resolve_geometry(session, point)
        if geo_row is None or _is_permutation(link.atom_map, geo_row.atom_count):
            continue
        algorithm_name = _link_algorithm_name(session, link)
        msg = (
            f"atom_map {link.atom_map} of the {algorithm_name!r} identity of "
            f"StationaryPointRow {point.id} is not a permutation of its "
            f"{geo_row.atom_count} atoms."
        )
        raise ValueError(msg)


@event.listens_for(AutostorageSession, "before_flush")
def add_model_hashes_before_flush(
    session: Session,
    flush_context: UOWTransaction,  # noqa: ARG001
    instances: object,  # noqa: ARG001
) -> None:
    """Attach registry model hashes to new models.

    Generates and attaches a `ModelHashRow` for every registered algorithm that
    applies to the model's program (e.g. `minimal@1`, `exact@1`). Hashes of
    persisted models are regenerated if their program, method, basis or
    keywords change.
    """
    new = [obj for obj in session.new if isinstance(obj, ModelRow)]
    changed = [
        obj
        for obj in session.dirty
        if isinstance(obj, ModelRow) and _model_hash_inputs_changed(obj)
    ]
    if not new and not changed:
        return

    ctx = _ModelHashFlushContext(session=session)
    for row in changed:
        row.hash_links.clear()
    for row in new + changed:
        _attach_model_hashes(ctx, row)


def _ordered_algorithms() -> Iterator[IdentityAlgorithm]:
    """Yield registered algorithms (and their parents) with parents first."""
    seen: set[str] = set()

    def _visit(alg: IdentityAlgorithm) -> Iterator[IdentityAlgorithm]:
        if alg.name in seen:
            return
        if alg.parent is not None:
            yield from _visit(alg.parent)
        seen.add(alg.name)
        yield alg

    for alg in IdentityAlgorithmRegistry.algorithms:
        yield from _visit(alg)


def _pending[T](session: Session, cls: type[T]) -> list[T]:
    """Return new and modified objects of type `cls` in `session`.

    A list (rather than a generator) is returned, so that callers may modify the
    session while iterating.
    """
    return [obj for obj in (*session.new, *session.dirty) if isinstance(obj, cls)]


def _has_changes(obj: object, *names: str) -> bool:
    """Return whether any of the attributes `names` of `obj` changed."""
    state = inspect(obj)
    return any(state.attrs[name].history.has_changes() for name in names)


def _link_stage(session: Session, link: StageStationaryLink) -> StageRow | None:
    """Return the stage of `link`, via its relationship or foreign key."""
    if link.stage is not None:
        return link.stage
    if link.stage_id is not None:
        return session.get(StageRow, link.stage_id)
    return None


def _resolve_point(
    session: Session,
    obj: StageStationaryLink | IdentityStationaryLink | GraphAssignmentRow,
) -> StationaryPointRow | None:
    """Return the stationary point of `obj`, via its relationship or foreign key."""
    if obj.stationary is not None:
        return obj.stationary
    if obj.stationary_id is not None:
        return session.get(StationaryPointRow, obj.stationary_id)
    return None


def _live_stage_links(session: Session, stage: StageRow) -> list[StageStationaryLink]:
    """Return the links of `stage` that will remain after this flush.

    A link removed from its point's `stage_links` stays in the stage's list until
    the flush deletes it as an orphan, so it is left out here.
    """
    return [
        link
        for link in stage.stationary_links
        if link not in session.deleted
        and not (
            link.stationary is None
            and inspect(link).attrs["stationary"].history.deleted
        )
    ]


def _stages_changed_by(session: Session, obj: object) -> list[StageRow | None]:
    """Return the stages whose content a new or dirty `obj` changes."""
    if isinstance(obj, StageRow):
        changed = obj in session.new or _has_changes(obj, "stationary_links", "is_ts")
        return [obj] if changed else []
    if isinstance(obj, StageStationaryLink):
        if obj in session.new:
            return [_link_stage(session, obj)]
        fields = ("count", "stage", "stage_id", "stationary", "stationary_id")
        if not _has_changes(obj, *fields):
            return []
        old_stages = inspect(obj).attrs["stage"].history.deleted
        return [_link_stage(session, obj), *old_stages]
    if isinstance(obj, StationaryPointRow):
        removed = inspect(obj).attrs["stage_links"].history.deleted
        return [_link_stage(session, link) for link in removed]
    return []


def _changed_stages(session: Session) -> list[StageRow]:
    """Return new stages, and stages whose links or `is_ts` changed in this flush.

    A stage that loses a link only because its point is deleted is not included:
    stages are kept when their points are deleted.
    """
    candidates = [
        stage
        for obj in (*session.new, *session.dirty)
        for stage in _stages_changed_by(session, obj)
    ]
    for obj in session.deleted:
        if isinstance(obj, StageStationaryLink):
            point = _resolve_point(session, obj)
            if point is None or point not in session.deleted:
                candidates.append(_link_stage(session, obj))
    stages = {
        id(stage): stage
        for stage in candidates
        if stage is not None and stage not in session.deleted
    }
    return list(stages.values())


def _steps_to_verify(session: Session) -> list[StepRow]:
    """Return new and changed steps, and the steps of changed stages."""
    steps = {id(step): step for step in _pending(session, StepRow)}
    for stage in _changed_stages(session):
        steps.update((id(step), step) for step in stage.steps)
    return [step for step in steps.values() if step not in session.deleted]


def _step_stage(session: Session, step: StepRow, which: str) -> StageRow | None:
    """Return `step.stage<which>`, via its relationship or foreign key.

    A foreign key changed on its own wins over the relationship, which is then stale.
    """
    name, id_name = f"stage{which}", f"stage_id{which}"
    stage = getattr(step, name)
    is_stale = _has_changes(step, id_name) and not _has_changes(step, name)
    if stage is not None and not is_stale:
        return stage
    stage_id = getattr(step, id_name)
    return None if stage_id is None else session.get(StageRow, stage_id)


def _stage_composition(
    session: Session, stage: StageRow
) -> tuple[Counter[str], int] | None:
    """Return the element counts and total charge of `stage`, weighted by counts.

    Returns `None` if a point or geometry is missing (the database rejects those).
    """
    elements: Counter[str] = Counter()
    charge = 0
    for link in _live_stage_links(session, stage):
        point = _resolve_point(session, link)
        geo_row = None if point is None else _resolve_geometry(session, point)
        if geo_row is None:
            return None
        for symbol in geo_row.symbols:
            elements[symbol] += link.count
        charge += link.count * geo_row.charge
    return elements, charge


def _composition_difference(
    reference: tuple[Counter[str], int], other: tuple[Counter[str], int]
) -> str:
    """Describe how `other` differs from `reference` (e.g. ``H: -1, charge: +1``)."""
    (ref_elements, ref_charge), (elements, charge) = reference, other
    diffs = {
        symbol: elements[symbol] - ref_elements[symbol]
        for symbol in sorted(ref_elements.keys() | elements.keys())
    }
    diffs["charge"] = charge - ref_charge
    return ", ".join(f"{key}: {diff:+d}" for key, diff in diffs.items() if diff)


def _coordinates_problem(geo_row: GeometryRow) -> str | None:
    """Return what is wrong with a geometry's coordinates, if anything."""
    coordinates = np.asarray(geo_row.coordinates)
    if not np.isfinite(coordinates).all():
        return "has NaN or infinite coordinates."
    for i, position in enumerate(coordinates[:-1]):
        distances = np.linalg.norm(coordinates[i + 1 :] - position, axis=1)
        j = int(distances.argmin())
        if distances[j] < MIN_ATOM_DISTANCE:
            return (
                f"has atoms {i} and {i + 1 + j} only {distances[j]:.3f} Å apart "
                f"(the minimum is {MIN_ATOM_DISTANCE} Å)."
            )
    return None


def _property_kind_name(obj: PropertyValueRow) -> str | None:
    """Return the property kind name of `obj`, preferring the relationship.

    The `property_kind_name` foreign key is only synchronized from the
    `property_kind` relationship during the flush itself, after "before_flush".
    """
    if obj.property_kind is not None:
        return obj.property_kind.name
    return obj.property_kind_name


def _resolve_geometry(
    session: Session, obj: PropertyValueRow | StationaryPointRow
) -> GeometryRow | None:
    """Return the geometry of `obj`, via its relationship or foreign key."""
    if obj.geometry is not None:
        return obj.geometry
    if obj.geometry_id is not None:
        return session.get(GeometryRow, obj.geometry_id)
    return None


def _is_hessian(obj: object) -> bool:
    return (
        isinstance(obj, PropertyValueRow)
        and _property_kind_name(obj) == hessian_property_kind.name
    )


def _hessians(session: Session, geo_row: GeometryRow) -> list[PropertyValueRow]:
    """Return the Hessians stored, or pending, for `geo_row`."""
    pending = [
        obj
        for obj in session.new
        if isinstance(obj, PropertyValueRow)
        and (obj.geometry is geo_row or obj.geometry_id == geo_row.id)
    ]
    # Pending rows are usually in `geo_row.properties` too, so deduplicate by identity
    unique = {id(p): p for p in (*geo_row.properties, *pending)}
    return [p for p in unique.values() if _is_hessian(p) and p not in session.deleted]


type _NewAssignments = dict[int, tuple[StationaryPointRow, list[GraphAssignmentRow]]]
"""The new graph assignments of each point, by `id(point)`, in the order added."""


def _new_assignments(session: Session) -> _NewAssignments:
    """Return the new graph assignments in `session`, grouped by point."""
    grouped: _NewAssignments = {}
    for obj in session.new:
        if isinstance(obj, GraphAssignmentRow):
            point = _resolve_point(session, obj)
            if point is not None:
                grouped.setdefault(id(point), (point, []))[1].append(obj)
    return grouped


def _current_assignment(
    point: StationaryPointRow, new: _NewAssignments
) -> GraphAssignmentRow | None:
    """Return the current assignment of `point`, including a new one."""
    _, pending = new.get(id(point), (point, []))
    for assignment in pending:
        if assignment.is_current:
            return assignment
    return point.current_graph_assignment


def _add_perceived_graph_assignments(session: Session) -> None:
    """Give a point with no assignment one perceived from its geometry.

    Runs for new points and points whose geometry or order changed. A failed
    perception is an assignment with no graph, marked inconsistent; a point whose
    current assignment is one is perceived again.
    """
    assigned = {id(point) for point, _ in _new_assignments(session).values()}
    for point in _pending(session, StationaryPointRow):
        if point in session.deleted or id(point) in assigned:
            continue
        if point.graph_assignments and not _is_failed_perception(
            point.current_graph_assignment
        ):
            continue
        if point not in session.new and not _identity_inputs_changed(point):
            continue
        geo_row = _resolve_geometry(session, point)
        if geo_row is not None:
            session.add(_perception(point, geo_row))


def _is_failed_perception(assignment: GraphAssignmentRow | None) -> bool:
    """Return whether `assignment` is a perception that found no graph."""
    return (
        assignment is not None
        and assignment.source == GraphSource.PERCEIVED
        and assignment.graph is None
    )


def _perception(point: StationaryPointRow, geo_row: GeometryRow) -> GraphAssignmentRow:
    """Return the assignment of the graph perceived from `geo_row`."""
    try:
        return _assignment_from_geometry(point, from_geometry(geo_row))
    except _IDENTITY_ERRORS as err:
        assignment = _assignment_from_geometry(point, None)
        assignment.check = GraphCheck.INCONSISTENT
        assignment.check_details = {"perception": _error_text(err)}
        msg = (
            f"Skipping graph identities for GeometryRow {geo_row.id}: no "
            f"graph perceived ({_error_text(err)})."
        )
        warnings.warn(msg, IdentityGenerationWarning, stacklevel=2)
        return assignment


def _assignment_from_geometry(
    point: StationaryPointRow,
    graph: AnyGraph | None,
    corrects: GraphAssignmentRow | None = None,
) -> GraphAssignmentRow:
    """Return an assignment of `graph` read from the geometry, with the versions.

    It is a perception, or a graph correction if it `corrects` another.
    """
    source = GraphSource.PERCEIVED if corrects is None else GraphSource.CORRECTION
    return GraphAssignmentRow(
        stationary=point,
        graph=graph,
        source=source,
        corrects=corrects,
        autostorage_version=__version__,
        rdkit_version=rdkit_version,
    )


def _error_text(err: Exception) -> str:
    """Return an error as text: its type name and message."""
    return f"{type(err).__name__}: {err}"


def _changed_frozen_fields(
    session: Session, assignment: GraphAssignmentRow
) -> list[str]:
    """Return the frozen fields of a stored assignment that differ from the database.

    Compared with the stored values, since the attribute history also reports an equal
    value set on an expired or merged row.
    """
    new = {
        name: getattr(assignment, name)
        for name in _FROZEN_FIELDS
        if _has_changes(assignment, name)
    }
    # The foreign keys are only synchronized from the relationships during the flush
    for name in ("corrects", "stationary"):
        if _has_changes(assignment, name):
            row = getattr(assignment, name)
            new[f"{name}_id"] = None if row is None else row.id
    if new.get("stationary_id", assignment) is None:
        # Removed from its point, so the flush deletes it
        del new["stationary_id"]
    if not new:
        return []
    table = inspect(GraphAssignmentRow).local_table
    stmt = table.select().where(table.c.id == assignment.id)
    stored = session.connection().execute(stmt).mappings().one()
    return [n for n, value in new.items() if _naive(value) != _naive(stored[n])]


def _naive(value: object) -> object:
    """Return a datetime without its time zone, which SQLite doesn't store."""
    return value.replace(tzinfo=None) if isinstance(value, datetime) else value


def _set_current_graph_assignments(session: Session) -> None:
    """Set each point's current assignment by the rule.

    A point's newest caller assignment is current: the newest is the last added to
    the session, not the latest timestamp. Without one, the current one stays, or a
    perceived one becomes current if the point has none or its current one is a
    failed perception. A graph correction of the current assignment then
    supersedes it, unless that one is forced.
    """
    for point, pending in _new_assignments(session).values():
        callers = [a for a in pending if a.source == GraphSource.CALLER]
        if callers:
            current = callers[-1]
        elif point.current_graph_assignment is None or _is_failed_perception(
            point.current_graph_assignment
        ):
            current = pending[-1]
        else:
            current = point.current_graph_assignment
            if _correction_of(current, pending) is None:
                continue
        superseding = _correction_of(current, pending)
        while superseding is not None:
            current = superseding
            superseding = _correction_of(current, pending)
        for assignment in (*pending, *point.graph_assignments):
            assignment.is_current = assignment is current


def _correction_of(
    assignment: GraphAssignmentRow, pending: Sequence[GraphAssignmentRow]
) -> GraphAssignmentRow | None:
    """Return the last pending graph correction that supersedes `assignment`, if any."""
    if assignment.is_forced:
        return None
    corrections = [a for a in pending if a.corrects is assignment]
    return corrections[-1] if corrections else None


def _verify_assignment(
    session: Session,
    point: StationaryPointRow,
    assignment: GraphAssignmentRow,
    *,
    geometry_changed: bool = False,
) -> None:
    """Check that an assigned graph fits its point's geometry and order.

    For a changed geometry, the error says to store it as a new point instead.

    Raises:
        ValueError: If the graph's symbols aren't the geometry's, in order, or the
            graph is a reaction graph and the point is a minimum.
    """
    gra = assignment.graph
    geo_row = _resolve_geometry(session, point)
    if gra is None or geo_row is None:
        return
    if tuple(gra.symbols) != tuple(geo_row.symbols):
        msg = (
            f"The graph assigned to StationaryPointRow {point.id} has symbols "
            f"{list(gra.symbols)}, but its geometry has {list(geo_row.symbols)}."
        )
        if geometry_changed:
            msg += (
                " A geometry whose atoms aren't its graph's, in order, is another "
                "point: store it as a new StationaryPointRow instead."
            )
        raise ValueError(msg)
    if point.order == 0 and _is_reaction(gra):
        msg = (
            f"StationaryPointRow {point.id} has order 0, but its assigned graph is a "
            "reaction graph."
        )
        raise ValueError(msg)


def _verify_graph_assignments(session: Session) -> None:
    """Check new assignments, and the current one of a point whose inputs changed.

    Raises:
        ValueError: If an assigned graph's symbols aren't the geometry's, in
            order, or a minimum is assigned a reaction graph.
    """
    new = _new_assignments(session)
    for point, pending in new.values():
        for assignment in pending:
            _verify_assignment(session, point, assignment)
    for point in session.dirty:
        if isinstance(point, StationaryPointRow) and _identity_inputs_changed(point):
            current = _current_assignment(point, new)
            if current is not None:
                _verify_assignment(session, point, current, geometry_changed=True)


def _check_graph_assignments(session: Session) -> None:
    """Check current assignments against their geometry, and add graph corrections.

    Checks the current assignment of each point given a new one, or whose geometry
    or order changed: connectivity, then stereo (whose graph correction yields to a
    connectivity one). A graph correction becomes current by the rule, and is then
    checked in turn. One read from the geometry in this flush (a new perception or
    graph correction) isn't corrected, so a check can't loop.
    """
    checked: set[int] = set()
    read_now = {
        id(a)
        for _, pending in _new_assignments(session).values()
        for a in pending
        if a.source != GraphSource.CALLER
    }
    while True:
        added = False
        for point, current in _assignments_to_check(session):
            if id(current) in checked:
                continue
            checked.add(id(current))
            geo_row = _resolve_geometry(session, point)
            if current.graph is None or geo_row is None:
                continue
            current.check = GraphCheck.UNCHECKED
            current.check_details = {}
            # Connectivity first: its graph correction carries measured parities
            add_correction = id(current) not in read_now
            correction = _check_connectivity(
                point, current, geo_row, add_correction=add_correction
            )
            stereo = _check_stereo(
                point,
                current,
                geo_row,
                add_correction=add_correction and correction is None,
            )
            correction = correction or stereo
            if correction is not None:
                session.add(correction)
                read_now.add(id(correction))
                added = True
        if not added:
            return
        _set_current_graph_assignments(session)


def _assignments_to_check(
    session: Session,
) -> list[tuple[StationaryPointRow, GraphAssignmentRow]]:
    """Return the current assignments to check, with their points."""
    new = _new_assignments(session)
    found: dict[int, tuple[StationaryPointRow, GraphAssignmentRow]] = {}
    for point, pending in new.values():
        current = next((a for a in pending if a.is_current), None)
        if current is not None:
            found[id(point)] = (point, current)
    for point in session.dirty:
        if isinstance(point, StationaryPointRow) and _identity_inputs_changed(point):
            current = _current_assignment(point, new)
            if current is not None:
                found.setdefault(id(point), (point, current))
    return list(found.values())


def _record_check(
    assignment: GraphAssignmentRow,
    name: str,
    findings: Sequence[Any] | Mapping[str, Any],
) -> None:
    """Record one check's findings under `name`: any finding makes it inconsistent.

    The key is added only for findings, which list only non-empty fields. An
    assignment passes when every check that ran on it found nothing.
    """
    if findings:
        assignment.check = GraphCheck.INCONSISTENT
        assignment.check_details = {**assignment.check_details, name: findings}
    elif assignment.check == GraphCheck.UNCHECKED:
        assignment.check = GraphCheck.CONSISTENT


def _check_connectivity(
    point: StationaryPointRow,
    assignment: GraphAssignmentRow,
    geo_row: GeometryRow,
    *,
    add_correction: bool = True,
) -> GraphAssignmentRow | None:
    """Compare the graph's bonds with its geometry's; return a graph correction.

    The non-empty fields of `protomol.geometry_mismatches(...).connectivity` are
    recorded. Only a minimum's missing or extra bond is corrected, by perceiving the
    geometry again; a saddle point is only marked, as the geometry can't tell a wrong
    graph from a search that landed elsewhere. Nothing is corrected when
    `add_correction` is false, or when the perception fails (its error is recorded).
    A forced graph is corrected too, but the rule keeps it current. The graph
    correction of a graph without stereo has none.
    """
    gra = assignment.graph
    if gra is None:
        return None
    mismatches = protomol.geometry_mismatches(gra, geo_row).connectivity
    findings: dict[str, Any] = {
        name: [list(item) for item in items]
        for name, items in asdict(mismatches).items()
        if items
    }
    perceived = None
    bonds_differ = mismatches.missing_bonds or mismatches.extra_bonds
    if bonds_differ and point.order == 0 and add_correction:
        try:
            perceived = from_geometry(geo_row)
        except _IDENTITY_ERRORS as err:
            findings["error"] = _error_text(err)
    _record_check(assignment, "connectivity", findings)
    if perceived is None:
        return None
    if isinstance(gra, MolGraph):
        # Keep the caller's choice of a graph without stereo
        perceived = protomol.without_stereo(perceived)
    return _assignment_from_geometry(point, perceived, corrects=assignment)


def _check_stereo(
    point: StationaryPointRow,
    assignment: GraphAssignmentRow,
    geo_row: GeometryRow,
    *,
    add_correction: bool = True,
) -> GraphAssignmentRow | None:
    """Re-read the parities at the graph's own sites; return a graph correction.

    A plain graph has no sites, so it isn't checked. One is marked, but not
    corrected, when `add_correction` is false. A forced one is corrected too, but
    the rule keeps it current.
    """
    gra = assignment.graph
    if not isinstance(gra, StereoMolGraph | StereoReactionGraph):
        return None
    # Not `geometry_mismatches(...).stereo`: this gives the corrected graph too, and
    # leaves out a reaction graph's ts slots (avcopan/protomol#33)
    measured, sites = protomol.with_measured_parities(gra, geo_row)
    _record_check(assignment, "stereo", [_jsonable(s) for s in sites])
    if not sites or not add_correction:
        return None
    return _assignment_from_geometry(point, measured, corrects=assignment)


def _jsonable(site: int | tuple[int, int]) -> int | list[int]:
    """Return a stereo site as JSON: an atom, or a bond's two atoms."""
    return site if isinstance(site, int) else list(site)


def _hessian_order(geo_row: GeometryRow, hess: PropertyValueRow) -> int | None:
    """Return the stationary point order of `hess`, or `None` if it is invalid."""
    try:
        point = PESPoint(
            geometry=geo_row, hessian=np.asarray(hess.value, dtype=np.float64)
        )
    except ValueError:
        return None
    return stationary_point_order(vibrational_analysis(point))


def _resolve_trajectory(
    session: Session, link: GeometryTrajectoryLink | TrajectoryAxisRow
) -> TrajectoryRow | None:
    """Return the trajectory of `link`, via its relationship or foreign key.

    It is `None` for a stored link that was removed from its trajectory.
    """
    if link.trajectory is not None:
        return link.trajectory
    if link not in session.new and _has_changes(link, "trajectory"):
        return None
    if link.trajectory_id is not None:
        return session.get(TrajectoryRow, link.trajectory_id)
    return None


def _check_axis(axis: TrajectoryAxisRow, traj: TrajectoryRow | None) -> None:
    """Validate `axis` against its kind and trajectory, and default its units.

    Raises:
        ValueError: If the kind, keys, units, or axis number are invalid.
    """
    try:
        kind = AxisKind(axis.kind)
    except ValueError as err:
        msg = f"Unknown axis kind {axis.kind!r}; expected one of {list(AxisKind)}"
        raise ValueError(msg) from err
    count = kind.key_count
    if count is not None and len(axis.keys or []) != count:
        msg = f"A {kind} axis needs {count} atom keys, got {axis.keys}"
        raise ValueError(msg)
    if axis.units is None:
        axis.units = kind.default_units
    try:
        unit = ureg.Unit(axis.units)
    except (pint.UndefinedUnitError, AttributeError, TypeError, ValueError) as err:
        msg = f"Invalid units {axis.units!r} for axis {axis.axis}: {err}"
        raise ValueError(msg) from err
    if count is not None and not unit.is_compatible_with(kind.default_units):
        msg = f"Units {axis.units!r} are not valid for a {kind} axis"
        raise ValueError(msg)
    if traj is not None and traj.ndim is not None and not 0 <= axis.axis < traj.ndim:
        msg = f"Axis {axis.axis} is out of range for a trajectory with ndim {traj.ndim}"
        raise ValueError(msg)


def _fill_link_values(
    session: Session,
    link: GeometryTrajectoryLink,
    traj: TrajectoryRow,
    axes: dict[int, TrajectoryAxisRow],
) -> None:
    """Convert the given values of `link`, and measure the missing ones.

    Raises:
        ValueError: If the values don't match the trajectory's ndim, or a quantity
            has incompatible units or belongs to a dimension without an axis.
    """
    if link.values is None and not axes:
        return
    if traj.ndim is None:
        msg = "Geometry values require an index (trajectory ndim is unset)"
        raise ValueError(msg)
    values = [None] * traj.ndim if link.values is None else list(link.values)
    if len(values) != traj.ndim:
        msg = (
            f"Geometry values length {len(values)} does not match "
            f"trajectory ndim {traj.ndim}"
        )
        raise ValueError(msg)

    geo_row = link.geometry
    if geo_row is None and link.geometry_id is not None:
        geo_row = session.get(GeometryRow, link.geometry_id)
    for dim, value in enumerate(values):
        axis = axes.get(dim)
        if value is None:
            if axis is not None and geo_row is not None:
                values[dim] = axis.measure(geo_row)
        elif axis is not None:
            values[dim] = axis.convert(value)
        elif isinstance(value, pint.Quantity):
            msg = f"Value {value:~} has units, but axis {dim} has no TrajectoryAxisRow"
            raise ValueError(msg)
        else:
            values[dim] = float(value)
    link.values = values


type _IdentityKey = tuple[str, str]
"""An identity's `(algorithm_name, value)`, unique among `IdentityRow`s."""


@dataclass
class _IdentityFlushContext:
    """Per-flush state shared by the identity-resolution helpers below.

    Autoflush is suppressed while "before_flush" handlers run, so identities
    created earlier in the same flush are not visible to queries. They are
    cached here, keyed by algorithm name and value, so that repeated lookups
    reuse the pending row instead of creating a duplicate that would collide with
    the `(algorithm_name, value)` unique constraint.
    """

    session: Session
    new_assignments: _NewAssignments = field(default_factory=dict)
    algorithms: list[IdentityAlgorithm] = field(
        default_factory=lambda: list(_ordered_algorithms())
    )
    cache: dict[_IdentityKey, IdentityRow] = field(default_factory=dict)
    # Geometries of stationary points added in this flush, keyed by
    # (parent identity key, algorithm name) and then by their identity value
    pending_siblings: dict[tuple[_IdentityKey, str], dict[str, GeometryRow]] = field(
        default_factory=dict
    )


def _get_or_create_identity(
    ctx: _IdentityFlushContext, algorithm_name: str, value: str
) -> IdentityRow:
    """Look up a pending or persisted identity, creating one if none exists."""
    key = (algorithm_name, value)
    ident = ctx.cache.get(key)
    if ident is None:
        ident = ctx.session.exec(
            select(IdentityRow).where(
                col(IdentityRow.algorithm_name) == algorithm_name,
                col(IdentityRow.value_hash) == identity_value_hash(value),
            )
        ).one_or_none()
    if ident is None:
        ident = IdentityRow(algorithm_name=algorithm_name, value=value)
        ctx.session.add(ident)
    ctx.cache[key] = ident
    return ident


def _sibling_geometries(
    ctx: _IdentityFlushContext,
    obj: StationaryPointRow,
    algorithm_name: str,
    parent_key: _IdentityKey,
) -> dict[str, GeometryRow]:
    """Return sibling geometries keyed by their `algorithm_name` identity value.

    Siblings are other stationary points sharing the parent identity
    `parent_key`, including ones added earlier in the same flush. One geometry
    is returned per identity value.
    """
    siblings = dict(ctx.pending_siblings.get((parent_key, algorithm_name), {}))
    parent_ident = ctx.cache[parent_key]
    if parent_ident in ctx.session.new:
        return siblings

    ident = aliased(IdentityRow)
    link = aliased(IdentityStationaryLink)
    parent_link = aliased(IdentityStationaryLink)
    stmt = (
        select(ident.value, GeometryRow)
        .join(link, col(link.identity_id) == col(ident.id))
        .join(parent_link, col(parent_link.stationary_id) == col(link.stationary_id))
        .join(
            StationaryPointRow,
            col(StationaryPointRow.id) == col(link.stationary_id),
        )
        .join(GeometryRow, col(GeometryRow.id) == col(StationaryPointRow.geometry_id))
        .where(
            col(ident.algorithm_name) == algorithm_name,
            col(parent_link.identity_id) == parent_ident.id,
            col(StationaryPointRow.id) != obj.id,
        )
    )
    for value, geo_row in ctx.session.exec(stmt):
        siblings.setdefault(value, geo_row)
    return siblings


def _is_permutation(atom_map: object, natoms: int) -> bool:
    """Return whether `atom_map` lists the indices ``0..natoms-1`` in any order."""
    if not isinstance(atom_map, (list, tuple)):
        return False
    if not all(isinstance(i, int) and not isinstance(i, bool) for i in atom_map):
        return False
    return sorted(atom_map) == list(range(natoms))


def _generate_identity(
    algorithm: IdentityAlgorithm,
    geo_row: GeometryRow,
    gra: AnyGraph | None,
    other_geos: dict[str, GeometryRow] | None,
) -> IdentityResult | None:
    """Run `algorithm` on `geo_row`, warning and returning None on failure.

    An empty value, or an `atom_map` that isn't a permutation of the geometry's
    atoms, also counts as a failure.
    """
    try:
        result = algorithm.identity_fn(geo_row, gra, other_geos or None)
    except _IDENTITY_ERRORS as err:
        reason = _error_text(err)
    else:
        if not isinstance(result, IdentityResult):
            result = IdentityResult(result)
        atom_map = result.atom_map
        if not result.value:
            reason = "empty identity value."
        elif atom_map is not None and not _is_permutation(
            list(atom_map), geo_row.atom_count
        ):
            reason = (
                f"atom_map {list(atom_map)} is not a permutation of the "
                f"{geo_row.atom_count} atoms."
            )
        else:
            return result
    msg = f"Skipping {algorithm.name!r} identity for GeometryRow {geo_row.id}: {reason}"
    warnings.warn(msg, IdentityGenerationWarning, stacklevel=2)
    return None


def _kept_identity_keys(
    ctx: _IdentityFlushContext, obj: StationaryPointRow
) -> dict[str, _IdentityKey]:
    """Return the keys of `obj`'s remaining identities, by algorithm, and cache them.

    They serve as parent keys for the algorithms that are regenerated.
    """
    keys: dict[str, _IdentityKey] = {}
    for link in obj.identity_links:
        name = link.identity.algorithm_name
        if name is not None:
            keys[name] = (name, link.identity.value)
            ctx.cache.setdefault(keys[name], link.identity)
    return keys


def _link_identity(
    obj: StationaryPointRow,
    ident: IdentityRow,
    result: IdentityResult,
    assignment: GraphAssignmentRow | None,
) -> None:
    """Link `ident` to `obj`, with the result and its assignment, unless linked."""
    if any(link.identity is ident for link in obj.identity_links):
        return
    atom_map = None if result.atom_map is None else list(result.atom_map)
    link = IdentityStationaryLink(
        identity=ident,
        atom_map=atom_map,
        algorithm_cache=result.cache,
        graph_assignment=assignment,
        rdkit_version=rdkit_version,
    )
    obj.identity_links.append(link)


def _attach_identities(
    ctx: _IdentityFlushContext,
    obj: StationaryPointRow,
    *,
    graph_only: bool = False,
) -> None:
    """Generate and attach an identity for every registered algorithm to `obj`.

    Algorithms with a parent (e.g. SMILES, with InChI as parent) are passed
    `other_geos`: one geometry per existing identity value among stationary
    points sharing the parent identity. If an algorithm fails, a warning is
    issued and its identity is skipped. Algorithms that do not apply to
    stationary points of the given order are skipped.

    Only algorithms that read the graph (`uses_graph`) are passed the current
    assignment's graph, and their links record the assignment; the others get
    `None`. Without a graph, the `uses_graph` algorithms are skipped. With
    `graph_only`, only the `uses_graph` algorithms are run, and the other links are
    kept.
    """
    geo_row = _resolve_geometry(ctx.session, obj)
    if geo_row is None:
        # Without a geometry there is nothing to compute identities from
        return

    current = _current_assignment(obj, ctx.new_assignments)
    gra = None if current is None else current.graph
    keys = _kept_identity_keys(ctx, obj)
    for algorithm in ctx.algorithms:
        if not algorithm.applies_to(obj.order):
            continue
        if graph_only and not algorithm.uses_graph:
            continue
        if algorithm.uses_graph and gra is None:
            continue
        name = algorithm.name
        parent = algorithm.parent
        parent_key = keys.get(parent.name) if parent is not None else None

        other_geos = None
        if parent_key is not None:
            other_geos = _sibling_geometries(ctx, obj, name, parent_key)

        result = _generate_identity(
            algorithm, geo_row, gra if algorithm.uses_graph else None, other_geos
        )
        if result is None:
            continue

        value = result.value
        ident = _get_or_create_identity(ctx, name, value)
        _link_identity(obj, ident, result, current if algorithm.uses_graph else None)
        keys[name] = (name, value)
        if parent_key is not None:
            pending = ctx.pending_siblings.setdefault((parent_key, name), {})
            pending.setdefault(value, geo_row)


def _identity_inputs_changed(obj: StationaryPointRow) -> bool:
    """Return whether the geometry or order of a persisted stationary point changed."""
    state = inspect(obj)
    if state is None:
        return False
    return any(
        state.attrs[name].history.has_changes()
        for name in ("geometry", "geometry_id", "order")
    )


def _add_registry_identities(session: Session) -> None:
    """Attach registry identities to new stationary points.

    Generates and attaches an `IdentityRow` for every registered algorithm (e.g.
    InChI, SMILES, Hill formula). Identities of persisted stationary points are
    regenerated if their geometry or order changes, from the current assignment.
    A persisted point given a new current assignment, and nothing else, has only
    its `uses_graph` identities regenerated.
    """
    new = [obj for obj in session.new if isinstance(obj, StationaryPointRow)]
    dirty = [obj for obj in session.dirty if isinstance(obj, StationaryPointRow)]
    changed = [obj for obj in dirty if _identity_inputs_changed(obj)]
    new_assignments = _new_assignments(session)
    regraphed = [
        point
        for point, pending in new_assignments.values()
        if any(a.is_current for a in pending) and point not in new + changed
    ]
    if not new and not changed and not regraphed:
        return

    ctx = _IdentityFlushContext(session=session, new_assignments=new_assignments)
    graph_names = {a.name for a in ctx.algorithms if a.uses_graph}
    for obj in changed:
        obj.identity_links.clear()
    for obj in regraphed:
        for link in list(obj.identity_links):
            if link.identity.algorithm_name in graph_names:
                obj.identity_links.remove(link)
    for obj in new:
        _attach_identities(ctx, obj)
    for obj in changed:
        _attach_identities(ctx, obj)
    for obj in regraphed:
        _attach_identities(ctx, obj, graph_only=True)


def _link_algorithm_name(session: Session, link: IdentityStationaryLink) -> str | None:
    """Return the algorithm name of `link`'s identity, via relationship or key."""
    ident = link.identity
    if ident is None and link.identity_id is not None:
        ident = session.get(IdentityRow, link.identity_id)
    return None if ident is None else ident.algorithm_name


@dataclass
class _ModelHashFlushContext:
    """Per-flush cache of pending `ModelHashRow`s, keyed by algorithm name and value.

    Autoflush is suppressed while "before_flush" handlers run, so hashes created
    earlier in the same flush are not visible to queries.
    """

    session: Session
    cache: dict[tuple[str, str], ModelHashRow] = field(default_factory=dict)


def _get_or_create_model_hash(
    ctx: _ModelHashFlushContext, algorithm_name: str, value: str
) -> ModelHashRow:
    """Look up a pending or persisted model hash, creating one if none exists."""
    key = (algorithm_name, value)
    hash_row = ctx.cache.get(key)
    if hash_row is None:
        hash_row = ctx.session.exec(
            select(ModelHashRow).where(
                col(ModelHashRow.algorithm_name) == algorithm_name,
                col(ModelHashRow.value) == value,
            )
        ).one_or_none()
    if hash_row is None:
        hash_row = ModelHashRow(algorithm_name=algorithm_name, value=value)
        ctx.session.add(hash_row)
    ctx.cache[key] = hash_row
    return hash_row


def _generate_model_hash(algorithm: ModelHashAlgorithm, row: ModelRow) -> str | None:
    """Run `algorithm` on `row`, warning and returning None on failure."""
    try:
        value = algorithm.hash(row)
    except _MODEL_HASH_ERRORS as err:
        reason = _error_text(err)
    else:
        if not value:
            reason = "empty hash value."
        elif len(value) >= MAX_MODEL_HASH_LENGTH:
            reason = (
                f"hash value has {len(value)} characters "
                f"(the limit is under {MAX_MODEL_HASH_LENGTH})."
            )
        else:
            return value
    msg = f"Skipping {algorithm.name!r} hash for ModelRow {row.id}: {reason}"
    warnings.warn(msg, ModelHashGenerationWarning, stacklevel=2)
    return None


def _attach_model_hashes(ctx: _ModelHashFlushContext, row: ModelRow) -> None:
    """Link `row` to a hash row for every registered algorithm that applies.

    If an algorithm fails, a warning is issued and its hash is skipped.
    """
    for algorithm in ModelHashAlgorithmRegistry.algorithms:
        if not algorithm.applies_to(row.program):
            continue
        value = _generate_model_hash(algorithm, row)
        if value is None:
            continue
        hash_row = _get_or_create_model_hash(ctx, algorithm.name, value)
        if all(link.hash is not hash_row for link in row.hash_links):
            row.hash_links.append(ModelHashLink(hash=hash_row))


def _model_hash_inputs_changed(row: ModelRow) -> bool:
    """Return whether the program, method, basis or keywords of a model changed."""
    state = inspect(row)
    if state is None:
        return False
    return any(
        state.attrs[name].history.has_changes()
        for name in ("program", "method", "basis", "keywords")
    )
