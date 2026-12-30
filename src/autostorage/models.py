"""SQLModel row definitions for autostorage's schema."""

import hashlib
import json
import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from typing import Annotated, Any, Self

import numpy as np
import numpy.typing as npt
import pint
import py3Dmol
from autogeom import Geometry, angle, dihedral, distance, ureg
from autogeom.types import FloatArray, Len, Shape, Units
from protomol import AnyGraph
from pydantic import BaseModel
from sqlalchemy import DateTime
from sqlalchemy.ext.mutable import MutableDict
from sqlmodel import (
    JSON,
    CheckConstraint,
    Column,
    Enum,
    Field,
    Index,
    Relationship,
    Session,
    SQLModel,
    Text,
    UniqueConstraint,
    col,
    select,
    text,
)
from sqlmodel.main import SQLModelConfig

from .domain import Calculation, Model
from .types import (
    AxisKind,
    CompressedArrayTypeDecorator,
    CompressedJSONTypeDecorator,
    GraphCheck,
    GraphSource,
    GraphTypeDecorator,
    IdentityKind,
    ModelHashKind,
    Role,
)


def _fk_field(
    target: str,
    *,
    nullable: bool = False,
    index: bool = True,
    primary_key: bool = False,
) -> Any:  # noqa: ANN401
    """Build a foreign-key `Field` to `target` with ON DELETE CASCADE."""
    return Field(
        default=None,
        foreign_key=target,
        ondelete="CASCADE",
        nullable=nullable,
        index=index,
        primary_key=primary_key,
    )


def _fields(obj: BaseModel, domain: type[BaseModel]) -> dict[str, Any]:
    """Return the values of the fields that `obj` has from its `domain` class."""
    return {name: getattr(obj, name) for name in domain.model_fields}


def _model_key(model: Model) -> dict[str, Any]:
    """Return everything that makes two models equal."""
    return {**_fields(model, Model), "keywords": dict(model.keywords or {})}


def _link_fk_field(target: str) -> Any:  # noqa: ANN401
    """Build a cascading foreign key that is part of a link table's primary key."""
    # The composite primary key only indexes its leading column; link tables add
    # an explicit index for the other column in `__table_args__`.
    return _fk_field(target, index=False, primary_key=True)


def _role_column() -> Column:
    """Build a column storing a `Role` by value (``"input"``/``"output"``)."""
    return Column(Enum(Role, values_callable=lambda roles: [r.value for r in roles]))


def _json_dict_column() -> Column:
    """Build a JSON column whose dict value tracks in-place changes."""
    return Column(MutableDict.as_mutable(JSON))


def _compressed_json_dict_column() -> Column:
    """Build a nullable zlib-compressed JSON column whose dict tracks key changes."""
    return Column(MutableDict.as_mutable(CompressedJSONTypeDecorator()), nullable=True)


def geometry_hash(geo: Geometry) -> str:
    """SHA-256 digest of a Geometry's symbols, coordinates, charge, and spin."""
    header = json.dumps([geo.symbols, geo.charge, geo.spin])
    coords = np.ascontiguousarray(geo.coordinates, dtype="<f8") + 0.0
    digest = hashlib.sha256(header.encode())
    digest.update(coords.tobytes())
    return digest.hexdigest()


def identity_value_hash(value: str) -> str:
    """SHA-256 hex digest of an identity value, which `IdentityRow`s are unique by."""
    return hashlib.sha256(value.encode()).hexdigest()


def stage_hash(
    points_and_counts: Iterable[tuple[uuid.UUID | str | None, int]], *, is_ts: bool
) -> str:
    """SHA-256 digest of a stage's `is_ts` and (point ID, count) pairs, in any order.

    Give each point once, with its count.
    """
    pairs = sorted((str(point_id), count) for point_id, count in points_and_counts)
    content = json.dumps([is_ts, pairs], separators=(",", ":"))
    return hashlib.sha256(content.encode()).hexdigest()


# 0. Link rows
# NOTE: Link tables are named by the two entities they connect, in alphabetical order.
# `ModelHashLink` is an exception: the rule would give `ModelModelHashLink`.
class CalculationGeometryLink(SQLModel, table=True):
    """Association table linking geometries to a calculation."""

    __tablename__ = "calculation_geometry_link"
    __table_args__ = (
        Index("ix_calculation_geometry_link_calculation_id", "calculation_id"),
    )

    geometry_id: uuid.UUID | None = _link_fk_field("geometry.id")
    """Foreign key to the linked `GeometryRow`."""
    calculation_id: uuid.UUID | None = _link_fk_field("calculation.id")
    """Foreign key to the linked `CalculationRow`."""
    role: Role = Field(sa_column=_role_column())
    """Role the `GeometryRow` plays for `CalculationRow` (input/output)."""
    geometry: "GeometryRow" = Relationship(back_populates="calculation_links")
    """The linked `GeometryRow`."""
    calculation: "CalculationRow" = Relationship(back_populates="geometry_links")
    """The linked `CalculationRow`."""


class GeometryTrajectoryLink(SQLModel, table=True):
    """Association table linking geometries to a trajectory."""

    __tablename__ = "geometry_trajectory_link"
    __table_args__ = (
        Index("ix_geometry_trajectory_link_trajectory_id", "trajectory_id"),
    )

    geometry_id: uuid.UUID | None = _link_fk_field("geometry.id")
    """Foreign key to the linked `GeometryRow`."""
    trajectory_id: uuid.UUID | None = _link_fk_field("trajectory.id")
    """Foreign key to the linked `TrajectoryRow`."""
    index: list[int] | None = Field(default=None, sa_column=Column(JSON))
    """Position of `geometry` within the `trajectory`."""
    values: list[float | None] | None = Field(default=None, sa_column=Column(JSON))
    """Physical value along each dimension (e.g. a scanned dihedral), aligned with
    `index` and in the units of the matching `TrajectoryAxisRow`.

    On flush, missing values of measurable axes are measured from `geometry`, and
    `pint.Quantity` values are converted to the axis's units.
    """
    geometry: "GeometryRow" = Relationship(back_populates="trajectory_links")
    """The linked `GeometryRow`."""
    trajectory: "TrajectoryRow" = Relationship(back_populates="geometry_links")
    """The linked `TrajectoryRow`."""


class CalculationTrajectoryLink(SQLModel, table=True):
    """Association table linking trajectories to a calculation."""

    __tablename__ = "calculation_trajectory_link"
    __table_args__ = (
        Index("ix_calculation_trajectory_link_calculation_id", "calculation_id"),
    )

    trajectory_id: uuid.UUID | None = _link_fk_field("trajectory.id")
    """Foreign key to the linked `TrajectoryRow`."""
    calculation_id: uuid.UUID | None = _link_fk_field("calculation.id")
    """Foreign key to the linked `CalculationRow`."""
    role: Role = Field(sa_column=_role_column())
    """Role the `TrajectoryRow` plays for `CalculationRow` (input/output)."""
    trajectory: "TrajectoryRow" = Relationship(back_populates="calculation_links")
    """The linked `TrajectoryRow`."""
    calculation: "CalculationRow" = Relationship(back_populates="trajectory_links")
    """The linked `CalculationRow`."""


class StageStationaryLink(SQLModel, table=True):
    """Association table linking stationary points to reaction stages, with counts.

    A point appears once per stage, `count` times (A + A is one link with count 2).
    Removing a link from `StageRow.stationary_links` or
    `StationaryPointRow.stage_links` deletes it.
    """

    __tablename__ = "stage_stationary_link"
    __table_args__ = (
        Index("ix_stage_stationary_link_stage_id", "stage_id"),
        CheckConstraint("count >= 1", name="chk_stage_count"),
    )

    stationary_id: uuid.UUID | None = _link_fk_field("stationary_point.id")
    """Foreign key to the linked `StationaryPointRow`."""
    stage_id: uuid.UUID | None = _link_fk_field("stage.id")
    """Foreign key to the linked `StageRow`."""
    count: int = 1
    """How many times the point occurs in the stage."""
    stationary: "StationaryPointRow" = Relationship(back_populates="stage_links")
    """The linked `StationaryPointRow`."""
    stage: "StageRow" = Relationship(back_populates="stationary_links")
    """The linked `StageRow`."""

    @property
    def point_id(self) -> uuid.UUID | None:
        """The linked point's ID, before or after the first flush.

        Point IDs are assigned at construction, but `stationary_id` only on flush.
        """
        if self.stationary is not None:
            return self.stationary.id
        return self.stationary_id


class StepValidationLink(SQLModel, table=True):
    """Association table linking validations to a step.

    Relationships are managed via `ValidationRow.step` and `StepRow.validations`,
    using this table as their `link_model`.
    """

    __tablename__ = "step_validation_link"
    __table_args__ = (Index("ix_step_validation_link_validation_id", "validation_id"),)

    step_id: uuid.UUID | None = _link_fk_field("step.id")
    """Foreign key to the linked `StepRow`."""
    validation_id: uuid.UUID | None = _link_fk_field("validation.id")
    """Foreign key to the linked `ValidationRow`."""


class IdentityStationaryLink(SQLModel, table=True):
    """Association table linking chemical identities to stationary points.

    Removing a link from `StationaryPointRow.identity_links` or
    `IdentityRow.stationary_links` deletes it.
    """

    __tablename__ = "identity_stationary_link"
    __table_args__ = (Index("ix_identity_stationary_link_identity_id", "identity_id"),)

    stationary_id: uuid.UUID | None = _link_fk_field("stationary_point.id")
    """Foreign key to the linked `StationaryPointRow`."""
    identity_id: uuid.UUID | None = _link_fk_field("identity.id")
    """Foreign key to the linked `IdentityRow`."""
    graph_assignment_id: uuid.UUID | None = _fk_field(
        "graph_assignment.id", nullable=True
    )
    """Foreign key to the `GraphAssignmentRow` the identity was computed from.

    `None` for an algorithm that doesn't read the graph.
    """
    algorithm_cache: dict[str, Any] | None = Field(
        default=None, sa_column=_compressed_json_dict_column()
    )
    """Algorithm-specific data for this point's identity (e.g. graph automorphisms).

    Stored as zlib-compressed JSON. Only top-level key changes are tracked in
    place; reassign the dict after editing nested values. Discarded with the
    link when the stationary point's geometry changes.
    """
    atom_map: list[int] | None = Field(
        default=None, sa_column=Column(JSON, nullable=True)
    )
    """``atom_map[k]`` is the geometry index of canonical atom ``k``, or `None`.

    Set from an algorithm's `IdentityResult`. Checked on flush to be a permutation
    of the point geometry's atoms.
    """
    rdkit_version: str | None = None
    """The RDKit version the algorithm ran with, or `None` for a link not made on flush.

    Recorded for every algorithm, since the graphs that they read depend on RDKit too.
    """
    stationary: "StationaryPointRow" = Relationship(back_populates="identity_links")
    """The linked `StationaryPointRow`."""
    identity: "IdentityRow" = Relationship(back_populates="stationary_links")
    """The linked `IdentityRow`."""
    graph_assignment: "GraphAssignmentRow" = Relationship()
    """The `GraphAssignmentRow` the identity was computed from, if any."""


class ModelHashLink(SQLModel, table=True):
    """Association table linking model hashes to models.

    Removing a link from `ModelRow.hash_links` or `ModelHashRow.model_links`
    deletes it.
    """

    __tablename__ = "model_hash_link"
    __table_args__ = (Index("ix_model_hash_link_hash_id", "hash_id"),)

    model_id: uuid.UUID | None = _link_fk_field("model.id")
    """Foreign key to the linked `ModelRow`."""
    hash_id: uuid.UUID | None = _link_fk_field("model_hash.id")
    """Foreign key to the linked `ModelHashRow`."""
    model: "ModelRow" = Relationship(back_populates="hash_links")
    """The linked `ModelRow`."""
    hash: "ModelHashRow" = Relationship(back_populates="model_links")
    """The linked `ModelHashRow`."""


# 1. Existential data rows
class GeometryRow(SQLModel, Geometry, table=True):
    """Molecular geometry definition and metadata.

    Attributes:
        id: Primary key.
        symbols: Atomic symbols in order.
        coordinates: Atomic coordinates in Angstrom. A `pint.Quantity` with length units
            is converted to Angstrom.
        charge: Total molecular charge.
        spin: Number of unpaired electrons (2S).
        hash: `geometry_hash` of this geometry, set on flush. Unique, so the same
            geometry can't be stored twice.
        properties: Property values (energies, gradients, Hessians, ...) computed at
            this geometry.
        stationary_points: Stationary points defined by this geometry.
        trajectory_links: Raw link rows connecting this geometry to trajectories.
        calculation_links: Raw link rows connecting this geometry to calculations.
    """

    __tablename__ = "geometry"
    model_config = SQLModelConfig(arbitrary_types_allowed=True)

    id: uuid.UUID | None = Field(default_factory=uuid.uuid4, primary_key=True)
    # Redeclared for their columns, with `Geometry`'s types (`N` is its atom count)
    symbols: Annotated[list[str], Len("N")] = Field(sa_column=Column(JSON))
    coordinates: Annotated[FloatArray, Shape("N", 3), Units("angstrom")] = Field(
        sa_column=Column(CompressedArrayTypeDecorator())
    )
    charge: int = 0
    spin: int = 0
    hash: str | None = Field(default=None, unique=True, index=True, nullable=False)

    properties: list["PropertyValueRow"] = Relationship(
        back_populates="geometry", cascade_delete=True
    )
    stationary_points: list["StationaryPointRow"] = Relationship(
        back_populates="geometry", cascade_delete=True
    )
    trajectory_links: list["GeometryTrajectoryLink"] = Relationship(
        back_populates="geometry", cascade_delete=True
    )
    calculation_links: list["CalculationGeometryLink"] = Relationship(
        back_populates="geometry", cascade_delete=True
    )

    @classmethod
    def find(cls, session: Session, geo: Geometry) -> Self | None:
        """Return the pending or stored row that equals `geo` (same hash), if any.

        Nothing is added or flushed.
        """
        if isinstance(geo, cls) and geo in session and geo not in session.deleted:
            return geo
        value = geometry_hash(geo)
        for obj in session.new:
            if isinstance(obj, cls) and geometry_hash(obj) == value:
                return obj
        with session.no_autoflush:
            row = session.exec(select(cls).where(col(cls.hash) == value)).first()
        return None if row in session.deleted else row

    @classmethod
    def get_or_create(cls, session: Session, geo: Geometry) -> Self:
        """Return the pending or stored row that equals `geo`, or add a new one.

        The new row is `geo` itself if it is a row. Nothing is flushed.
        """
        row = cls.find(session, geo)
        if row is None:
            row = geo if isinstance(geo, cls) else cls(**_fields(geo, Geometry))
            session.add(row)
        return row

    def relabel_atoms(self, indices: Sequence[int]) -> Self:
        """Return a reordered copy of this geometry as a new, unsaved row.

        Unlike `autogeom.Geometry.relabel_atoms`, the copy gets a fresh `id` and
        no relationships, so that it can be added to a session as a new row.
        """
        relabeled = super().relabel_atoms(indices)
        return type(self)(**_fields(relabeled, Geometry))


class TrajectoryAxisRow(SQLModel, table=True):
    """Physical coordinate that one dimension of a trajectory runs along.

    Examples:
        A relaxed scan of the H-O-O-H dihedral of hydrogen peroxide:

        >>> axis = TrajectoryAxisRow(axis=0, kind="dihedral", keys=[0, 1, 2, 3])
        >>> geo = GeometryRow(
        ...     symbols=["H", "O", "O", "H"],
        ...     coordinates=[[0, 0, 1], [0, 0, 0], [0, 1, 0], [1, 1, 0]],
        ... )
        >>> axis.measure(geo)
        90.0
    """

    __tablename__ = "trajectory_axis"

    trajectory_id: uuid.UUID | None = _link_fk_field("trajectory.id")
    """Foreign key to the `TrajectoryRow` this axis describes."""
    axis: int = Field(primary_key=True)
    """Dimension of the trajectory's geometry `index` that this axis describes."""
    kind: AxisKind
    """Kind of coordinate; `OTHER` coordinates are not measured from the geometry."""
    keys: list[int] | None = Field(default=None, sa_column=Column(JSON))
    """Indices of the atoms defining the coordinate (2, 3, or 4 for a distance,
    angle, or dihedral)."""
    units: str | None = None
    """Units of the values along this axis (a `pint` unit string); on flush, defaults
    to Angstrom for distances, degrees for angles, and dimensionless otherwise."""
    label: str | None = None
    """Human-readable description (e.g. ``"H-O-O-H torsion"``)."""
    trajectory: "TrajectoryRow" = Relationship(back_populates="axes")
    """The described `TrajectoryRow`."""

    def measure(self, geo: Geometry) -> float | None:
        """Measure this coordinate in `geo`, in `units`, or `None` for `OTHER` axes."""
        kind = AxisKind(self.kind)
        keys = list(self.keys or [])
        if kind is AxisKind.DISTANCE:
            value = distance(geo, keys)
        elif kind is AxisKind.ANGLE:
            value = angle(geo, keys, degrees=True)
        elif kind is AxisKind.DIHEDRAL:
            value = dihedral(geo, keys, degrees=True)
        else:
            return None
        return self.convert(ureg.Quantity(value, kind.default_units))

    def convert(self, value: object) -> float:
        """Return `value` in `units`; a value without units is assumed to be in them.

        Raises:
            ValueError: If `value` is a `pint.Quantity` with incompatible units.
        """
        if not isinstance(value, pint.Quantity):
            return float(value)  # ty: ignore[invalid-argument-type]
        units = self.units or AxisKind(self.kind).default_units
        try:
            return float(value.m_as(units))
        except pint.DimensionalityError as err:
            msg = f"Expected units compatible with {units!r} but got {value.units:~}."
            raise ValueError(msg) from err


class TrajectoryRow(SQLModel, table=True):
    """Ordered sequence of geometries from a calculation trajectory.

    Attributes:
        id: Primary key.
        ndim: Length of each linked geometry's `index` (inferred from the first link
            if unset).
        axes: Physical coordinates (e.g. a scanned dihedral) that the dimensions run
            along, ordered by `axis`. Dimensions without one are only indexed.
        geometry_links: Raw link rows connecting geometries to this trajectory.
        calculation_links: Raw link rows connecting calculations to this trajectory.
    """

    __tablename__ = "trajectory"

    id: uuid.UUID | None = Field(default_factory=uuid.uuid4, primary_key=True)
    ndim: int | None = Field(default=None, nullable=True)

    axes: list["TrajectoryAxisRow"] = Relationship(
        back_populates="trajectory",
        cascade_delete=True,
        sa_relationship_kwargs={"order_by": "TrajectoryAxisRow.axis"},
    )
    geometry_links: list["GeometryTrajectoryLink"] = Relationship(
        back_populates="trajectory", cascade_delete=True
    )
    calculation_links: list["CalculationTrajectoryLink"] = Relationship(
        back_populates="trajectory", cascade_delete=True
    )

    def geometries_along(
        self, axis: int = 0, at: Sequence[int] | None = None
    ) -> list[GeometryRow]:
        """Get the geometries along one dimension, ordered by their index along it.

        Args:
            axis: Dimension to run along.
            at: Indices of the other dimensions (in order, skipping `axis`) at which
                to take the slice. Defaults to the lowest index of each.

        Returns:
            The geometries whose index matches `at` in every other dimension.

        Raises:
            ValueError: If the trajectory has no indexed geometries, or `axis` or
                `at` do not fit its number of dimensions.
        """
        return [link.geometry for link in self._links_along(axis, at)]

    def values_along(
        self,
        axis: int = 0,
        at: Sequence[int] | None = None,
        units: str | None = None,
    ) -> npt.NDArray[np.float64]:
        """Get the physical values of `axis` for the geometries of `geometries_along`.

        Args:
            axis: Dimension to run along.
            at: Indices of the other dimensions, as in `geometries_along`.
            units: Units to convert to. Defaults to the axis's units.

        Returns:
            The values along `axis`, with NaN where a geometry has none.

        Raises:
            ValueError: As for `geometries_along`, or if `units` is given for a
                dimension without a `TrajectoryAxisRow`, or is incompatible with it.
        """
        values = np.array(
            [
                np.nan
                if link.values is None or link.values[axis] is None
                else link.values[axis]
                for link in self._links_along(axis, at)
            ],
            dtype=np.float64,
        )
        if units is None:
            return values
        axis_row = next((row for row in self.axes if row.axis == axis), None)
        if axis_row is None:
            msg = f"Trajectory {self.id} has no TrajectoryAxisRow for axis {axis}"
            raise ValueError(msg)
        native = axis_row.units or AxisKind(axis_row.kind).default_units
        try:
            return ureg.Quantity(values, native).m_as(units)
        except pint.DimensionalityError as err:
            msg = f"Cannot convert axis {axis} values from {native!r} to {units!r}."
            raise ValueError(msg) from err

    def _links_along(
        self, axis: int, at: Sequence[int] | None
    ) -> list[GeometryTrajectoryLink]:
        """Get the links of `geometries_along`, ordered by their index along `axis`."""
        links = [link for link in self.geometry_links if link.index is not None]
        if not links:
            msg = f"Trajectory {self.id} has no indexed geometries"
            raise ValueError(msg)

        indices = [list(link.index or []) for link in links]
        ndim = self.ndim if self.ndim is not None else len(indices[0])
        if not 0 <= axis < ndim:
            msg = f"Axis {axis} is out of range for a trajectory with ndim {ndim}"
            raise ValueError(msg)

        others = [dim for dim in range(ndim) if dim != axis]
        if at is None:
            at = [min(idx[dim] for idx in indices) for dim in others]
        if len(at) != len(others):
            msg = f"Expected {len(others)} indices for the other dimensions, got {at}"
            raise ValueError(msg)

        target = list(at)
        matches = [
            (idx[axis], link)
            for idx, link in zip(indices, links, strict=True)
            if [idx[dim] for dim in others] == target
        ]
        return [link for _, link in sorted(matches, key=lambda match: match[0])]

    def view(
        self,
        axis: int = 0,
        at: Sequence[int] | None = None,
        *,
        interval: int = 200,
        view: py3Dmol.view | None = None,
    ) -> py3Dmol.view:
        """Animate the geometries along one dimension with py3Dmol.

        Args:
            axis: Dimension to animate along.
            at: Indices of the other dimensions (in order, skipping `axis`) at which
                to take the slice. Defaults to the lowest index of each.
            interval: Time between frames, in milliseconds.
            view: Existing view to add the animation to. If `None`, create one.

        Returns:
            The view containing the animation.

        Raises:
            ValueError: If no geometries lie along the requested slice.
        """
        geos = self.geometries_along(axis, at)
        if not geos:
            msg = f"No geometries along axis {axis} at {at} in trajectory {self.id}"
            raise ValueError(msg)

        view = py3Dmol.view(width=400, height=400) if view is None else view
        view.addModelsAsFrames("\n".join(geo.xyz_block() for geo in geos), "xyz")
        view.setStyle({"model": -1}, {"stick": {}, "sphere": {"scale": 0.3}})
        view.animate({"loop": "backAndForth", "interval": interval})
        view.zoomTo()
        return view


class ModelRow(SQLModel, Model, table=True):
    """Calculation model specification.

    Attributes:
        id: Primary key.
        program: Quantum chemistry program used (psi4, ORCA, ...)
        program_version: Quantum chemistry program version (recorded, never hashed).
        method: Computational method (B3LYP, MP2, ...)
        basis: Orbital basis set.
        keywords: Electronic-structure keywords only; optimizer keywords go in
            `CalculationRow.input_provenance`. A nested edit needs the dict
            reassigned, since `MutableDict` tracks only top-level keys.
        calculations: Calculations performed using this model.
        hash_links: Link rows to the hashes of this model, set on flush.
    """

    __tablename__ = "model"

    id: uuid.UUID | None = Field(default_factory=uuid.uuid4, primary_key=True)
    # The row column is nullable; the domain field is not.
    keywords: dict[str, Any] | None = Field(  # ty: ignore[invalid-attribute-override]
        default_factory=dict, sa_column=_json_dict_column()
    )

    calculations: list["CalculationRow"] = Relationship(
        back_populates="model", cascade_delete=True
    )
    hash_links: list["ModelHashLink"] = Relationship(
        back_populates="model", cascade_delete=True
    )

    @classmethod
    def get_or_create(cls, session: Session, model: Model) -> Self:
        """Return the pending or stored row that equals `model`, or add a new one.

        Every field must be equal, including the program version. The new row is
        `model` itself if it is a row. Nothing is flushed.
        """
        fields = _model_key(model)
        with session.no_autoflush:
            stmt = select(cls).where(
                col(cls.program) == model.program,
                col(cls.program_version) == model.program_version,
                col(cls.method) == model.method,
                col(cls.basis) == model.basis,
            )
            stored = [row for row in session.exec(stmt) if row not in session.deleted]
        pending = [row for row in session.new if isinstance(row, cls)]
        for row in pending + stored:
            if _model_key(row) == fields:
                return row
        row = model if isinstance(model, cls) else cls(**fields)
        session.add(row)
        return row


class CalculationRow(SQLModel, Calculation, table=True):
    """Quantum chemistry calculation and its associated data.

    Attributes:
        id: Primary key.
        model_id: Foreign key to the model used for this calculation.
        calc_type: Type of calculation (energy, gradient, hessian, etc.).
        input_provenance: How the input was generated and run, e.g. optimizer
            keywords; recorded, never hashed.
        output_provenance: Metadata describing how the output was produced.
        model: Model used for this calculation.
        geometry_links: Raw link rows connecting geometries to this calculation.
        trajectory_links: Raw link rows connecting trajectories to this calculation.
        properties: Property values (energies, gradients, Hessians, ...) produced by
            this calculation.
        validations: Validation results performed by this calculation.
        stationary_points: Stationary points identified by this calculation.
    """

    __tablename__ = "calculation"

    id: uuid.UUID | None = Field(default_factory=uuid.uuid4, primary_key=True)
    model_id: uuid.UUID | None = _fk_field("model.id")
    input_provenance: dict[str, Any] | None = Field(  # ty: ignore[invalid-attribute-override]
        default_factory=dict, sa_column=_json_dict_column()
    )
    output_provenance: dict[str, Any] | None = Field(  # ty: ignore[invalid-attribute-override]
        default_factory=dict, sa_column=_json_dict_column()
    )

    model: "ModelRow" = Relationship(back_populates="calculations")
    properties: list["PropertyValueRow"] = Relationship(
        back_populates="calculation", cascade_delete=True
    )
    validations: list["ValidationRow"] = Relationship(
        back_populates="calculation", cascade_delete=True
    )
    stationary_points: list["StationaryPointRow"] = Relationship(
        back_populates="calculation", cascade_delete=True
    )
    geometry_links: list["CalculationGeometryLink"] = Relationship(
        back_populates="calculation", cascade_delete=True
    )
    trajectory_links: list["CalculationTrajectoryLink"] = Relationship(
        back_populates="calculation", cascade_delete=True
    )


class PropertyKindRow(SQLModel, table=True):
    """A kind of property (e.g. ``energy``, ``gradient``, ``hessian``).

    Rows mirror the in-memory `autostorage.property.PropertyKindRegistry`, keyed
    by name. Validation, unit conversion, and storage dtype are looked up from
    the registry by name, so rows loaded from the database behave the same as
    freshly seeded ones. The units are also stored, so the database records what
    its values mean.
    """

    __tablename__ = "property_kind"

    name: str = Field(primary_key=True)
    """Primary key; name of the registered property kind."""
    units: str
    """Native units (a `pint` unit string) that values of this kind are stored in."""
    property_values: list["PropertyValueRow"] = Relationship(
        back_populates="property_kind"
    )
    """The linked `PropertyValueRow`s."""


class PropertyValueRow(SQLModel, table=True):
    """Property value for a specific geometry and calculation."""

    __tablename__ = "property_value"
    model_config = SQLModelConfig(arbitrary_types_allowed=True)

    id: uuid.UUID | None = Field(default_factory=uuid.uuid4, primary_key=True)
    """Primary key."""
    geometry_id: uuid.UUID | None = _fk_field("geometry.id")
    """Foreign key to the linked `GeometryRow`."""
    geometry: "GeometryRow" = Relationship(back_populates="properties")
    """The linked `GeometryRow`."""
    calculation_id: uuid.UUID | None = _fk_field("calculation.id")
    """Foreign key to the linked `CalculationRow`."""
    calculation: "CalculationRow" = Relationship(back_populates="properties")
    """The linked `CalculationRow`."""
    property_kind_name: str | None = _fk_field("property_kind.name")
    """Foreign key to the linked `PropertyKindRow` (e.g. ``"energy"``)."""
    property_kind: "PropertyKindRow" = Relationship(back_populates="property_values")
    """The linked `PropertyKindRow`."""
    value: Any = Field(sa_column=Column(CompressedArrayTypeDecorator(dtype=None)))
    """Value produced by `geometry` and `calculation`, as a NumPy array.

    Stored in the property kind's native units. On flush, a `pint.Quantity` is
    converted to those units, and other values are assumed to be in them already.
    The value is then validated and cast to the kind's dtype (float64, except
    float32 for Hessians), so it may be assigned as a float, sequence, array, or
    quantity.
    """


class ValidationRow(SQLModel, table=True):
    """Validation result for a specific step and calculation.

    Attributes:
        id: Primary key.
        calculation_id: Foreign key to the calculation that performed this validation.
        method: Type of validation step (e.g., ``irc``)
        extras: Additional metadata attached to this validation.
        calculation: Calculation that performed this validation.
        step: Reaction step this validation belongs to.
    """

    __tablename__ = "validation"

    id: uuid.UUID | None = Field(default_factory=uuid.uuid4, primary_key=True)
    calculation_id: uuid.UUID | None = _fk_field("calculation.id")

    method: str
    extras: dict[str, Any] = Field(default_factory=dict, sa_column=_json_dict_column())

    calculation: "CalculationRow" = Relationship(back_populates="validations")
    step: "StepRow" = Relationship(
        back_populates="validations", link_model=StepValidationLink
    )


# 2. Stationary point rows
class StationaryPointRow(SQLModel, table=True):
    """A stationary point on a potential energy surface.

    Attributes:
        id: Primary key.
        geometry_id: Foreign key to the underlying molecular geometry.
        calculation_id: Foreign key to the calculation that identified this point.
        order: Hessian index (0 for minima, 1 for first-order saddle points).
        is_pseudo: Whether this point is not a true stationary point (e.g. constrained).
        is_validated: Whether every Hessian of the geometry has `order` negative
            eigenvalues; set on flush, unless the point is pseudo.
        geometry: Geometry defining the coordinates of this point.
        calculation: Calculation that identified this point.
        identity_links: Link rows to this point's chemical identifiers (e.g. InChI,
            SMILES), each with its `algorithm_cache`.
        stage_links: Link rows to the stages this point belongs to, with counts.
        stages: Stages this point belongs to, each once. Read-only (reflects the
            stored links); write `stage_links`.
        graph_assignments: The graphs assigned to this point, oldest first.
        graph: The graph of the current assignment, index-aligned with the geometry,
            or `None`. Read-only: assign a graph with a `GraphAssignmentRow`.
    """

    __tablename__ = "stationary_point"

    id: uuid.UUID | None = Field(default_factory=uuid.uuid4, primary_key=True)
    geometry_id: uuid.UUID | None = _fk_field("geometry.id")
    calculation_id: uuid.UUID | None = _fk_field("calculation.id")
    order: int = 0
    is_pseudo: bool = False
    is_validated: bool = False

    geometry: "GeometryRow" = Relationship(back_populates="stationary_points")
    calculation: "CalculationRow" = Relationship(back_populates="stationary_points")
    identity_links: list["IdentityStationaryLink"] = Relationship(
        back_populates="stationary", cascade_delete=True
    )
    stage_links: list["StageStationaryLink"] = Relationship(
        back_populates="stationary", cascade_delete=True
    )
    stages: list["StageRow"] = Relationship(
        link_model=StageStationaryLink, sa_relationship_kwargs={"viewonly": True}
    )
    graph_assignments: list["GraphAssignmentRow"] = Relationship(
        back_populates="stationary",
        cascade_delete=True,
        sa_relationship_kwargs={
            "order_by": "GraphAssignmentRow.created_at",
            "foreign_keys": "[GraphAssignmentRow.stationary_id]",
        },
    )

    @property
    def current_graph_assignment(self) -> "GraphAssignmentRow | None":
        """The current assignment (set on flush), or `None`."""
        return next((a for a in self.graph_assignments if a.is_current), None)

    @property
    def graph(self) -> AnyGraph | None:
        """The graph of the current assignment, or `None`."""
        current = self.current_graph_assignment
        return None if current is None else current.graph


class GraphAssignmentRow(SQLModel, table=True):
    """A graph assigned to a stationary point: a record of what was claimed.

    The graph is index-aligned with the point's geometry. Its claim is never
    edited; a graph correction is a new assignment. Add one like any other row: on
    flush, a new caller assignment becomes the point's current one, and the point's
    graph identities are recomputed from it.

    Attributes:
        id: Primary key.
        stationary_id: Foreign key to the point the graph is assigned to.
        graph: The protomol graph, or `None` for a failed perception.
        source: Where the graph came from.
        corrects_id: Foreign key to the assignment this one corrects, if any.
        is_forced: Whether the assignment is never superseded by a graph correction.
        is_current: Whether this is the point's current assignment; set on flush.
        check: The result of checking the graph against the geometry.
        check_details: The check's findings.
        autostorage_version: The autostorage version that read the graph from the
            geometry, or `None` for a caller assignment.
        rdkit_version: The RDKit version it was read with, or `None` likewise.
        created_at: When the assignment was created (a record only, never a rank).
        stationary: The point the graph is assigned to.
        corrects: The assignment this one corrects, if any.
    """

    __tablename__ = "graph_assignment"
    __table_args__ = (
        # At most one current assignment per point
        Index(
            "uq_graph_assignment_current",
            "stationary_id",
            unique=True,
            sqlite_where=text("is_current"),
            postgresql_where=text("is_current"),
        ),
    )
    model_config = SQLModelConfig(arbitrary_types_allowed=True)

    id: uuid.UUID | None = Field(default_factory=uuid.uuid4, primary_key=True)
    stationary_id: uuid.UUID | None = _fk_field("stationary_point.id")
    graph: AnyGraph | None = Field(
        default=None, sa_column=Column(GraphTypeDecorator(), nullable=True)
    )
    source: GraphSource = GraphSource.CALLER
    corrects_id: uuid.UUID | None = _fk_field("graph_assignment.id", nullable=True)
    is_forced: bool = False
    is_current: bool = False
    check: GraphCheck = GraphCheck.UNCHECKED
    check_details: dict[str, Any] = Field(
        default_factory=dict, sa_column=_json_dict_column()
    )
    autostorage_version: str | None = None
    rdkit_version: str | None = None
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(DateTime(timezone=True), nullable=False),
    )

    stationary: "StationaryPointRow" = Relationship(
        back_populates="graph_assignments",
        sa_relationship_kwargs={"foreign_keys": "[GraphAssignmentRow.stationary_id]"},
    )
    # post_update keeps the flush from ordering this table row by row, which could
    # insert a new current assignment before clearing the old one's `is_current`
    corrects: "GraphAssignmentRow" = Relationship(
        sa_relationship_kwargs={
            "foreign_keys": "[GraphAssignmentRow.corrects_id]",
            "remote_side": "[GraphAssignmentRow.id]",
            "post_update": True,
        }
    )


# 3. Reaction network rows
class StageRow(SQLModel, table=True):
    """A chemical state (reactant, product, or transition state) in a reaction.

    A stage is a multiset of stationary points: A + A is one link with count 2.
    It must have a point, and a TS stage has exactly one, with count 1 (checked on
    flush).

    Attributes:
        id: Primary key.
        is_ts: Whether this stage represents a transition state.
        hash: `stage_hash` of the stage's points, counts, and `is_ts`, set on flush.
            Unique, so the same stage can't be stored twice; share stages with
            `get_or_create`. Merging duplicate stationary points (a future
            clean-up) can make two stages' contents equal: the clean-up must then
            merge the stages and re-point their steps. Deleting a point leaves
            its stages' hashes as they were, naming the deleted point, so no new
            stage can collide with them.
        stationary_links: Link rows to the stage's stationary points, with counts.
        stationaries: The stage's stationary points, each once. Read-only (reflects
            the stored links); write `stationary_links`, or build the stage with
            `from_points` or `get_or_create`.
        steps: Reaction steps referencing this stage as `stage1`, `stage2`, or
            `stage_ts`. Read-only view derived from `StepRow`'s foreign keys;
            use `stage1`, `stage2`, `stage_ts` relationships on `StepRow` for
            writing.
    """

    __tablename__ = "stage"

    id: uuid.UUID | None = Field(default_factory=uuid.uuid4, primary_key=True)
    is_ts: bool = False
    hash: str | None = Field(default=None, unique=True, index=True, nullable=False)

    stationary_links: list["StageStationaryLink"] = Relationship(
        back_populates="stage", cascade_delete=True
    )
    stationaries: list["StationaryPointRow"] = Relationship(
        link_model=StageStationaryLink, sa_relationship_kwargs={"viewonly": True}
    )
    steps: list["StepRow"] = Relationship(
        sa_relationship_kwargs={
            "primaryjoin": "or_("
            "StageRow.id == StepRow.stage_id1, "
            "StageRow.id == StepRow.stage_id2, "
            "StageRow.id == StepRow.stage_id_ts"
            ")",
            "viewonly": True,
        }
    )

    @classmethod
    def from_points(
        cls, points: Iterable["StationaryPointRow"], *, is_ts: bool = False
    ) -> Self:
        """Build a new, unsaved stage, counting repeated points (by identity).

        `[a, a, b]` gives links to `a` with count 2 and to `b` with count 1.
        """
        counted = _count_by_identity(points)
        links = [StageStationaryLink(stationary=p, count=n) for p, n in counted]
        return cls(is_ts=is_ts, stationary_links=links)

    @classmethod
    def get_or_create(
        cls,
        session: Session,
        points: Iterable["StationaryPointRow"],
        *,
        is_ts: bool = False,
    ) -> Self:
        """Return the stage with these points (pending or stored), or add a new one.

        Repeated points are counted, as in `from_points`. Writers share stages
        through this method.
        """
        points = list(points)
        counted = [(p.id, n) for p, n in _count_by_identity(points)]
        value = stage_hash(counted, is_ts=is_ts)
        for obj in session.new:
            if isinstance(obj, cls) and obj.is_ts == is_ts:
                pairs = [(link.point_id, link.count) for link in obj.stationary_links]
                if stage_hash(pairs, is_ts=is_ts) == value:
                    return obj
        with session.no_autoflush:
            stage = session.exec(select(cls).where(col(cls.hash) == value)).first()
        if stage is not None and stage not in session.deleted:
            return stage
        stage = cls.from_points(points, is_ts=is_ts)
        session.add(stage)
        return stage


def _count_by_identity[T](items: Iterable[T]) -> list[tuple[T, int]]:
    """Count repeated items by object identity, in first-seen order."""
    counts: dict[int, tuple[T, int]] = {}
    for item in items:
        _, n = counts.get(id(item), (item, 0))
        counts[id(item)] = (item, n + 1)
    return list(counts.values())


class StepRow(SQLModel, table=True):
    """An elementary reaction step connecting a reactant, TS, and product."""

    __tablename__ = "step"
    __table_args__ = (
        UniqueConstraint(
            "stage_id1", "stage_id2", "stage_id_ts", name="unq_step_stages"
        ),
        # `<=`, not `<`: equal stages allow self-reactions, e.g. a conformational TS
        # whose two sides are the same stored point (as in RGD1)
        CheckConstraint("stage_id1 <= stage_id2", name="chk_stage_order"),
        # `unq_step_stages` doesn't catch duplicate barrierless steps (stage_id_ts
        # NULL), since SQL never treats NULL as equal to itself in a unique
        # constraint. This expression index closes that gap at the DB level.
        Index(
            "unq_step_stages_null_safe",
            "stage_id1",
            "stage_id2",
            text("coalesce(stage_id_ts, '')"),
            unique=True,
        ),
    )

    id: uuid.UUID | None = Field(default_factory=uuid.uuid4, primary_key=True)
    """Primary key."""
    # Lookups by `stage_id1` use the unique indexes above (leading column)
    stage_id1: uuid.UUID | None = _fk_field("stage.id", index=False)
    """The step's first non-TS stage (reactant or product)."""
    stage_id2: uuid.UUID | None = _fk_field("stage.id")
    """The step's second non-TS stage (reactant or product)."""
    stage_id_ts: uuid.UUID | None = _fk_field("stage.id", nullable=True)
    """The step's TS stage."""
    is_barrierless: bool = False
    """Whether this step proceeds without a formal TS."""
    validations: list["ValidationRow"] = Relationship(
        back_populates="step", link_model=StepValidationLink
    )
    """Validation calculations performed on `StepRow`."""
    stage1: "StageRow" = Relationship(
        sa_relationship_kwargs={"foreign_keys": "[StepRow.stage_id1]"}
    )
    """The step's first non-TS stage (reactant or product)."""
    stage2: "StageRow" = Relationship(
        sa_relationship_kwargs={"foreign_keys": "[StepRow.stage_id2]"}
    )
    """The step's second non-TS stage (reactant or product)."""
    stage_ts: "StageRow" = Relationship(
        sa_relationship_kwargs={"foreign_keys": "[StepRow.stage_id_ts]"}
    )
    """The step's TS stage, or `None` if barrierless."""


# 4. Identity rows
class IdentityAlgorithmRow(SQLModel, table=True):
    """A chemical identifier algorithm, mirroring an `IdentityAlgorithm`.

    Attributes:
        name: Primary key; the registered algorithm name (e.g. ``rdkit_inchi@1``).
        kind: Category of identifier produced (e.g. ``stereoisomer``, ``formula``).
        parent_algorithm_name: Foreign key to the parent algorithm, whose identity
            disambiguates this one's `other_geos`, if any.
    """

    __tablename__ = "identity_algorithm"
    model_config = SQLModelConfig(arbitrary_types_allowed=True)

    name: str = Field(primary_key=True)
    kind: IdentityKind
    parent_algorithm_name: str | None = _fk_field(
        "identity_algorithm.name", nullable=True, index=False
    )

    parent_algorithm: "IdentityAlgorithmRow" = Relationship(
        sa_relationship_kwargs={
            "foreign_keys": "[IdentityAlgorithmRow.parent_algorithm_name]",
            "remote_side": "[IdentityAlgorithmRow.name]",
        }
    )
    identities: list["IdentityRow"] = Relationship(back_populates="algorithm")


class IdentityRow(SQLModel, table=True):
    """A chemical identifier associated with one or more stationary points.

    Attributes:
        id: Primary key.
        algorithm_name: Foreign key to the generating `IdentityAlgorithmRow`.
        algorithm: Method used to generate the identifier (e.g. ``rdkit inchi``, ``rdkit
            smiles``); its ``kind`` gives the category (e.g. ``stereoisomer``,
            ``formula``).
        value: The resulting identifier string (unindexed text).
        value_hash: `identity_value_hash` of `value`, set on flush. Unique with
            `algorithm_name`; look identities up by it, not by `value`.
        algorithm_cache: Algorithm-specific data for this identity, stored as
            zlib-compressed JSON. Reserved: nothing writes it yet.
        stationary_links: Link rows to the stationary points sharing this identity.
    """

    __tablename__ = "identity"
    __table_args__ = (
        UniqueConstraint("algorithm_name", "value_hash", name="unique_identity"),
    )

    id: uuid.UUID | None = Field(default_factory=uuid.uuid4, primary_key=True)
    algorithm_name: str | None = _fk_field("identity_algorithm.name")
    value: str = Field(sa_type=Text)
    value_hash: str | None = Field(default=None, nullable=False)
    algorithm_cache: dict[str, Any] | None = Field(
        default=None, sa_column=_compressed_json_dict_column()
    )

    algorithm: "IdentityAlgorithmRow" = Relationship(back_populates="identities")
    stationary_links: list["IdentityStationaryLink"] = Relationship(
        back_populates="identity", cascade_delete=True
    )


# 5. Model hash rows
class ModelHashAlgorithmRow(SQLModel, table=True):
    """A model hash algorithm, mirroring a `ModelHashAlgorithm`.

    Attributes:
        name: Primary key; the registered algorithm name (e.g. ``minimal@1``).
        kind: How fine-grained the hash is (``minimal``, ``fine``, ``exact``).
    """

    __tablename__ = "model_hash_algorithm"
    model_config = SQLModelConfig(arbitrary_types_allowed=True)

    name: str = Field(primary_key=True)
    kind: ModelHashKind

    hashes: list["ModelHashRow"] = Relationship(back_populates="algorithm")


class ModelHashRow(SQLModel, table=True):
    """A model hash value shared by one or more models.

    Attributes:
        id: Primary key.
        algorithm_name: Foreign key to the generating `ModelHashAlgorithmRow`.
        algorithm: Algorithm that generated the hash.
        value: The hash value (under 255 characters).
        model_links: Link rows to the models sharing this hash.
    """

    __tablename__ = "model_hash"
    __table_args__ = (
        UniqueConstraint("algorithm_name", "value", name="unique_model_hash"),
    )

    id: uuid.UUID | None = Field(default_factory=uuid.uuid4, primary_key=True)
    algorithm_name: str | None = _fk_field("model_hash_algorithm.name")
    value: str

    algorithm: "ModelHashAlgorithmRow" = Relationship(back_populates="hashes")
    model_links: list["ModelHashLink"] = Relationship(
        back_populates="hash", cascade_delete=True
    )
