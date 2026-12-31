"""Tests for SQLAlchemy ORM event listeners."""

import itertools
import tempfile
import uuid
from collections.abc import Callable, Generator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import autogeom
import numpy as np
import protomol
import pytest
import rdkit
from autogeom import Geometry, ureg
from protomol import AnyGraph
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

import autostorage
from autostorage import (
    IdentityAlgorithmRegistry,
    IdentityGenerationWarning,
    IdentityKind,
    IdentityResult,
    ModelHashAlgorithm,
    ModelHashAlgorithmRegistry,
    ModelHashGenerationWarning,
    ModelHashKind,
    ModelHashProtocol,
    StationaryOrderWarning,
    events,
    query,
)
from autostorage.database import Database
from autostorage.events import MAX_MODEL_HASH_LENGTH
from autostorage.identity import pm_low_t
from autostorage.models import (
    CalculationRow,
    GeometryRow,
    GeometryTrajectoryLink,
    GraphAssignmentRow,
    IdentityRow,
    IdentityStationaryLink,
    ModelHashLink,
    ModelHashRow,
    ModelRow,
    PropertyKindRow,
    PropertyValueRow,
    StageRow,
    StageStationaryLink,
    StationaryPointRow,
    StepRow,
    TrajectoryRow,
    geometry_hash,
    stage_hash,
)
from autostorage.types import GraphCheck, GraphSource

# Test data constants
NDIM_2 = 2
NDIM_3 = 3
NON_GRAPH_IDENTITY_COUNT = 4
"""The built-in identities of a minimum that don't use its graph."""
KIND_GRAPH_EXCLUDED_COUNT = NON_GRAPH_IDENTITY_COUNT + 3
"""The built-in identities of a minimum (`pm_conn@0`, `pm_low_t@0` and
`amchi_low_t@0` included)."""
EXPECTED_IDENTITY_COUNT = KIND_GRAPH_EXCLUDED_COUNT
NATOMS_THREE = 3
# Ethanol and dimethyl ether, with the same symbols in the same order
_C2H6O = ["C", "C", "O", "H", "H", "H", "H", "H", "H"]
_ETHANOL = protomol.StereoMolGraph(
    symbols=_C2H6O,
    bonds=[(0, 1), (1, 2), (0, 3), (0, 4), (0, 5), (1, 6), (1, 7), (2, 8)],
)
_DIMETHYL_ETHER = protomol.StereoMolGraph(
    symbols=_C2H6O,
    bonds=[(0, 2), (1, 2), (0, 3), (0, 4), (0, 5), (1, 6), (1, 7), (1, 8)],
)
NATOMS_TWO = 2
N_BUILTIN_HASHES = 2  # minimal@1 and exact@1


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


@pytest.fixture
def make_calculation() -> Callable[[], CalculationRow]:
    """Create factory for an optimization CalculationRow with its own ModelRow."""

    def _make() -> CalculationRow:
        return CalculationRow(
            model=ModelRow(program="psi4", method="B3LYP"), calc_type="opt"
        )

    return _make


def _geometry_factory(
    symbols: list[str], coordinates: list[list[float]]
) -> Callable[[], GeometryRow]:
    """Return a factory for the geometry, translated further along x on each call.

    Stored geometries must be distinct, and translating keeps their identities.
    """
    calls = itertools.count()

    def _make() -> GeometryRow:
        shift = 0.01 * next(calls)
        coords = [[x + shift, y, z] for x, y, z in coordinates]
        return GeometryRow(symbols=symbols, coordinates=coords, charge=0, spin=0)

    return _make


@pytest.fixture
def make_geometry_water() -> Callable[[], GeometryRow]:
    """Create factory for a water geometry (O, H, H)."""
    return _geometry_factory(
        ["O", "H", "H"], [[0.0, 0.0, 0.0], [0.0, 0.76, 0.59], [0.0, -0.76, 0.59]]
    )


@pytest.fixture
def make_geometry_methane() -> Callable[[], GeometryRow]:
    """Create factory for a methane geometry (C, H, H, H, H)."""
    return _geometry_factory(
        ["C", "H", "H", "H", "H"],
        [
            [0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0],
            [-1.0, 0.0, 0.0],
        ],
    )


@pytest.fixture
def make_geometry_trans_difluoroethene() -> Callable[[], GeometryRow]:
    """Create factory for a planar trans-1,2-difluoroethene sketch (C2H2F2)."""
    return _geometry_factory(
        ["C", "C", "F", "H", "F", "H"],
        [
            [-0.6, 0.0, 0.0],
            [0.6, 0.0, 0.0],
            [-1.2, 1.0, 0.0],
            [-1.2, -1.0, 0.0],
            [1.2, -1.0, 0.0],
            [1.2, 1.0, 0.0],
        ],
    )


@pytest.fixture
def make_geometry_cis_difluoroethene() -> Callable[[], GeometryRow]:
    """Create factory for a planar cis-1,2-difluoroethene sketch (C2H2F2)."""
    return _geometry_factory(
        ["C", "C", "F", "H", "F", "H"],
        [
            [-0.6, 0.0, 0.0],
            [0.6, 0.0, 0.0],
            [-1.2, 1.0, 0.0],
            [-1.2, -1.0, 0.0],
            [1.2, 1.0, 0.0],
            [1.2, -1.0, 0.0],
        ],
    )


class TestSetGeometryHash:
    """Tests for set_geometry_hash event listener."""

    def test_hash_set_on_insert(
        self,
        database: Database,
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """The hash is set on insert and matches `geometry_hash`."""
        with database.session() as session:
            geo = make_geometry_water()
            session.add(geo)
            session.commit()
            session.refresh(geo)

            assert geo.hash == geometry_hash(geo)

    def test_duplicate_geometry_rejected(self, database: Database) -> None:
        """Storing an equal geometry again violates the unique hash."""
        coords = [[0.0, 0.0, 0.0], [0.0, 0.76, 0.59], [0.0, -0.76, 0.59]]
        with database.session() as session:
            session.add(GeometryRow(symbols=["O", "H", "H"], coordinates=coords))
            session.commit()

            session.add(GeometryRow(symbols=["O", "H", "H"], coordinates=coords))
            with pytest.raises(IntegrityError, match=r"geometry\.hash"):
                session.commit()

    @pytest.mark.parametrize(
        "changes",
        [
            {"symbols": ["S", "H", "H"]},
            {"charge": 2},
            {"coordinates": [[1e-12, 0.0, 0.0], [0.0, 0.76, 0.59], [0.0, -0.76, 0.59]]},
        ],
    )
    def test_different_geometries_allowed(
        self, database: Database, changes: dict[str, Any]
    ) -> None:
        """Geometries differing in any field get different hashes."""
        fields: dict[str, Any] = {
            "symbols": ["O", "H", "H"],
            "coordinates": [[0.0, 0.0, 0.0], [0.0, 0.76, 0.59], [0.0, -0.76, 0.59]],
        }
        geo1 = GeometryRow(**fields)
        geo2 = GeometryRow(**(fields | changes))
        with database.session() as session:
            session.add_all([geo1, geo2])
            session.commit()

            assert geo1.hash != geo2.hash

    def test_negative_zero_equals_zero(self) -> None:
        """-0.0 and 0.0 coordinates hash the same, as they compare equal."""
        geo1 = GeometryRow(symbols=["He"], coordinates=[[0.0, 0.0, 0.0]])
        geo2 = GeometryRow(symbols=["He"], coordinates=[[-0.0, 0.0, 0.0]])
        assert geometry_hash(geo1) == geometry_hash(geo2)

    def test_hash_updated(
        self,
        database: Database,
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """The hash is recomputed when the geometry changes."""
        with database.session() as session:
            geo = make_geometry_water()
            session.add(geo)
            session.commit()
            old_hash = geo.hash

            geo.coordinates = geo.coordinates + 1.0
            session.commit()
            session.refresh(geo)

            assert geo.hash != old_hash
            assert geo.hash == geometry_hash(geo)

    def test_lookup_by_hash(
        self,
        database: Database,
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """A stored geometry can be found from an equal in-memory geometry."""
        geo = make_geometry_water()
        with database.session() as session:
            session.add(geo)
            session.commit()
            copy = geo.relabel_atoms([0, 1, 2])

            found = session.exec(
                select(GeometryRow).where(GeometryRow.hash == geometry_hash(copy))
            ).one()

            assert found.id == geo.id


class TestVerifyGeometryCoordinates:
    """Tests for verify_geometry_coordinates_before_flush event listener."""

    @pytest.mark.parametrize(
        ("coordinates", "match"),
        [
            ([[0, 0, 0], [0, 0, np.nan]], "NaN or infinite"),
            ([[0, 0, 0], [0, 0, np.inf]], "NaN or infinite"),
            ([[0, 0, 0], [0, 0, 0]], "atoms 0 and 1 only 0.000 Å apart"),
            ([[0, 0, 0], [0, 0, 0.09]], "atoms 0 and 1 only 0.090 Å apart"),
        ],
    )
    def test_invalid_raises(
        self, database: Database, coordinates: list[list[float]], match: str
    ) -> None:
        """NaN, infinite and overlapping positions are rejected, on update too."""
        with database.session() as session:
            session.add(GeometryRow(symbols=["H", "H"], coordinates=coordinates))
            with pytest.raises(ValueError, match=match):
                session.commit()
            session.rollback()

            geo = GeometryRow(symbols=["H", "H"], coordinates=[[0, 0, 0], [0, 0, 1]])
            session.add(geo)
            session.commit()
            with pytest.raises(ValueError, match=match):  # noqa: PT012
                geo.coordinates = np.array(coordinates, dtype=float)  # may autoflush
                session.commit()

    def test_later_atoms_named(self, database: Database) -> None:
        """The error names the overlapping atoms, wherever they are."""
        coordinates = [[0, 0, 0], [0, 0, 1], [0, 0, 2], [0, 0, 1.05]]
        with database.session() as session:
            session.add(GeometryRow(symbols=["H"] * 4, coordinates=coordinates))
            with pytest.raises(ValueError, match="atoms 1 and 3 only"):
                session.commit()

    def test_compressed_and_atom_stored(self, database: Database) -> None:
        """A single atom, and a bond much shorter than any real one, are stored."""
        with database.session() as session:
            session.add(GeometryRow(symbols=["He"], coordinates=[[0, 0, 0]]))
            session.add(
                GeometryRow(symbols=["H", "H"], coordinates=[[0, 0, 0], [0, 0, 0.3]])
            )
            session.commit()

    def test_checked_before_identities(
        self, database: Database, make_calculation: Callable[[], CalculationRow]
    ) -> None:
        """A stationary point's geometry is rejected before anything reads it."""
        with database.session() as session:
            geo = GeometryRow(symbols=["H", "H"], coordinates=np.full((2, 3), np.nan))
            session.add(
                StationaryPointRow(geometry=geo, calculation=make_calculation())
            )
            with pytest.raises(ValueError, match="NaN or infinite coordinates"):
                session.commit()


class TestSetStageHash:
    """Tests for set_stage_hash_before_flush and stage_hash."""

    def test_hash_ignores_order_and_counts_repeats(self) -> None:
        """The hash ignores point order, but not counts or `is_ts`."""
        a, b = uuid.uuid4(), uuid.uuid4()
        value = stage_hash([(a, 2), (b, 1)], is_ts=False)
        assert stage_hash([(b, 1), (a, 2)], is_ts=False) == value
        assert stage_hash([(a, 1), (b, 1)], is_ts=False) != value
        assert stage_hash([(a, 2), (b, 1)], is_ts=True) != value

    def test_hash_set_on_flush(
        self, make_point: Callable[..., StationaryPointRow], database: Database
    ) -> None:
        """A new stage's hash is set from its points and counts."""
        a, b = make_point(), make_point()
        with database.session() as session:
            stage = StageRow.from_points([a, b, a])
            session.add(stage)
            session.flush()
            assert stage.hash == stage_hash([(a.id, 2), (b.id, 1)], is_ts=False)

    def test_duplicate_stage_raises(
        self, make_point: Callable[..., StationaryPointRow], database: Database
    ) -> None:
        """A second stage with the same content, built by hand, is rejected."""
        a = make_point()
        with database.session() as session:
            session.add(StageRow.from_points([a]))
            session.commit()

            session.add(StageRow.from_points([a]))
            with pytest.raises(IntegrityError):
                session.commit()

    @pytest.mark.parametrize("change", ["add", "remove", "recount", "is_ts"])
    def test_changing_links_rehashes(
        self,
        make_point: Callable[..., StationaryPointRow],
        database: Database,
        change: str,
    ) -> None:
        """Adding, removing, or recounting a link, or changing `is_ts`, rehashes."""
        a, b = make_point(), make_point()
        with database.session() as session:
            stage = StageRow.from_points([a, b])
            session.add(stage)
            session.commit()

            if change == "add":
                links = stage.stationary_links  # load before `c` is pending
                c = make_point()
                links.append(StageStationaryLink(stationary=c))
                expected = [(a.id, 1), (b.id, 1), (c.id, 1)]
            elif change == "remove":
                b.stage_links.clear()
                expected = [(a.id, 1)]
            elif change == "recount":
                stage.stationary_links[0].count = 2
                link_a, link_b = stage.stationary_links
                expected = [(link_a.point_id, 2), (link_b.point_id, 1)]
            else:
                b.stage_links.clear()
                stage.is_ts = True
                expected = [(a.id, 1)]
            session.commit()

            is_ts = change == "is_ts"
            assert stage.hash == stage_hash(expected, is_ts=is_ts)

    def test_deleting_point_keeps_hash(
        self, make_point: Callable[..., StationaryPointRow], database: Database
    ) -> None:
        """Deleting a point leaves its stages' hashes as they were."""
        a, b = make_point(), make_point()
        with database.session() as session:
            stage = StageRow.from_points([a, b])
            session.add(stage)
            session.commit()
            value = stage.hash

            session.delete(b)
            session.commit()
            assert stage.hash == value


class TestSortStepStageIds:
    """Tests for sort_step_stage_ids event listener."""

    def test_stage_ids_sorted_on_insert(
        self, make_stage: Callable[..., StageRow], database: Database
    ) -> None:
        """stage_id1 and stage_id2 are auto-sorted on insert."""
        with database.session() as session:
            # Create two stages, named by the order of their ids
            stages = [make_stage() for _ in range(2)]
            session.add_all(stages)
            session.flush()
            stage_small, stage_large = sorted(stages, key=lambda s: str(s.id))

            # Create step with reversed stage IDs (large first, then small)
            step = StepRow(
                stage_id1=stage_large.id,
                stage_id2=stage_small.id,
                is_barrierless=True,
            )
            session.add(step)
            session.flush()

            # Verify IDs were auto-sorted (should be small < large)
            assert step.stage_id1 is not None
            assert step.stage_id2 is not None
            assert step.stage_id1 < step.stage_id2
            assert step.stage_id1 == stage_small.id
            assert step.stage_id2 == stage_large.id

    def test_stage_ids_sorted_on_update(
        self, make_stage: Callable[..., StageRow], database: Database
    ) -> None:
        """stage_id1 and stage_id2 are auto-sorted on update."""
        with database.session() as session:
            # Create three stages, named so that A < B < C
            stages = [make_stage() for _ in range(3)]
            session.add_all(stages)
            session.flush()
            stage_a, stage_b, stage_c = sorted(stages, key=lambda s: str(s.id))

            # Create step with correct order (A, B)
            step = StepRow(
                stage_id1=stage_a.id,
                stage_id2=stage_b.id,
                is_barrierless=True,
            )
            session.add(step)
            session.flush()

            # Update with reversed order (C, A) -> should become (A, C)
            step.stage_id1 = stage_c.id
            step.stage_id2 = stage_a.id
            session.flush()

            # Verify IDs were auto-sorted to (A, C)
            assert step.stage_id1 is not None
            assert step.stage_id2 is not None
            assert step.stage_id1 < step.stage_id2
            assert step.stage_id1 == stage_a.id
            assert step.stage_id2 == stage_c.id


class TestVerifyStepNoBarrierlessSelfReaction:
    """Tests for verify_step_no_barrierless_self_reaction event listener."""

    def test_barrierless_self_step_rejected(
        self, make_stage: Callable[..., StageRow], database: Database
    ) -> None:
        """A -> A with no TS is rejected on insert."""
        with database.session() as session:
            stage = make_stage()
            session.add(stage)
            session.flush()

            step = StepRow(stage_id1=stage.id, stage_id2=stage.id, is_barrierless=True)
            session.add(step)
            with pytest.raises(ValueError, match="Self-reaction step"):
                session.flush()

    def test_barrierless_self_step_rejected_on_update(
        self, make_stage: Callable[..., StageRow], database: Database
    ) -> None:
        """Changing a step's stages to A -> A with no TS is rejected."""
        with database.session() as session:
            stages = [make_stage() for _ in range(2)]
            session.add_all(stages)
            session.flush()
            step = StepRow(
                stage_id1=stages[0].id, stage_id2=stages[1].id, is_barrierless=True
            )
            session.add(step)
            session.flush()

            step.stage_id2 = step.stage_id1
            with pytest.raises(ValueError, match="Self-reaction step"):
                session.flush()

    def test_self_step_with_ts_valid(
        self, make_stage: Callable[..., StageRow], database: Database
    ) -> None:
        """A -> A with a TS stage is a valid conformational step."""
        with database.session() as session:
            stage = make_stage()
            stage_ts = make_stage(is_ts=True)
            session.add_all([stage, stage_ts])
            session.flush()
            step = StepRow(
                stage_id1=stage.id,
                stage_id2=stage.id,
                stage_id_ts=stage_ts.id,
                is_barrierless=False,
            )
            session.add(step)
            session.commit()
            assert step.stage_id1 == step.stage_id2


class TestVerifyStepBarrierlessConsistency:
    """Tests for verify_step_barrierless_consistency event listener."""

    @pytest.mark.parametrize("case", ["no_ts", "with_ts", "on_update"])
    def test_barrierless_mismatch_raises(
        self, make_stage: Callable[..., StageRow], database: Database, case: str
    ) -> None:
        """`is_barrierless` must be true exactly when there is no TS stage."""
        with_ts = case == "with_ts"
        with database.session() as session:
            stage1, stage2 = make_stage(), make_stage()
            stage_ts = make_stage(is_ts=True) if with_ts else None
            step = StepRow(
                stage1=stage1,
                stage2=stage2,
                stage_ts=stage_ts,
                is_barrierless=not with_ts,
            )
            session.add(step)
            if case == "on_update":
                session.flush()
            step.is_barrierless = with_ts

            with pytest.raises(ValueError, match="must have is_barrierless"):
                session.flush()


class TestVerifyStepStageRoles:
    """Tests for verify_step_stage_roles_before_flush."""

    @pytest.mark.parametrize("which", ["stage1", "stage2", "stage_ts"])
    def test_stage_in_wrong_role_raises(
        self, make_stage: Callable[..., StageRow], database: Database, which: str
    ) -> None:
        """A TS stage can't be a step's end, nor another stage its `stage_ts`."""
        step = StepRow(
            stage1=make_stage(is_ts=which == "stage1"),
            stage2=make_stage(is_ts=which == "stage2"),
            stage_ts=make_stage(is_ts=which != "stage_ts"),
        )
        with database.session() as session:
            session.add(step)
            with pytest.raises(ValueError, match=f"as its {which}, "):
                session.flush()

    def test_changing_a_stage_rechecks_its_steps(
        self, make_stage: Callable[..., StageRow], database: Database
    ) -> None:
        """A stored step's end can't be turned into a TS stage."""
        with database.session() as session:
            step = StepRow(
                stage1=make_stage(), stage2=make_stage(), is_barrierless=True
            )
            session.add(step)
            session.commit()
            step.stage1.is_ts = True
            with pytest.raises(ValueError, match="must have is_ts=False"):
                session.flush()

    def test_changing_a_loaded_stage_id_is_checked(
        self, make_stage: Callable[..., StageRow], database: Database
    ) -> None:
        """A new `stage_id_ts` is checked, not the old stage still loaded."""
        with database.session() as session:
            step = StepRow(
                stage1=make_stage(),
                stage2=make_stage(),
                stage_ts=make_stage(is_ts=True),
            )
            session.add(step)
            session.commit()
            assert step.stage_ts.is_ts
            step.stage_id_ts = step.stage_id1
            with pytest.raises(ValueError, match="as its stage_ts, "):
                session.flush()


class TestVerifyStepBalance:
    """Tests for verify_step_balance_before_flush."""

    def test_balanced_step_passes(
        self, make_point: Callable[..., StationaryPointRow], database: Database
    ) -> None:
        """A -> B with the same atoms and charge passes, with or without a TS."""
        with database.session() as session:
            step = StepRow(
                stage1=StageRow.from_points([make_point()]),
                stage2=StageRow.from_points([make_point()]),
                stage_ts=StageRow.from_points([make_point(order=1)], is_ts=True),
            )
            session.add(step)
            session.commit()

    def test_self_reaction_step(
        self, make_point: Callable[..., StationaryPointRow], database: Database
    ) -> None:
        """A -> A through a TS (both sides one stage) flushes and balances."""
        with database.session() as session:
            stage = StageRow.from_points([make_point()])
            step = StepRow(
                stage1=stage,
                stage2=stage,
                stage_ts=StageRow.from_points([make_point(order=1)], is_ts=True),
            )
            session.add(step)
            session.commit()
            assert step.stage_id1 == step.stage_id2 == stage.id

    def test_counts_are_weighted(
        self, make_point: Callable[..., StationaryPointRow], database: Database
    ) -> None:
        """A + A -> A2 passes, since the count of A is 2."""
        h_atom = make_point(["H"], spin=1)
        with database.session() as session:
            step = StepRow(
                stage1=StageRow.from_points([h_atom, h_atom]),
                stage2=StageRow.from_points([make_point()]),
                is_barrierless=True,
            )
            session.add(step)
            session.commit()

    @pytest.mark.parametrize(
        ("kwargs", "diff"),
        [
            ({"symbols": ["H", "H", "H"], "spin": 1}, "H: [+-]1"),
            ({"charge": 1, "spin": 1}, "charge: [+-]1"),
        ],
    )
    def test_unbalanced_step_raises(
        self,
        make_point: Callable[..., StationaryPointRow],
        database: Database,
        kwargs: dict[str, Any],
        diff: str,
    ) -> None:
        """A missing atom or a charge mismatch raises, naming the difference."""
        with database.session() as session:
            step = StepRow(
                stage1=StageRow.from_points([make_point()]),
                stage2=StageRow.from_points([make_point(**kwargs)]),
                is_barrierless=True,
            )
            session.add(step)
            with pytest.raises(ValueError, match=f"StepRow {step.id} .*{diff}"):
                session.flush()

    def test_unbalanced_ts_raises(
        self, make_point: Callable[..., StationaryPointRow], database: Database
    ) -> None:
        """A TS stage with different atoms raises."""
        with database.session() as session:
            step = StepRow(
                stage1=StageRow.from_points([make_point()]),
                stage2=StageRow.from_points([make_point()]),
                stage_ts=StageRow.from_points(
                    [make_point(["H", "H", "H"], spin=1, order=1)], is_ts=True
                ),
            )
            session.add(step)
            with pytest.raises(ValueError, match="stage_ts differs from stage1"):
                session.flush()

    def test_spin_change_passes(
        self, make_point: Callable[..., StationaryPointRow], database: Database
    ) -> None:
        """A spin-forbidden step (singlet -> triplet) passes."""
        with database.session() as session:
            step = StepRow(
                stage1=StageRow.from_points([make_point(["O", "O"])]),
                stage2=StageRow.from_points([make_point(["O", "O"], spin=2)]),
                is_barrierless=True,
            )
            session.add(step)
            session.commit()

    def test_changing_a_stage_rechecks_its_steps(
        self, make_point: Callable[..., StationaryPointRow], database: Database
    ) -> None:
        """Adding a point to a stored step's stage unbalances the step."""
        with database.session() as session:
            stage1 = StageRow.from_points([make_point()])
            step = StepRow(
                stage1=stage1,
                stage2=StageRow.from_points([make_point()]),
                is_barrierless=True,
            )
            session.add(step)
            session.commit()

            stage1.stationary_links[0].count = 2
            with pytest.raises(ValueError, match="unbalanced"):
                session.flush()


class TestVerifyTrajectoryGeometryNdim:
    """Tests for verify_trajectory_geometry_ndim event listener."""

    def test_matching_index_and_ndim(
        self, database: Database, make_geometry_methane: Callable[[], GeometryRow]
    ) -> None:
        """Index length matching ndim is accepted."""
        with database.session() as session:
            geom = make_geometry_methane()
            traj = TrajectoryRow(ndim=NDIM_2)
            session.add_all([geom, traj])
            session.flush()

            link = GeometryTrajectoryLink(
                geometry_id=geom.id,
                trajectory_id=traj.id,
                index=[0, 1],  # length matches ndim
            )
            link.trajectory = traj
            session.add(link)
            session.flush()

            assert link.index == [0, 1]
            assert link.trajectory.ndim == NDIM_2

    def test_mismatched_index_and_ndim_raises(
        self, database: Database, make_geometry_methane: Callable[[], GeometryRow]
    ) -> None:
        """Index length not matching ndim raises ValueError."""
        with database.session() as session:
            geom = make_geometry_methane()
            traj = TrajectoryRow(ndim=NDIM_3)
            session.add_all([geom, traj])
            session.flush()

            link = GeometryTrajectoryLink(
                geometry_id=geom.id,
                trajectory_id=traj.id,
                index=[0, 1],  # length doesn't match ndim
            )
            link.trajectory = traj
            session.add(link)

            with pytest.raises(ValueError, match="does not match"):
                session.flush()

    def test_index_infers_ndim(
        self, database: Database, make_geometry_methane: Callable[[], GeometryRow]
    ) -> None:
        """An unset ndim is inferred from the first index and persisted."""
        with database.session() as session:
            traj = TrajectoryRow(ndim=None)
            link = GeometryTrajectoryLink(
                geometry=make_geometry_methane(), trajectory=traj, index=[0, 1, 2]
            )
            session.add_all([traj, link])
            session.commit()
            traj_id = traj.id

        with database.session() as session:
            traj = session.get(TrajectoryRow, traj_id)
            assert traj is not None
            assert traj.ndim == NDIM_3

    def test_missing_index_with_set_ndim_raises(
        self, database: Database, make_geometry_methane: Callable[[], GeometryRow]
    ) -> None:
        """Missing index when ndim is set raises ValueError."""
        with database.session() as session:
            geom = make_geometry_methane()
            traj = TrajectoryRow(ndim=NDIM_2)
            session.add_all([geom, traj])
            session.flush()

            link = GeometryTrajectoryLink(
                geometry_id=geom.id,
                trajectory_id=traj.id,
                index=None,  # Missing index
            )
            link.trajectory = traj
            session.add(link)

            with pytest.raises(ValueError, match="index is missing"):
                session.flush()

    def test_index_none_and_ndim_none(
        self, database: Database, make_geometry_methane: Callable[[], GeometryRow]
    ) -> None:
        """Both index and ndim None is allowed."""
        with database.session() as session:
            geom = make_geometry_methane()
            traj = TrajectoryRow(ndim=None)
            session.add_all([geom, traj])
            session.flush()

            link = GeometryTrajectoryLink(
                geometry_id=geom.id,
                trajectory_id=traj.id,
                index=None,
            )
            link.trajectory = traj
            session.add(link)
            session.flush()

            assert link.index is None
            assert link.trajectory.ndim is None

    def test_removed_links_are_not_checked(
        self, database: Database, make_geometry_methane: Callable[[], GeometryRow]
    ) -> None:
        """Geometries without an index can be replaced by indexed ones, and back."""
        with database.session() as session:
            traj = TrajectoryRow()
            session.add(traj)
            for index in (None, [0], None):
                traj.geometry_links.clear()
                traj.ndim = None
                traj.geometry_links.append(
                    GeometryTrajectoryLink(
                        geometry=make_geometry_methane(), index=index
                    )
                )
                session.commit()
                assert [link.index for link in traj.geometry_links] == [index]
                assert traj.ndim == (None if index is None else 1)

    @pytest.mark.parametrize("stored", [True, False])
    def test_mixed_indices_raise(
        self,
        database: Database,
        make_geometry_methane: Callable[[], GeometryRow],
        stored: bool,  # noqa: FBT001
    ) -> None:
        """An indexed geometry can't join ones without an index, stored or new."""
        with database.session() as session:
            traj = TrajectoryRow()
            traj.geometry_links.append(
                GeometryTrajectoryLink(geometry=make_geometry_methane())
            )
            session.add(traj)
            if stored:
                session.commit()
            traj.geometry_links.append(
                GeometryTrajectoryLink(geometry=make_geometry_methane(), index=[0])
            )
            with pytest.raises(ValueError, match="index is missing"):
                session.flush()


def _identities(stat_point: StationaryPointRow) -> list[IdentityRow]:
    """Return the identities linked to `stat_point`."""
    return [link.identity for link in stat_point.identity_links]


def _link_for_algorithm(
    stat_point: StationaryPointRow, algorithm_name: str
) -> IdentityStationaryLink:
    """Return the single identity link of `stat_point` for `algorithm_name`."""
    matches = [
        link
        for link in stat_point.identity_links
        if link.identity.algorithm_name == algorithm_name
    ]
    assert len(matches) == 1
    return matches[0]


def _identity_for_algorithm(
    stat_point: StationaryPointRow, algorithm_name: str
) -> IdentityRow:
    """Return the single identity attached to `stat_point` for `algorithm_name`."""
    return _link_for_algorithm(stat_point, algorithm_name).identity


class TestAddInchiConnIdentity:
    """Test connectivity identities added by event listener."""

    def test_inchi_conn_identity_added_on_insert(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_cis_difluoroethene: Callable[[], GeometryRow],
        make_geometry_trans_difluoroethene: Callable[[], GeometryRow],
    ) -> None:
        """InChI identity is automatically attached to a new stationary point."""
        with database.session() as session:
            calc = make_calculation()
            session.add(calc)
            session.flush()

            geom1 = make_geometry_cis_difluoroethene()
            geom2 = make_geometry_trans_difluoroethene()
            session.add_all([geom1, geom2])
            session.flush()

            stat_point1 = StationaryPointRow(
                geometry_id=geom1.id, calculation_id=calc.id, order=0
            )
            stat_point2 = StationaryPointRow(
                geometry_id=geom2.id, calculation_id=calc.id, order=0
            )
            session.add_all([stat_point1, stat_point2])
            session.flush()

            # Stereo identities should be distinct
            identity_stereo1 = _identity_for_algorithm(stat_point1, "rdkit_inchi@1")
            identity_stereo2 = _identity_for_algorithm(stat_point2, "rdkit_inchi@1")
            assert identity_stereo1.id != identity_stereo2.id
            assert identity_stereo1.value == "InChI=1S/C2H2F2/c3-1-2-4/h1-2H/b2-1-"
            assert identity_stereo2.value == "InChI=1S/C2H2F2/c3-1-2-4/h1-2H/b2-1+"

            # Connectivity identities should match
            identity_conn1 = _identity_for_algorithm(stat_point1, "rdkit_inchi_conn@1")
            identity_conn2 = _identity_for_algorithm(stat_point2, "rdkit_inchi_conn@1")
            assert identity_conn1.id == identity_conn2.id
            assert identity_conn1.algorithm.kind == "isomer"
            assert identity_conn1.value == "InChI=1S/C2H2F2/c3-1-2-4/h1-2H"


class TestAddInchiIdentity:
    """Tests for add_inchi_identity event listener."""

    def test_inchi_identity_added_on_insert(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_methane: Callable[[], GeometryRow],
    ) -> None:
        """InChI identity is automatically attached to a new stationary point."""
        with database.session() as session:
            calc = make_calculation()
            session.add(calc)
            session.flush()

            geom = make_geometry_methane()
            session.add(geom)
            session.flush()

            stat_point = StationaryPointRow(
                geometry_id=geom.id, calculation_id=calc.id, order=0
            )
            session.add(stat_point)
            session.flush()

            assert len(_identities(stat_point)) == EXPECTED_IDENTITY_COUNT
            identity = _identity_for_algorithm(stat_point, "rdkit_inchi@1")
            assert identity.algorithm.kind == "stereoisomer"
            assert identity.value == "InChI=1S/CH4/h1H4"
            assert _identity_for_algorithm(stat_point, "rdkit_smiles@1").value == "C"
            assert _identity_for_algorithm(stat_point, "hill_formula@1").value == "CH4"

    def test_existing_inchi_identity_reused(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_methane: Callable[[], GeometryRow],
    ) -> None:
        """Existing InChI identity is reused for duplicate geometries."""
        with database.session() as session:
            calc1, calc2 = make_calculation(), make_calculation()
            session.add_all([calc1, calc2])
            session.flush()

            # Create two identical geometries
            geom1 = make_geometry_methane()
            geom2 = make_geometry_methane()
            session.add_all([geom1, geom2])
            session.flush()

            stat1 = StationaryPointRow(
                geometry_id=geom1.id, calculation_id=calc1.id, order=0
            )
            stat2 = StationaryPointRow(
                geometry_id=geom2.id, calculation_id=calc2.id, order=0
            )
            session.add_all([stat1, stat2])
            session.flush()

            assert len(_identities(stat1)) == EXPECTED_IDENTITY_COUNT
            assert len(_identities(stat2)) == EXPECTED_IDENTITY_COUNT
            inchi1 = _identity_for_algorithm(stat1, "rdkit_inchi@1")
            inchi2 = _identity_for_algorithm(stat2, "rdkit_inchi@1")
            assert inchi1.id == inchi2.id
            assert inchi1.value == "InChI=1S/CH4/h1H4"

            # Both stationary points share one identity per registered algorithm,
            # so there is only one IdentityRow per algorithm in total.
            identity_count = len(session.exec(select(IdentityRow)).all())
            assert identity_count == EXPECTED_IDENTITY_COUNT

    def test_different_geometries_create_different_identities(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_methane: Callable[[], GeometryRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """Different geometries create different InChI identities."""
        with database.session() as session:
            calc1, calc2 = make_calculation(), make_calculation()
            session.add_all([calc1, calc2])
            session.flush()

            geom1 = make_geometry_methane()
            geom2 = make_geometry_water()
            session.add_all([geom1, geom2])
            session.flush()

            stat1 = StationaryPointRow(
                geometry_id=geom1.id, calculation_id=calc1.id, order=0
            )
            stat2 = StationaryPointRow(
                geometry_id=geom2.id, calculation_id=calc2.id, order=0
            )
            session.add_all([stat1, stat2])
            session.flush()

            assert len(_identities(stat1)) == EXPECTED_IDENTITY_COUNT
            assert len(_identities(stat2)) == EXPECTED_IDENTITY_COUNT
            inchi1 = _identity_for_algorithm(stat1, "rdkit_inchi@1")
            inchi2 = _identity_for_algorithm(stat2, "rdkit_inchi@1")
            assert inchi1.id != inchi2.id
            assert inchi1.value == "InChI=1S/CH4/h1H4"
            assert inchi2.value == "InChI=1S/H2O/h1H2"

            # Each stationary point has its own identity per registered
            # algorithm, none of which are shared.
            identity_count = len(session.exec(select(IdentityRow)).all())
            assert identity_count == 2 * EXPECTED_IDENTITY_COUNT

    def test_inchi_identity_added_with_relationship_object(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_methane: Callable[[], GeometryRow],
    ) -> None:
        """InChI identity is added when StationaryPointRow uses relationship object."""
        with database.session() as session:
            calc = make_calculation()
            geom = make_geometry_methane()

            # Create StationaryPointRow with relationship objects (no IDs)
            # This mimics the pattern used in the demo where objects are created
            # and added together without intermediate flushes
            stat_point = StationaryPointRow(calculation=calc, geometry=geom, order=0)

            session.add_all([calc, geom, stat_point])
            session.flush()

            # Identity should be auto-populated despite using relationship objects
            assert len(_identities(stat_point)) == EXPECTED_IDENTITY_COUNT
            identity = _identity_for_algorithm(stat_point, "rdkit_inchi@1")
            assert identity.algorithm.kind == "stereoisomer"
            assert identity.algorithm.name == "rdkit_inchi@1"
            assert identity.value == "InChI=1S/CH4/h1H4"


class TestVerifyPropertyValues:
    """Tests for verify_property_values_before_flush event listener."""

    def test_integer_energy_stored_as_float64(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """Integer energies are accepted and stored at full precision."""
        with database.session() as session:
            pv = PropertyValueRow(
                geometry=make_geometry_water(),
                calculation=make_calculation(),
                property_kind_name="energy",
                value=-1234.567891234,
            )
            pv_int = PropertyValueRow(
                geometry=pv.geometry,
                calculation=pv.calculation,
                property_kind_name="energy",
                value=-1,
            )
            session.add_all([pv, pv_int])
            session.commit()
            session.refresh(pv)

            assert pv.value.dtype == np.float64
            assert float(pv.value) == -1234.567891234
            assert float(pv_int.value) == -1.0

    @pytest.mark.parametrize(
        ("kind", "shape", "bad"),
        [
            ("energy", (), np.nan),
            ("energy", (), -np.inf),
            ("gradient", (9,), np.nan),
            ("hessian", (9, 9), np.nan),
            ("hessian", (9, 9), 1e300),  # overflows float32, which Hessians use
        ],
    )
    @pytest.mark.filterwarnings("ignore:overflow encountered:RuntimeWarning")
    def test_nonfinite_values_raise(  # noqa: PLR0913, PLR0917
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
        kind: str,
        shape: tuple[int, ...],
        bad: float,
    ) -> None:
        """A value with any NaN or infinite entry is rejected."""
        value = np.zeros(shape)
        value[(0,) * len(shape)] = bad
        with database.session() as session:
            session.add(
                PropertyValueRow(
                    geometry=make_geometry_water(),
                    calculation=make_calculation(),
                    property_kind_name=kind,
                    value=value,
                )
            )
            with pytest.raises(ValueError, match="has NaN or infinite values"):
                session.commit()

    def test_gradient_accepts_flat_and_matrix_shapes(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """Gradients may be flat ``(3N,)`` or ``(N, 3)``."""
        with database.session() as session:
            geo, calc = make_geometry_water(), make_calculation()
            for value in (np.zeros(9), np.zeros((3, 3))):
                session.add(
                    PropertyValueRow(
                        geometry=geo,
                        calculation=calc,
                        property_kind_name="gradient",
                        value=value,
                    )
                )
            session.commit()

    @pytest.mark.parametrize(
        ("kind", "value"),
        [
            ("energy", [1.0, 2.0]),
            ("gradient", np.zeros(6)),
            ("hessian", np.zeros((9, 6))),
            ("hessian", [[1.0], [1.0, 2.0]]),
        ],
    )
    def test_invalid_shape_raises(
        self,
        database: Database,
        kind: str,
        value: object,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """Values with an invalid shape are rejected."""
        with database.session() as session:
            session.add(
                PropertyValueRow(
                    geometry=make_geometry_water(),
                    calculation=make_calculation(),
                    property_kind_name=kind,
                    value=value,
                )
            )
            with pytest.raises(ValueError, match=r"expected shape|numeric array"):
                session.flush()

    def test_quantity_converted_to_native_units(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """Quantities are stored as magnitudes in the kind's native units."""
        with database.session() as session:
            geo, calc = make_geometry_water(), make_calculation()
            energy = PropertyValueRow(
                geometry=geo,
                calculation=calc,
                property_kind_name="energy",
                value=ureg.Quantity(-627.5094740631, "kcal/mol"),
            )
            gradient = PropertyValueRow(
                geometry=geo,
                calculation=calc,
                property_kind_name="gradient",
                value=ureg.Quantity(np.ones(9), "hartree / angstrom"),
            )
            session.add_all([energy, gradient])
            session.commit()
            session.expire_all()

            assert float(energy.value) == pytest.approx(-1.0)
            bohr_per_angstrom = ureg.Quantity(1, "bohr").m_as("angstrom")
            np.testing.assert_allclose(gradient.value, bohr_per_angstrom)

    def test_incompatible_units_raise(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """Quantities with units of the wrong dimensionality are rejected."""
        with database.session() as session:
            session.add(
                PropertyValueRow(
                    geometry=make_geometry_water(),
                    calculation=make_calculation(),
                    property_kind_name="energy",
                    value=ureg.Quantity(1.0, "angstrom"),
                )
            )
            with pytest.raises(ValueError, match="compatible with 'hartree'"):
                session.flush()

    def test_property_kind_loaded_from_database(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """A `PropertyKindRow` loaded from the database validates values."""
        with database.session() as session:
            kind = session.get(PropertyKindRow, "energy")
            assert kind is not None
            session.add(
                PropertyValueRow(
                    geometry=make_geometry_water(),
                    calculation=make_calculation(),
                    property_kind=kind,
                    value=[1.0, 2.0],
                )
            )
            with pytest.raises(ValueError, match="expected shape"):
                session.flush()


class TestVerifyValidStationaryHasHessian:
    """Tests for verify_valid_stationary_has_hessian event listener."""

    def test_validated_without_hessian_raises(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """A validated stationary point requires a Hessian."""
        with database.session() as session:
            stp = StationaryPointRow(
                geometry=make_geometry_water(),
                calculation=make_calculation(),
                is_validated=True,
            )
            session.add(stp)
            with pytest.raises(ValueError, match="without a Hessian"):
                session.flush()

    def test_validated_with_hessian(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """A validated stationary point with a Hessian is accepted."""
        with database.session() as session:
            geo, calc = make_geometry_water(), make_calculation()
            hess = PropertyValueRow(
                geometry=geo,
                calculation=calc,
                property_kind_name="hessian",
                value=np.zeros((9, 9)),
            )
            stp = StationaryPointRow(geometry=geo, calculation=calc, is_validated=True)
            session.add_all([hess, stp])
            session.commit()

            assert stp.is_validated


def _diatomic_hessian(k: float) -> np.ndarray:
    """Return a diatomic stretch Hessian; a negative `k` gives order 1."""
    hess = np.zeros((6, 6))
    hess[2, 2] = hess[5, 5] = k
    hess[2, 5] = hess[5, 2] = -k
    return hess


class TestValidateStationaryOrder:
    """Tests for validate_stationary_order_before_flush event listener."""

    @staticmethod
    def _add_point(
        session: Session, *ks: float, order: int = 0, is_pseudo: bool = False
    ) -> StationaryPointRow:
        """Add an HF stationary point with a Hessian for each force constant."""
        geo = GeometryRow(symbols=["H", "F"], coordinates=[[0, 0, 0], [0, 0, 0.92]])
        calc = CalculationRow(
            model=ModelRow(program="psi4", method="HF"), calc_type="freq"
        )
        session.add_all(
            PropertyValueRow(
                geometry=geo,
                calculation=calc,
                property_kind_name="hessian",
                value=_diatomic_hessian(k),
            )
            for k in ks
        )
        stp = StationaryPointRow(
            geometry=geo, calculation=calc, order=order, is_pseudo=is_pseudo
        )
        session.add(stp)
        return stp

    @pytest.mark.parametrize(("k", "order"), [(0.37, 0), (-0.1, 1)])
    def test_matching_order_validated(
        self, database: Database, k: float, order: int
    ) -> None:
        """A point whose Hessian has its order is validated."""
        with database.session() as session:
            stp = self._add_point(session, k, order=order)
            session.commit()
            assert stp.is_validated

    @pytest.mark.parametrize("ks", [(-0.1,), (0.37, -0.1)])
    def test_mismatched_order_warns(
        self, database: Database, ks: tuple[float, ...]
    ) -> None:
        """A point is not validated unless every Hessian has its order."""
        with database.session() as session:
            stp = self._add_point(session, *ks)
            with pytest.warns(StationaryOrderWarning, match="has order 0"):
                session.commit()
            assert not stp.is_validated

    def test_pseudo_skipped(self, database: Database) -> None:
        """Pseudo stationary points are not validated."""
        with database.session() as session:
            stp = self._add_point(session, -0.1, is_pseudo=True)
            session.commit()
            assert not stp.is_validated

    def test_hessian_added_later_validates(self, database: Database) -> None:
        """Adding a Hessian to a stored point's geometry validates it."""
        with database.session() as session:
            stp = self._add_point(session)
            session.commit()
            assert not stp.is_validated

            session.add(
                PropertyValueRow(
                    geometry=stp.geometry,
                    calculation=stp.calculation,
                    property_kind_name="hessian",
                    value=_diatomic_hessian(0.37),
                )
            )
            session.commit()
            assert stp.is_validated

    def test_order_change_demotes(self, database: Database) -> None:
        """Changing `order` so it no longer matches resets `is_validated`."""
        with database.session() as session:
            stp = self._add_point(session, 0.37)
            session.commit()

            stp.order = 1
            with pytest.warns(StationaryOrderWarning, match="have orders \\[0\\]"):
                session.commit()
            assert not stp.is_validated

    def test_hessian_deleted_demotes(self, database: Database) -> None:
        """Deleting the only Hessian resets `is_validated`."""
        with database.session() as session:
            stp = self._add_point(session, 0.37)
            session.commit()

            session.delete(stp.geometry.properties[0])
            session.commit()
            assert not stp.is_validated


class TestIdentityRDKitVersion:
    """Tests for the RDKit version recorded with each identity."""

    def test_recorded_on_every_link(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Each link has the version it was computed with, also once recomputed."""
        with database.session() as session:
            stp = StationaryPointRow(
                geometry=make_geometry_water(), calculation=make_calculation()
            )
            session.add(stp)
            session.commit()
            assert len(stp.identity_links) == EXPECTED_IDENTITY_COUNT
            versions = {link.rdkit_version for link in stp.identity_links}
            assert versions == {rdkit.__version__}

            monkeypatch.setattr(events, "rdkit_version", "later")
            stp.geometry = make_geometry_water()
            session.commit()
            assert {link.rdkit_version for link in stp.identity_links} == {"later"}

    def test_shared_identity(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Points that share an identity each keep their own version."""
        with database.session() as session:
            for version in ("earlier", "later"):
                monkeypatch.setattr(events, "rdkit_version", version)
                geo, calc = make_geometry_water(), make_calculation()
                session.add(StationaryPointRow(geometry=geo, calculation=calc))
                session.commit()
            inchi = session.exec(
                select(IdentityRow).where(IdentityRow.algorithm_name == "rdkit_inchi@1")
            ).one()
            versions = {link.rdkit_version for link in inchi.stationary_links}
            assert versions == {"earlier", "later"}


class TestIdentityGenerationFailures:
    """Identity algorithms that fail are skipped with a warning."""

    def test_metal_skips_unsupported_algorithms(
        self, database: Database, make_calculation: Callable[[], CalculationRow]
    ) -> None:
        """Metal-containing geometries are stored with only supported identities."""
        with database.session() as session:
            geo = GeometryRow(
                symbols=["Fe", "Cl", "Cl"],
                coordinates=[[0.0, 0.0, 0.0], [2.2, 0.0, 0.0], [-2.2, 0.0, 0.0]],
                spin=4,
            )
            stp = StationaryPointRow(geometry=geo, calculation=make_calculation())
            session.add(stp)
            with pytest.warns(IdentityGenerationWarning, match="metals"):
                session.commit()

            assert [(i.algorithm.name, i.value) for i in _identities(stp)] == [
                ("hill_formula@1", "Cl2Fe")
            ]

    def test_empty_identity_value_skipped(
        self,
        db_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """Empty identity values are not stored."""
        monkeypatch.setattr(
            IdentityAlgorithmRegistry,
            "algorithms",
            list(IdentityAlgorithmRegistry.algorithms),
        )
        IdentityAlgorithmRegistry.register(
            name="empty@1", kind=IdentityKind.FORMULA, identity_fn=_empty_identity_fn
        )
        with Database(db_path) as db, db.session() as session:
            stp = StationaryPointRow(
                geometry=make_geometry_water(), calculation=make_calculation()
            )
            session.add(stp)
            with pytest.warns(IdentityGenerationWarning, match="empty identity"):
                session.commit()

            assert "empty@1" not in {i.algorithm_name for i in _identities(stp)}


def _empty_identity_fn(
    geo: Geometry,  # noqa: ARG001
    gra: AnyGraph | None = None,  # noqa: ARG001
    other_geos: Mapping[str, Geometry] | None = None,  # noqa: ARG001
) -> str:
    """Identity function that returns an empty value."""
    return ""


class TestIdentitiesOnGeometryChange:
    """Identities are regenerated when a stationary point's geometry changes."""

    def test_reassigned_geometry_updates_identities(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
    ) -> None:
        """Reassigning `geometry` replaces the stationary point's identities."""
        with database.session() as session:
            stp = StationaryPointRow(
                geometry=GeometryRow(**protomol.embed(_ETHANOL).model_dump()),
                calculation=make_calculation(),
            )
            session.add(stp)
            session.commit()
            ethanol = _identity_for_algorithm(stp, "rdkit_inchi@1").value

            stp.geometry = GeometryRow(**protomol.embed(_DIMETHYL_ETHER).model_dump())
            session.commit()

            assert _identity_for_algorithm(stp, "rdkit_inchi@1").value != ethanol

    def test_reassigned_geometry_discards_algorithm_cache(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """Relinking the same identities after a geometry change resets the cache."""
        with database.session() as session:
            stp = StationaryPointRow(
                geometry=make_geometry_water(), calculation=make_calculation()
            )
            session.add(stp)
            session.commit()
            ids_before = {ident.id for ident in _identities(stp)}
            for link in stp.identity_links:
                link.algorithm_cache = {"stale": True}
            session.commit()

            stp.geometry = make_geometry_water()
            session.commit()
            session.expire_all()

            assert {ident.id for ident in _identities(stp)} == ids_before
            assert all(link.algorithm_cache is None for link in stp.identity_links)


class TestOrderRestrictedIdentities:
    """Algorithms restricted to order 0 skip saddle points."""

    def test_transition_state_skips_inchi(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """A first-order saddle point gets no InChI or SMILES identities."""
        with database.session() as session:
            stp = StationaryPointRow(
                geometry=make_geometry_water(), calculation=make_calculation(), order=1
            )
            session.add(stp)
            session.commit()

            names = {i.algorithm.name for i in _identities(stp)}
            assert names.isdisjoint(
                {"rdkit_inchi@1", "rdkit_inchi_conn@1", "rdkit_smiles@1"}
            )
            assert "hill_formula@1" in names

    def test_order_change_regenerates_identities(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """Changing `order` adds or removes the order-restricted identities."""
        with database.session() as session:
            stp = StationaryPointRow(
                geometry=make_geometry_water(), calculation=make_calculation()
            )
            session.add(stp)
            session.commit()
            assert "rdkit_inchi@1" in {i.algorithm.name for i in _identities(stp)}

            stp.order = 1
            session.commit()
            names = {i.algorithm.name for i in _identities(stp)}
            assert "rdkit_inchi@1" not in names
            assert "hill_formula@1" in names

            stp.order = 0
            session.commit()
            assert len(_identities(stp)) == EXPECTED_IDENTITY_COUNT


class TestPendingSiblingIdentities:
    """Stationary points added in the same flush share their identities."""

    def test_same_flush_shares_identities(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """Equivalent stationary points in one flush reuse the same identities."""
        with database.session() as session:
            calc = make_calculation()
            stp1 = StationaryPointRow(geometry=make_geometry_water(), calculation=calc)
            stp2 = StationaryPointRow(geometry=make_geometry_water(), calculation=calc)
            session.add_all([stp1, stp2])
            session.commit()

            assert {i.id for i in _identities(stp1)} == {
                i.id for i in _identities(stp2)
            }
            assert len(session.exec(select(IdentityRow)).all()) == (
                EXPECTED_IDENTITY_COUNT
            )


class TestListenerScope:
    """Listeners only apply to `AutostorageSession`s."""

    def test_plain_session_has_no_listeners(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """A plain `sqlmodel.Session` does not attach identities."""
        with Session(database.engine) as session:
            stp = StationaryPointRow(
                geometry=make_geometry_water(), calculation=make_calculation()
            )
            session.add(stp)
            session.commit()

            assert stp.identity_links == []


def _atom_count_graph_identity_fn(
    geo: Geometry,  # noqa: ARG001
    gra: AnyGraph | None = None,
    other_geos: Mapping[str, Geometry] | None = None,  # noqa: ARG001
) -> str:
    """A fake graph identity: the graph's atom count."""
    assert gra is not None
    return str(len(gra.symbols))


def _as_given_graph_identity_fn(
    geo: Geometry,  # noqa: ARG001
    gra: AnyGraph | None = None,
    other_geos: Mapping[str, Geometry] | None = None,  # noqa: ARG001
) -> IdentityResult:
    """A species graph as given, canonicalized, with its atom map."""
    assert gra is not None
    canonical, atom_map = protomol.canonical_form(gra)
    return IdentityResult(protomol.to_json(canonical), atom_map=atom_map)


@pytest.fixture
def graph_database(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[Database]:
    """A database with two graph algorithms for minima, besides the built-ins.

    `min_graph@0` stores the graph as given (for minima), next to the built-in
    `pm_low_t@0`.
    """
    monkeypatch.setattr(
        IdentityAlgorithmRegistry,
        "algorithms",
        list(IdentityAlgorithmRegistry.algorithms),
    )
    IdentityAlgorithmRegistry.register(
        name="min_graph@0",
        kind=IdentityKind.GRAPH,
        identity_fn=_as_given_graph_identity_fn,
        orders={0},
        uses_graph=True,
    )
    IdentityAlgorithmRegistry.register(
        name="atom_count_graph",
        kind=IdentityKind.GRAPH,
        identity_fn=_atom_count_graph_identity_fn,
        uses_graph=True,
    )
    with Database(db_path) as db:
        yield db


@pytest.fixture
def count_perceptions(monkeypatch: pytest.MonkeyPatch) -> list[Geometry]:
    """Record the geometries whose graph the listener perceives."""
    calls: list[Geometry] = []

    def _from_geometry(geo: Geometry) -> protomol.StereoMolGraph:
        calls.append(geo)
        return protomol.from_geometry(geo)

    monkeypatch.setattr(events, "from_geometry", _from_geometry)
    return calls


def _graph_identity_names(stp: StationaryPointRow) -> set[str]:
    """The names of the graph identities of `stp`."""
    return {i.algorithm.name for i in _identities(stp) if i.algorithm.kind == "graph"}


def _builtin_values(stp: StationaryPointRow) -> dict[str, str]:
    """The built-in identity values of `stp`, by algorithm name."""
    return {
        i.algorithm.name: i.value
        for i in _identities(stp)
        if i.algorithm.kind != "graph"
    }


class TestGraphIdentities:
    """Graph identities read the given or perceived graph."""

    def test_given_graph(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        count_perceptions: list[Geometry],
    ) -> None:
        """A point assigned a graph gets graph identities of that graph."""
        gra = protomol.examples.species()
        geo = GeometryRow(**protomol.embed(gra).model_dump())
        with graph_database.session() as session:
            stp = StationaryPointRow(geometry=geo, calculation=make_calculation())
            session.add(GraphAssignmentRow(stationary=stp, graph=gra))
            session.commit()

            assert stp.graph == gra
            link = _link_for_algorithm(stp, "min_graph@0")
            assert link.identity.value == protomol.canonical_json(gra)
            assert link.atom_map is not None
            canonical = protomol.from_json(link.identity.value)
            inverse = np.argsort(link.atom_map).tolist()
            assert protomol.relabel(canonical, inverse) == gra
            count = _identity_for_algorithm(stp, "atom_count_graph").value
            assert count == str(len(gra.symbols))
            assert count_perceptions == []

    def test_order0_perceives_graph_once(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
        count_perceptions: list[Geometry],
    ) -> None:
        """A minimum without a graph gets a perceived assignment, perceived once."""
        geo = make_geometry_water()
        expected = protomol.from_geometry(geo)
        with graph_database.session() as session:
            stp = StationaryPointRow(geometry=geo, calculation=make_calculation())
            session.add(stp)
            session.commit()
            stp.geometry = make_geometry_water()
            session.commit()
            stp_id = stp.id
        with graph_database.session() as session:
            stp = session.get(StationaryPointRow, stp_id)
            assert stp is not None
            [assignment] = stp.graph_assignments
            assert assignment.is_current
            assert assignment.source == GraphSource.PERCEIVED
            assert assignment.graph == expected
            assert assignment.autostorage_version == autostorage.__version__
            assert assignment.rdkit_version == rdkit.__version__
            value = _identity_for_algorithm(stp, "min_graph@0").value
            assert value == protomol.canonical_json(assignment.graph)
            link = _link_for_algorithm(stp, "min_graph@0")
            assert link.graph_assignment_id == assignment.id
            assert len(count_perceptions) == 1

    def test_order1_perceives_species_graph(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """A saddle point without an assignment gets its species' graph identities.

        It is a conformational saddle point: its perceived graph is a species graph.
        """
        with database.session() as session:
            minimum = StationaryPointRow(
                geometry=make_geometry_water(), calculation=make_calculation()
            )
            saddle = StationaryPointRow(
                geometry=make_geometry_water(), calculation=make_calculation(), order=1
            )
            session.add_all([minimum, saddle])
            session.commit()

            [assignment] = saddle.graph_assignments
            assert assignment.source == GraphSource.PERCEIVED
            assert saddle.graph == protomol.from_geometry(saddle.geometry)
            assert _graph_identity_names(saddle) == _graph_identity_names(minimum)
            for name in _graph_identity_names(saddle):
                assert _identity_for_algorithm(saddle, name) is _identity_for_algorithm(
                    minimum, name
                )

    def test_order1_with_reaction_graph(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        ts_point: tuple[Geometry, protomol.ReactionGraph],
    ) -> None:
        """A saddle point assigned a reaction graph gets its TS identities from it."""
        geo, rxn = ts_point
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=GeometryRow(**geo.model_dump()),
                calculation=make_calculation(),
                order=1,
            )
            assignment = GraphAssignmentRow(stationary=stp, graph=rxn)
            session.add_all([stp, assignment])
            session.commit()

            value = _identity_for_algorithm(stp, "pm_low_t@0").value
            result = pm_low_t.identity_fn(geo, rxn)
            assert isinstance(result, IdentityResult)
            assert value == result.value
            assert stp.graph == rxn
            # Each graph identity link records the assignment it was computed from
            for link in stp.identity_links:
                name = link.identity.algorithm_name
                assert name is not None
                alg = IdentityAlgorithmRegistry.get(name)
                expected = assignment.id if alg.uses_graph else None
                assert link.graph_assignment_id == expected

    def test_reaction_graph_on_minimum_raises(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        ts_point: tuple[Geometry, protomol.ReactionGraph],
    ) -> None:
        """A minimum assigned a reaction graph raises at flush."""
        geo, rxn = ts_point
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=GeometryRow(**geo.model_dump()), calculation=make_calculation()
            )
            session.add(GraphAssignmentRow(stationary=stp, graph=rxn))
            with pytest.raises(ValueError, match="reaction graph"):
                session.flush()

    def test_misaligned_graph_raises(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """A graph whose symbols aren't the geometry's, in order, raises at flush."""
        gra = protomol.StereoMolGraph(symbols=["H", "O", "H"], bonds=[(0, 1), (1, 2)])
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=make_geometry_water(), calculation=make_calculation()
            )
            session.add(GraphAssignmentRow(stationary=stp, graph=gra))
            with pytest.raises(ValueError, match="symbols"):
                session.flush()

    def test_stored_ts_order_change_raises(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        ts_point: tuple[Geometry, protomol.ReactionGraph],
    ) -> None:
        """A stored TS changed to a minimum keeps its reaction graph, so it raises."""
        geo, rxn = ts_point
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=GeometryRow(**geo.model_dump()),
                calculation=make_calculation(),
                order=1,
            )
            session.add(GraphAssignmentRow(stationary=stp, graph=rxn))
            session.commit()

            stp.order = 0
            with pytest.raises(ValueError, match="reaction graph"):
                session.flush()

    def test_ts_and_reverse_share_identities(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        ts_point: tuple[Geometry, protomol.ReactionGraph],
    ) -> None:
        """A TS assigned its reverse graph shares its graph identities (pm P99)."""
        geo, ts_gra = ts_point
        rev = protomol.reverse(ts_gra)
        with graph_database.session() as session:
            fwd = StationaryPointRow(
                geometry=GeometryRow(**geo.model_dump()),
                calculation=make_calculation(),
                order=1,
            )
            bwd = StationaryPointRow(
                geometry=GeometryRow(**autogeom.translate(geo, [1, 0, 0]).model_dump()),
                calculation=make_calculation(),
                order=1,
            )
            session.add_all(
                [
                    GraphAssignmentRow(stationary=fwd, graph=ts_gra),
                    GraphAssignmentRow(stationary=bwd, graph=rev),
                ]
            )
            session.commit()

            for name in ("pm_conn@0", "pm_low_t@0", "amchi_low_t@0"):
                assert (
                    _identity_for_algorithm(fwd, name).id
                    == _identity_for_algorithm(bwd, name).id
                )
            # Each point keeps the graph it was assigned, in its own direction
            assert fwd.graph == ts_gra
            assert bwd.graph == rev

    def test_ts_enantiomers_differ(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        ts_point: tuple[Geometry, protomol.ReactionGraph],
    ) -> None:
        """Mirror-image TSs, assigned one graph, stay in different bins (pm P99)."""
        geo, ts_gra = ts_point
        mirror = np.asarray(geo.coordinates) * [-1, 1, 1]
        with graph_database.session() as session:
            points = [
                StationaryPointRow(
                    geometry=GeometryRow(
                        symbols=geo.symbols, coordinates=coords, charge=0, spin=0
                    ),
                    calculation=make_calculation(),
                    order=1,
                )
                for coords in (geo.coordinates, mirror)
            ]
            session.add_all(
                [GraphAssignmentRow(stationary=stp, graph=ts_gra) for stp in points]
            )
            session.commit()

            for name in ("pm_low_t@0", "amchi_low_t@0"):
                ids = {_identity_for_algorithm(stp, name).id for stp in points}
                assert len(ids) == 2
            assert (
                len({_identity_for_algorithm(stp, "pm_conn@0").id for stp in points})
                == 1
            )

    def test_builtins_unchanged(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
    ) -> None:
        """The built-in identities are the same with or without a graph."""
        gra = protomol.examples.species()
        geo = protomol.embed(gra)
        with graph_database.session() as session:
            with_graph = StationaryPointRow(
                geometry=GeometryRow(**geo.model_dump()), calculation=make_calculation()
            )
            session.add(GraphAssignmentRow(stationary=with_graph, graph=gra))
            session.commit()
            without = StationaryPointRow(
                geometry=GeometryRow(**autogeom.translate(geo, [1, 0, 0]).model_dump()),
                calculation=make_calculation(),
            )
            session.add(without)
            session.commit()

            assert len(_builtin_values(with_graph)) == KIND_GRAPH_EXCLUDED_COUNT
            assert _builtin_values(with_graph) == _builtin_values(without)

    def test_pm_conn_on_perceived_minimum(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """A perceived minimum gets `pm_conn@0`."""
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=make_geometry_water(), calculation=make_calculation()
            )
            session.add(stp)
            session.commit()

            gra = protomol.from_geometry(stp.geometry)
            expected = protomol.canonical_json(protomol.without_stereo(gra))
            assert _identity_for_algorithm(stp, "pm_conn@0").value == expected
            assert _link_for_algorithm(stp, "pm_conn@0").atom_map is not None

    def test_pm_low_t_on_perceived_minimum(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
    ) -> None:
        """A perceived minimum gets `pm_low_t@0` of its perceived graph."""
        gra = protomol.from_smiles("C[N@](CC)[C@H](C)O")
        geo = protomol.embed(gra)
        with database.session() as session:
            stp = StationaryPointRow(
                geometry=GeometryRow(**geo.model_dump()), calculation=make_calculation()
            )
            session.add(stp)
            session.commit()

            expected = protomol.canonical_json(protomol.from_geometry(geo))
            assert _identity_for_algorithm(stp, "pm_low_t@0").value == expected
            assert protomol.from_geometry(geo) == gra

    def test_amchi_low_t_on_perceived_minimum(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
    ) -> None:
        """A perceived minimum gets `amchi_low_t@0`."""
        gra = protomol.from_smiles("C[N@](CC)[C@H](C)O")
        geo = protomol.embed(gra)
        with database.session() as session:
            stp = StationaryPointRow(
                geometry=GeometryRow(**geo.model_dump()), calculation=make_calculation()
            )
            session.add(stp)
            session.commit()

            value = _identity_for_algorithm(stp, "amchi_low_t@0").value
            assert value.startswith("AMChI=2S/C5H13NO/")

    def test_amchi_low_t_on_ts_and_reverse(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        ts_point: tuple[Geometry, protomol.ReactionGraph],
    ) -> None:
        """A TS and its reverse, assigned their graphs, share `amchi_low_t@0`."""
        geo, ts_gra = ts_point
        with database.session() as session:
            fwd = StationaryPointRow(
                geometry=GeometryRow(**geo.model_dump()),
                calculation=make_calculation(),
                order=1,
            )
            bwd = StationaryPointRow(
                geometry=GeometryRow(**autogeom.translate(geo, [1, 0, 0]).model_dump()),
                calculation=make_calculation(),
                order=1,
            )
            session.add_all(
                [
                    GraphAssignmentRow(stationary=fwd, graph=ts_gra),
                    GraphAssignmentRow(stationary=bwd, graph=protomol.reverse(ts_gra)),
                ]
            )
            session.commit()

            identity = _identity_for_algorithm(fwd, "amchi_low_t@0")
            assert identity.value.endswith("/r2")
            assert identity.id == _identity_for_algorithm(bwd, "amchi_low_t@0").id

    def test_amchi_low_t_charged_skipped(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
    ) -> None:
        """A charged point skips `amchi_low_t@0` with a warning; the others are kept."""
        geo = GeometryRow(
            symbols=["O", "H"], coordinates=[[0, 0, 0], [0, 0, 0.97]], charge=-1
        )
        with database.session() as session:
            stp = StationaryPointRow(geometry=geo, calculation=make_calculation())
            session.add(stp)
            with pytest.warns(IdentityGenerationWarning, match="amchi_low_t@0"):
                session.commit()

            names = {i.algorithm.name for i in _identities(stp)}
            assert "amchi_low_t@0" not in names
            assert {"hill_formula@1", "pm_low_t@0"} <= names

    def test_perception_failure_recorded(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A failed perception is an empty, inconsistent assignment; graph IDs skip."""

        def _fail(geo: Geometry) -> protomol.StereoMolGraph:  # noqa: ARG001
            msg = "no Lewis structure"
            raise protomol.GraphError(msg)

        monkeypatch.setattr(events, "from_geometry", _fail)
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=make_geometry_water(), calculation=make_calculation()
            )
            session.add(stp)
            with pytest.warns(IdentityGenerationWarning, match="no graph perceived"):
                session.commit()

            assert _graph_identity_names(stp) == set()
            assert len(_identities(stp)) == NON_GRAPH_IDENTITY_COUNT
            [assignment] = stp.graph_assignments
            assert assignment.is_current
            assert assignment.source == GraphSource.PERCEIVED
            assert assignment.graph is None
            assert assignment.check == GraphCheck.INCONSISTENT
            assert "no Lewis structure" in assignment.check_details["perception"]

    def test_failed_perception_is_retried_on_geometry_change(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A new geometry is perceived again; the new perception becomes current."""

        def _fail(geo: Geometry) -> protomol.StereoMolGraph:  # noqa: ARG001
            msg = "no Lewis structure"
            raise protomol.GraphError(msg)

        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=make_geometry_water(), calculation=make_calculation()
            )
            session.add(stp)
            with monkeypatch.context() as patch:
                patch.setattr(events, "from_geometry", _fail)
                with pytest.warns(IdentityGenerationWarning):
                    session.commit()
            [failed] = stp.graph_assignments

            geo = make_geometry_water()
            geo.coordinates = geo.coordinates * 1.01
            stp.geometry = geo
            session.commit()

            assert [a.source for a in stp.graph_assignments] == [
                GraphSource.PERCEIVED,
                GraphSource.PERCEIVED,
            ]
            _, perceived = stp.graph_assignments
            assert not failed.is_current
            assert perceived.is_current
            assert perceived.check == GraphCheck.CONSISTENT
            assert stp.graph == protomol.from_geometry(geo)
            link = _link_for_algorithm(stp, "min_graph@0")
            assert link.graph_assignment_id == perceived.id

    def test_perception_is_checked_consistent(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """A first perception is checked like any assignment, and agrees."""
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=make_geometry_water(), calculation=make_calculation()
            )
            session.add(stp)
            session.commit()

            [assignment] = stp.graph_assignments
            assert assignment.source == GraphSource.PERCEIVED
            assert assignment.check == GraphCheck.CONSISTENT
            assert assignment.check_details == {}

    def test_perception_is_not_corrected(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A perception that disagrees is marked, but never corrected by itself."""
        mismatches = protomol.geometry_mismatches

        def _missing(gra: protomol.MolGraph, geo: Geometry) -> object:
            found = mismatches(gra, geo)
            missing = replace(found.connectivity, missing_bonds=((0, 1),))
            return replace(found, connectivity=missing)

        monkeypatch.setattr(protomol, "geometry_mismatches", _missing)
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=make_geometry_water(), calculation=make_calculation()
            )
            session.add(stp)
            session.commit()

            [assignment] = stp.graph_assignments
            assert assignment.is_current
            assert assignment.check == GraphCheck.INCONSISTENT
            assert assignment.check_details == {
                "connectivity": {"missing_bonds": [[0, 1]]}
            }

    def test_graph_survives_new_session(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        ts_point: tuple[Geometry, protomol.ReactionGraph],
    ) -> None:
        """A point's assignment and graph are read back in a new session."""
        geo, rxn = ts_point
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=GeometryRow(**geo.model_dump()),
                calculation=make_calculation(),
                order=1,
            )
            session.add(GraphAssignmentRow(stationary=stp, graph=rxn))
            session.commit()
            stp_id = stp.id
        with graph_database.session() as session:
            stp = session.get(StationaryPointRow, stp_id)
            assert stp is not None
            assert stp.graph == rxn
            [assignment] = stp.graph_assignments
            assert assignment.is_current
            assert assignment.source == GraphSource.CALLER
            assert assignment.check == GraphCheck.CONSISTENT
            assert not assignment.is_forced
            link = _link_for_algorithm(stp, "pm_low_t@0")
            assert link.graph_assignment_id == assignment.id

    def test_assignment_by_foreign_key(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        ts_point: tuple[Geometry, protomol.ReactionGraph],
    ) -> None:
        """An assignment given its point's ID, not the point, is used too."""
        geo, rxn = ts_point
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=GeometryRow(**geo.model_dump()),
                calculation=make_calculation(),
                order=1,
            )
            session.add(stp)
            session.commit()

            session.add(GraphAssignmentRow(stationary_id=stp.id, graph=rxn))
            session.commit()
            assert stp.graph == rxn
            current = [a.source for a in stp.graph_assignments if a.is_current]
            assert current == [GraphSource.CALLER]
            assert {"pm_low_t@0", "atom_count_graph"} <= {
                i.algorithm.name for i in _identities(stp)
            }

    def test_geometry_change_keeps_assignment(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        ts_point: tuple[Geometry, protomol.ReactionGraph],
    ) -> None:
        """A new geometry recomputes the identities from the current assignment."""
        geo, ts_gra = ts_point
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=GeometryRow(**geo.model_dump()),
                calculation=make_calculation(),
                order=1,
            )
            assignment = GraphAssignmentRow(stationary=stp, graph=ts_gra)
            session.add(assignment)
            session.commit()
            value = _identity_for_algorithm(stp, "pm_low_t@0").value

            stp.geometry = GeometryRow(
                **autogeom.translate(geo, [1, 0, 0]).model_dump()
            )
            session.commit()
            link = _link_for_algorithm(stp, "pm_low_t@0")
            assert link.identity.value == value
            assert link.graph_assignment_id == assignment.id
            assert _identity_for_algorithm(stp, "atom_count_graph").value == str(
                len(ts_gra.symbols)
            )
            assert stp.graph == ts_gra

    def test_geometry_change_misaligned_raises(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        ts_point: tuple[Geometry, protomol.ReactionGraph],
    ) -> None:
        """A new geometry whose atoms aren't in the assigned graph's order raises."""
        geo, ts_gra = ts_point
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=GeometryRow(**geo.model_dump()),
                calculation=make_calculation(),
                order=1,
            )
            session.add(GraphAssignmentRow(stationary=stp, graph=ts_gra))
            session.commit()

            n = len(geo.symbols)
            stp.geometry = GeometryRow(
                **geo.relabel_atoms([n - 1, *range(n - 1)]).model_dump()
            )
            with pytest.raises(ValueError, match="as a new StationaryPointRow"):
                session.flush()

    def test_order_change_keeps_graph(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        count_perceptions: list[Geometry],
    ) -> None:
        """An assigned graph is kept when only `order` changes, and not re-perceived."""
        gra = protomol.examples.species()
        geo = GeometryRow(**protomol.embed(gra).model_dump())
        with graph_database.session() as session:
            stp = StationaryPointRow(geometry=geo, calculation=make_calculation())
            session.add(GraphAssignmentRow(stationary=stp, graph=gra))
            session.commit()
            low_t = _identity_for_algorithm(stp, "pm_low_t@0").value

            stp.order = 1
            session.commit()
            # A conformational saddle point shares its species' bin (pm P98)
            assert _identity_for_algorithm(stp, "pm_low_t@0").value == low_t
            assert stp.graph == gra
            assert count_perceptions == []

    def test_new_assignment_changes_only_graph_links(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """A second caller assignment becomes current and reruns only graph links."""
        first = protomol.StereoMolGraph(symbols=["O", "H", "H"], bonds=[(0, 1), (0, 2)])
        # Water given as two fragments: O-H and H
        second = protomol.StereoMolGraph(
            symbols=["O", "H", "H"], bonds=[(0, 1)], spin=0
        )
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=make_geometry_water(), calculation=make_calculation()
            )
            old = GraphAssignmentRow(stationary=stp, graph=first)
            session.add(old)
            session.commit()
            before = {link.identity.algorithm_name: link for link in stp.identity_links}
            old_graph_id = before["min_graph@0"].identity_id

            # Forced, so that its graph correction doesn't become current
            new = GraphAssignmentRow(stationary=stp, graph=second, is_forced=True)
            session.add(new)
            session.commit()

            assert stp.graph == second
            assert [a.is_current for a in stp.graph_assignments] == [False, True, False]
            after = {link.identity.algorithm_name: link for link in stp.identity_links}
            assert set(after) == set(before)
            for name in ("rdkit_inchi@1", "rdkit_inchi_conn@1", "rdkit_smiles@1"):
                assert after[name] is before[name]
                assert after[name].graph_assignment_id is None
            assert (
                after["hill_formula@1"].identity_id
                == before["hill_formula@1"].identity_id
            )
            assert after["min_graph@0"].identity.value == protomol.canonical_json(
                second
            )
            assert after["min_graph@0"].graph_assignment_id == new.id
            # The old identity is kept, as identities are never deleted
            assert session.get(IdentityRow, old_graph_id) is not None

    def test_last_added_assignment_is_current(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """Of two caller assignments in one flush, the last added becomes current."""
        first = protomol.StereoMolGraph(symbols=["O", "H", "H"], bonds=[(0, 1), (0, 2)])
        second = protomol.StereoMolGraph(
            symbols=["O", "H", "H"], bonds=[(0, 1)], spin=0
        )
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=make_geometry_water(), calculation=make_calculation()
            )
            session.add(GraphAssignmentRow(stationary=stp, graph=first))
            # Forced, so that its graph correction doesn't become current
            session.add(
                GraphAssignmentRow(stationary=stp, graph=second, is_forced=True)
            )
            session.commit()

            assert stp.graph == second
            assert sum(a.is_current for a in stp.graph_assignments) == 1


_EPIMER_SMILES = "C[C@H](O)/C=C/C"
"""`protomol.examples.species()` with its stereocentre (atom 1) inverted."""


@pytest.fixture
def make_epimer_point(
    make_calculation: Callable[[], CalculationRow],
) -> Callable[..., StationaryPointRow]:
    """Create factory for a point whose geometry is the species example's epimer."""
    geo = protomol.embed(protomol.from_smiles(_EPIMER_SMILES))

    def _make(*, order: int = 0) -> StationaryPointRow:
        return StationaryPointRow(
            geometry=GeometryRow(**geo.model_dump()),
            calculation=make_calculation(),
            order=order,
        )

    return _make


_CH3_O2_SYMBOLS = ["C", "H", "H", "H", "O", "O"]
_CH3_O2_COORDINATES = [
    [0.0, 0.0, 0.0],
    [1.08, 0.0, 0.0],
    [-0.54, 0.935, 0.0],
    [-0.54, -0.935, 0.0],
    [5.0, 0.0, 0.0],
    [6.21, 0.0, 0.0],
]
"""Methyl and O2, 5 A apart: a complex of two fragments."""

_GRAPH_ALGORITHMS = {"pm_conn@0", "pm_low_t@0", "amchi_low_t@0", "min_graph@0"}


class TestGraphClaimsUnchanged:
    """Tests for verify_graph_claims_unchanged_before_flush."""

    @pytest.mark.parametrize("field", ["graph", "source", "stationary"])
    def test_editing_a_stored_claim_raises(
        self,
        make_point: Callable[..., StationaryPointRow],
        database: Database,
        field: str,
    ) -> None:
        """A stored assignment's graph, source and point can't be changed."""
        with database.session() as session:
            point, other = make_point(), make_point()
            session.add_all([point, other])
            session.commit()
            (assignment,) = point.graph_assignments
            value = {
                "graph": None,
                "source": GraphSource.CALLER,
                "stationary": other,
            }[field]
            setattr(assignment, field, value)
            with pytest.raises(ValueError, match=f"{field}.* can't be changed"):
                session.flush()

    def test_equal_values_are_not_changes(
        self, make_point: Callable[..., StationaryPointRow], database: Database
    ) -> None:
        """Merging a detached assignment, or setting an equal graph, passes."""
        with database.session() as session:
            session.expire_on_commit = False
            point = make_point()
            session.add(point)
            session.commit()
            (assignment,) = point.graph_assignments
            graph = assignment.graph
        with database.session() as session:
            merged = session.merge(assignment)
            session.commit()
            merged.graph = graph  # expired, so the old value isn't loaded
            session.commit()
            assert merged.graph == graph

    def test_assignment_can_be_removed(
        self, make_point: Callable[..., StationaryPointRow], database: Database
    ) -> None:
        """Removing an assignment from its point deletes it, rather than raising."""
        with database.session() as session:
            point = make_point()
            session.add(point)
            session.commit()
            point.graph_assignments.clear()
            session.commit()
            assert session.exec(select(GraphAssignmentRow)).all() == []


def _ch3_o2_geometry(spin: int) -> GeometryRow:
    """The CH3...O2 complex geometry with total `spin`."""
    return GeometryRow(
        symbols=_CH3_O2_SYMBOLS, coordinates=_CH3_O2_COORDINATES, charge=0, spin=spin
    )


class TestComplexes:
    """A minimum whose geometry is a complex of several fragments."""

    def test_perceived_when_fragment_spins_fit_one_way(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
    ) -> None:
        """Quartet CH3...O2 is perceived as doublet CH3 and triplet O2."""
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=_ch3_o2_geometry(spin=3), calculation=make_calculation()
            )
            session.add(stp)
            session.commit()

            [assignment] = stp.graph_assignments
            assert assignment.source == GraphSource.PERCEIVED
            assert isinstance(stp.graph, protomol.StereoMolGraph)
            assert stp.graph.fragments == (
                protomol.Fragment(atoms=(0, 1, 2, 3), charge=0, spin=1),
                protomol.Fragment(atoms=(4, 5), charge=0, spin=2),
            )
            assert {i.algorithm.name for i in _identities(stp)} >= _GRAPH_ALGORITHMS

    def test_ambiguous_fragment_spins_skip_graph_identities(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
    ) -> None:
        """Doublet CH3...O2 fits singlet or triplet O2: no graph, with a warning."""
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=_ch3_o2_geometry(spin=1), calculation=make_calculation()
            )
            session.add(stp)
            with pytest.warns(IdentityGenerationWarning, match="no graph perceived"):
                session.commit()

            [assignment] = stp.graph_assignments
            assert assignment.source == GraphSource.PERCEIVED
            assert assignment.graph is None
            assert assignment.check == GraphCheck.INCONSISTENT
            assert "fragments" in assignment.check_details["perception"]
            assert _graph_identity_names(stp) == set()
            assert set(_builtin_values(stp)) == {
                "rdkit_inchi_conn@1",
                "rdkit_inchi@1",
                "rdkit_smiles@1",
                "hill_formula@1",
            }

    def test_caller_assigned_fragments_give_graph_identities(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
    ) -> None:
        """A caller who knows the fragment spins assigns the graph; it is used."""
        gra = protomol.StereoMolGraph(
            symbols=_CH3_O2_SYMBOLS,
            bonds=[(0, 1), (0, 2), (0, 3), (4, 5)],
            fragments=[
                protomol.Fragment(atoms=(0, 1, 2, 3), charge=0, spin=1),
                protomol.Fragment(atoms=(4, 5), charge=0, spin=0),
            ],
        )
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=_ch3_o2_geometry(spin=1), calculation=make_calculation()
            )
            assignment = GraphAssignmentRow(stationary=stp, graph=gra)
            session.add(assignment)
            session.commit()

            assert stp.graph == gra
            assert {i.algorithm.name for i in _identities(stp)} >= _GRAPH_ALGORITHMS
            for name in _GRAPH_ALGORITHMS:
                link = _link_for_algorithm(stp, name)
                assert link.graph_assignment_id == assignment.id


class TestStereoCorrections:
    """A stereo site that disagrees with the geometry gets a graph correction."""

    def test_flipped_site_is_corrected(
        self,
        graph_database: Database,
        make_epimer_point: Callable[..., StationaryPointRow],
    ) -> None:
        """The correction becomes current, identities follow it, the original stays."""
        gra = protomol.examples.species()
        epimer = protomol.from_smiles(_EPIMER_SMILES)
        with graph_database.session() as session:
            stp = make_epimer_point()
            caller = GraphAssignmentRow(stationary=stp, graph=gra)
            session.add(caller)
            session.commit()
            stp_id, caller_id = stp.id, caller.id

        with graph_database.session() as session:
            stp = session.get(StationaryPointRow, stp_id)
            assert stp is not None
            assert stp.graph == epimer
            original, correction = stp.graph_assignments
            assert original.id == caller_id
            assert not original.is_current
            assert original.check == GraphCheck.INCONSISTENT
            assert original.check_details == {"stereo": [1]}
            assert correction.is_current
            assert correction.source == GraphSource.CORRECTION
            assert correction.corrects_id == caller_id
            assert correction.autostorage_version == autostorage.__version__
            assert correction.rdkit_version == rdkit.__version__
            link = _link_for_algorithm(stp, "min_graph@0")
            assert link.identity.value == protomol.canonical_json(epimer)
            assert link.graph_assignment_id == correction.id

    def test_forced_stays_current_over_its_correction(
        self,
        graph_database: Database,
        make_epimer_point: Callable[..., StationaryPointRow],
    ) -> None:
        """A forced graph with a flipped site stays current; its correction doesn't."""
        gra = protomol.examples.species()
        epimer = protomol.from_smiles(_EPIMER_SMILES)
        with graph_database.session() as session:
            stp = make_epimer_point()
            session.add(GraphAssignmentRow(stationary=stp, graph=gra, is_forced=True))
            session.commit()

            forced, correction = stp.graph_assignments
            assert forced.is_current
            assert forced.check == GraphCheck.INCONSISTENT
            assert forced.check_details == {"stereo": [1]}
            assert not correction.is_current
            assert correction.source == GraphSource.CORRECTION
            assert correction.corrects_id == forced.id
            assert correction.graph == epimer
            # Not current, so never checked
            assert correction.check == GraphCheck.UNCHECKED
            assert stp.graph == gra
            link = _link_for_algorithm(stp, "min_graph@0")
            assert link.identity.value == protomol.canonical_json(gra)

    def test_later_caller_is_current_over_correction(
        self,
        graph_database: Database,
        make_epimer_point: Callable[..., StationaryPointRow],
    ) -> None:
        """A caller assignment added after a correction becomes current."""
        epimer = protomol.from_smiles(_EPIMER_SMILES)
        with graph_database.session() as session:
            stp = make_epimer_point()
            session.add(
                GraphAssignmentRow(stationary=stp, graph=protomol.examples.species())
            )
            session.commit()

            later = GraphAssignmentRow(stationary=stp, graph=epimer)
            session.add(later)
            session.commit()

            assert [a.source for a in stp.graph_assignments] == [
                GraphSource.CALLER,
                GraphSource.CORRECTION,
                GraphSource.CALLER,
            ]
            assert stp.current_graph_assignment is later
            assert later.check == GraphCheck.CONSISTENT
            link = _link_for_algorithm(stp, "min_graph@0")
            assert link.graph_assignment_id == later.id

    def test_new_caller_is_current_after_loading_corrects(
        self,
        graph_database: Database,
        make_epimer_point: Callable[..., StationaryPointRow],
    ) -> None:
        """A new caller assignment becomes current after `corrects` was loaded."""
        epimer = protomol.from_smiles(_EPIMER_SMILES)
        with graph_database.session() as session:
            stp = make_epimer_point()
            session.add(
                GraphAssignmentRow(stationary=stp, graph=protomol.examples.species())
            )
            session.commit()
            original, correction = stp.graph_assignments
            assert correction.corrects is original

            later = GraphAssignmentRow(stationary=stp, graph=epimer)
            session.add(later)
            session.commit()

            assert stp.current_graph_assignment is later
            assert not correction.is_current

    def test_plain_graph_is_not_corrected(
        self,
        graph_database: Database,
        make_epimer_point: Callable[..., StationaryPointRow],
    ) -> None:
        """A graph with no stereo has no sites to re-read."""
        plain = protomol.without_stereo(protomol.examples.species())
        with graph_database.session() as session:
            stp = make_epimer_point()
            session.add(GraphAssignmentRow(stationary=stp, graph=plain))
            session.commit()

            [assignment] = stp.graph_assignments
            assert assignment.is_current
            assert assignment.source == GraphSource.CALLER
            assert stp.graph == plain

    def test_geometry_change_rechecks_current(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
    ) -> None:
        """A new geometry that flips a site corrects the current assignment."""
        gra = protomol.examples.species()
        epimer = protomol.from_smiles(_EPIMER_SMILES)
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=GeometryRow(**protomol.embed(gra).model_dump()),
                calculation=make_calculation(),
            )
            caller = GraphAssignmentRow(stationary=stp, graph=gra)
            session.add(caller)
            session.commit()
            assert caller.check == GraphCheck.CONSISTENT

            stp.geometry = GeometryRow(**protomol.embed(epimer).model_dump())
            session.commit()

            assert caller.check == GraphCheck.INCONSISTENT
            assert stp.graph == epimer
            assert stp.current_graph_assignment.corrects_id == caller.id
            link = _link_for_algorithm(stp, "min_graph@0")
            assert link.identity.value == protomol.canonical_json(epimer)


_ETHANOL_FROM_SMILES = protomol.from_smiles("CCO")
"""Ethanol; its hydroxyl bond is O2-H8."""


@pytest.fixture
def make_ethanol_point(
    make_calculation: Callable[[], CalculationRow],
) -> Callable[..., StationaryPointRow]:
    """Create factory for an ethanol point with its O-H bond stretched to `ratio`.

    `ratio` is the O-H distance over the covalent-radius sum: a bond is perceived
    below 1.3, and protomol's check calls it clearly broken beyond 1.4.
    """
    geo = protomol.embed(_ETHANOL_FROM_SMILES)

    def _make(
        ratio: float, *, charge: int = 0, spin: int = 0, order: int = 0
    ) -> StationaryPointRow:
        coords = np.array(geo.coordinates)
        bond = coords[8] - coords[2]
        radii = geo.covalent_radii[2] + geo.covalent_radii[8]
        coords[8] = coords[2] + ratio * radii * bond / np.linalg.norm(bond)
        return StationaryPointRow(
            geometry=GeometryRow(
                symbols=geo.symbols, coordinates=coords, charge=charge, spin=spin
            ),
            calculation=make_calculation(),
            order=order,
        )

    return _make


class TestConnectivityCorrections:
    """A minimum whose graph clearly disagrees in bonds gets a perceived correction."""

    def test_severed_bond_is_corrected(
        self,
        graph_database: Database,
        make_ethanol_point: Callable[..., StationaryPointRow],
    ) -> None:
        """The perceived correction becomes current, and identities follow it."""
        with graph_database.session() as session:
            stp = make_ethanol_point(3.0)
            caller = GraphAssignmentRow(stationary=stp, graph=_ETHANOL_FROM_SMILES)
            session.add(caller)
            session.commit()
            stp_id, caller_id = stp.id, caller.id

        with graph_database.session() as session:
            stp = session.get(StationaryPointRow, stp_id)
            assert stp is not None
            original, correction = stp.graph_assignments
            assert original.id == caller_id
            assert not original.is_current
            assert original.check == GraphCheck.INCONSISTENT
            assert original.check_details == {
                "connectivity": {
                    "missing_bonds": [[2, 8]],
                    "fragments": [[0, 1, 2, 3, 4, 5, 6, 7], [8]],
                }
            }
            assert correction.is_current
            assert correction.source == GraphSource.CORRECTION
            assert correction.corrects_id == caller_id
            assert correction.check == GraphCheck.CONSISTENT
            assert correction.autostorage_version == autostorage.__version__
            assert correction.rdkit_version == rdkit.__version__
            perceived = stp.graph
            assert perceived is not None
            assert sorted(perceived.bonds) == sorted(
                set(_ETHANOL_FROM_SMILES.bonds) - {(2, 8)}
            )
            link = _link_for_algorithm(stp, "min_graph@0")
            assert link.identity.value == protomol.canonical_json(perceived)
            assert link.graph_assignment_id == correction.id

    def test_plain_graph_gets_plain_correction(
        self,
        graph_database: Database,
        make_ethanol_point: Callable[..., StationaryPointRow],
    ) -> None:
        """A graph given without stereo is corrected by a graph without stereo."""
        plain = protomol.without_stereo(_ETHANOL_FROM_SMILES)
        with graph_database.session() as session:
            stp = make_ethanol_point(3.0)
            session.add(GraphAssignmentRow(stationary=stp, graph=plain))
            session.commit()

            _, correction = stp.graph_assignments
            assert correction.is_current
            assert correction.source == GraphSource.CORRECTION
            assert stp.graph == protomol.MolGraph(
                symbols=plain.symbols,
                bonds=sorted(set(plain.bonds) - {(2, 8)}),
                spin=0,
            )

    def test_forced_graph_gets_perceived_correction(
        self,
        graph_database: Database,
        make_ethanol_point: Callable[..., StationaryPointRow],
    ) -> None:
        """A forced graph with a severed bond is marked and gets a perceived one."""
        with graph_database.session() as session:
            stp = make_ethanol_point(3.0)
            session.add(
                GraphAssignmentRow(
                    stationary=stp, graph=_ETHANOL_FROM_SMILES, is_forced=True
                )
            )
            session.commit()

            forced, correction = stp.graph_assignments
            assert forced.check_details["connectivity"]["missing_bonds"] == [[2, 8]]
            assert correction.corrects_id == forced.id
            assert correction.graph is not None
            assert sorted(correction.graph.bonds) == sorted(
                set(_ETHANOL_FROM_SMILES.bonds) - {(2, 8)}
            )

    def test_bond_near_the_cutoff_agrees(
        self,
        graph_database: Database,
        make_ethanol_point: Callable[..., StationaryPointRow],
    ) -> None:
        """A bond just past the cutoff, within the margin, agrees with the graph."""
        with graph_database.session() as session:
            stp = make_ethanol_point(1.35)
            session.add(GraphAssignmentRow(stationary=stp, graph=_ETHANOL_FROM_SMILES))
            session.commit()

            [assignment] = stp.graph_assignments
            assert assignment.is_current
            assert assignment.check == GraphCheck.CONSISTENT
            assert assignment.check_details == {}

    def test_charged_split_is_marked_not_corrected(
        self,
        graph_database: Database,
        make_ethanol_point: Callable[..., StationaryPointRow],
    ) -> None:
        """A charged geometry that splits fails perception: marked with the error."""
        with graph_database.session() as session:
            stp = make_ethanol_point(3.0, charge=1, spin=1)
            session.add(GraphAssignmentRow(stationary=stp, graph=_ETHANOL_FROM_SMILES))
            with pytest.warns(IdentityGenerationWarning, match="charge"):
                session.commit()

            [assignment] = stp.graph_assignments
            assert assignment.is_current
            assert assignment.check == GraphCheck.INCONSISTENT
            assert assignment.check_details["connectivity"]["fragments"] == [
                [0, 1, 2, 3, 4, 5, 6, 7],
                [8],
            ]
            assert (
                "carries charge 1" in assignment.check_details["connectivity"]["error"]
            )

    def test_failed_perception_is_marked_not_corrected(
        self,
        graph_database: Database,
        make_ethanol_point: Callable[..., StationaryPointRow],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A geometry that can't be re-perceived keeps its graph, with the error."""

        def _fail(_geo: Geometry) -> protomol.StereoMolGraph:
            msg = "no Lewis structure"
            raise protomol.GraphError(msg)

        monkeypatch.setattr(events, "from_geometry", _fail)
        with graph_database.session() as session:
            stp = make_ethanol_point(3.0)
            session.add(GraphAssignmentRow(stationary=stp, graph=_ETHANOL_FROM_SMILES))
            session.commit()

            [assignment] = stp.graph_assignments
            assert assignment.is_current
            assert assignment.check == GraphCheck.INCONSISTENT
            assert assignment.check_details["connectivity"]["error"] == (
                "GraphError: no Lewis structure"
            )

    def test_conformational_saddle_point_is_marked_not_corrected(
        self,
        graph_database: Database,
        make_ethanol_point: Callable[..., StationaryPointRow],
    ) -> None:
        """A saddle point's species graph with a severed bond is only marked."""
        with graph_database.session() as session:
            stp = make_ethanol_point(3.0, order=1)
            session.add(GraphAssignmentRow(stationary=stp, graph=_ETHANOL_FROM_SMILES))
            session.commit()

            [assignment] = stp.graph_assignments
            assert assignment.is_current
            assert assignment.check == GraphCheck.INCONSISTENT
            assert assignment.check_details == {
                "connectivity": {
                    "missing_bonds": [[2, 8]],
                    "fragments": [[0, 1, 2, 3, 4, 5, 6, 7], [8]],
                }
            }

    def test_stereo_correction_yields_to_connectivity(
        self,
        graph_database: Database,
        make_epimer_point: Callable[..., StationaryPointRow],
    ) -> None:
        """Both checks mark the original; only the perceived correction is added."""
        gra = protomol.examples.species()
        with graph_database.session() as session:
            stp = make_epimer_point()
            # The species graph with its O-H bond (atom 2 to its hydrogen) dropped
            [oh] = [b for b in gra.bonds if 2 in b and gra.symbols[sum(b) - 2] == "H"]
            broken = protomol.StereoMolGraph(
                symbols=gra.symbols,
                bonds=[b for b in gra.bonds if b != oh],
                atom_stereo=gra.atom_stereo,
                bond_stereo=gra.bond_stereo,
                spin=gra.spin,
            )
            original = GraphAssignmentRow(stationary=stp, graph=broken)
            session.add(original)
            session.commit()

            assert set(original.check_details) == {"connectivity", "stereo"}
            assert original.check_details["connectivity"]["extra_bonds"] == [list(oh)]
            assert [a.source for a in stp.graph_assignments] == [
                GraphSource.CALLER,
                GraphSource.CORRECTION,
            ]
            assert stp.graph == protomol.from_smiles(_EPIMER_SMILES)


_H2_LOSS_GRAPH = protomol.ReactionGraph(
    symbols=["C", "C", "C", "O", "H", "H", "H", "H", "H", "H"],
    bonds=[
        (0, 1),
        (0, 2),
        (0, 5),
        (0, 6),
        (1, 7),
        (1, 8),
        (1, 9),
        (2, 3),
        (2, 4),
        (4, 6),
    ],
    breaking=[(0, 6), (2, 4)],
    forming=[(4, 6)],
    spin=0,
)
"""H2 loss from C0 and C2, which the `ts_point` geometry doesn't fit.

H4 and H6 are not among each other's nearest atoms, and C2-H4 is a full bond.
"""


class TestSaddlePointConnectivity:
    """A saddle point's reaction graph is checked for connectivity, never corrected."""

    def test_consistent_ts_marks_assignment_consistent(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        ts_point: tuple[Geometry, protomol.ReactionGraph],
    ) -> None:
        """A TS geometry that fits its reaction graph marks it consistent."""
        geo, rxn = ts_point
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=GeometryRow(**geo.model_dump()),
                calculation=make_calculation(),
                order=1,
            )
            assignment = GraphAssignmentRow(stationary=stp, graph=rxn)
            session.add(assignment)
            session.commit()

            assert assignment.check == GraphCheck.CONSISTENT
            assert assignment.check_details == {}
            assert stp.graph == rxn

    def test_wrong_reaction_graph_marks_assignment_inconsistent(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        ts_point: tuple[Geometry, protomol.ReactionGraph],
    ) -> None:
        """A graph whose bonds the TS geometry contradicts is flagged, not raised."""
        geo, _ = ts_point
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=GeometryRow(**geo.model_dump()),
                calculation=make_calculation(),
                order=1,
            )
            assignment = GraphAssignmentRow(stationary=stp, graph=_H2_LOSS_GRAPH)
            session.add(assignment)
            session.commit()
            assignment_id = assignment.id
        with graph_database.session() as session:
            assignment = session.get(GraphAssignmentRow, assignment_id)
            assert assignment is not None
            assert assignment.is_current
            assert assignment.graph == _H2_LOSS_GRAPH
            assert assignment.check == GraphCheck.INCONSISTENT
            # C2-H6 is a full bond (1.05 times the radius sum); H4-H6 is 2.7 times
            assert assignment.check_details == {
                "connectivity": {
                    "extra_bonds": [[2, 6]],
                    "distant_reacting_bonds": [[4, 6]],
                }
            }
            stmt = query.graph_assignments(check=GraphCheck.INCONSISTENT)
            assert session.exec(stmt).all() == [assignment]

    def test_severed_spectator_bond_is_marked_not_corrected(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        ts_point: tuple[Geometry, protomol.ReactionGraph],
    ) -> None:
        """A TS whose spectator C1-H7 is severed is marked; nothing is corrected."""
        geo, rxn = ts_point
        coords = np.array(geo.coordinates)
        away = coords[7] - coords[1]
        coords[7] += 3.0 * away / np.linalg.norm(away)
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=GeometryRow(
                    **geo.model_dump(exclude={"coordinates"}), coordinates=coords
                ),
                calculation=make_calculation(),
                order=1,
            )
            assignment = GraphAssignmentRow(stationary=stp, graph=rxn)
            session.add(assignment)
            session.commit()

            assert stp.graph_assignments == [assignment]
            assert assignment.is_current
            assert assignment.check == GraphCheck.INCONSISTENT
            assert assignment.check_details == {
                "connectivity": {
                    "missing_bonds": [[1, 7]],
                    "fragments": [[0, 1, 2, 3, 4, 5, 6, 8, 9], [7]],
                }
            }

    def test_geometry_change_rechecks_current_assignment(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        ts_point: tuple[Geometry, protomol.ReactionGraph],
    ) -> None:
        """A new geometry that severs a breaking bond marks it inconsistent."""
        geo, rxn = ts_point
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=GeometryRow(**geo.model_dump()),
                calculation=make_calculation(),
                order=1,
            )
            assignment = GraphAssignmentRow(stationary=stp, graph=rxn)
            session.add(assignment)
            session.commit()
            assert assignment.check == GraphCheck.CONSISTENT

            # Pull H6 2 Å further from C2, away from both carbons
            coords = np.array(geo.coordinates)
            away = coords[6] - coords[2]
            coords[6] += 2.0 * away / np.linalg.norm(away)
            stp.geometry = GeometryRow(
                **geo.model_dump(exclude={"coordinates"}), coordinates=coords
            )
            session.commit()

            assert stp.graph_assignments == [assignment]
            assert assignment.is_current
            assert assignment.check == GraphCheck.INCONSISTENT
            # C0-H6 and C2-H6 are now 3.6 and 2.9 times the radius sum
            assert assignment.check_details["connectivity"] == {
                "distant_reacting_bonds": [[0, 6], [2, 6]]
            }

    def test_caller_with_stereo_correction_is_connectivity_checked(
        self,
        graph_database: Database,
        make_calculation: Callable[[], CalculationRow],
        ts_point: tuple[Geometry, protomol.ReactionGraph],
    ) -> None:
        """A caller's graph keeps its connectivity findings next to its correction's."""
        geo, rxn = ts_point
        # Pull H6 2 Å further from C2, severing the breaking bond C0-H6
        coords = np.array(geo.coordinates)
        away = coords[6] - coords[2]
        coords[6] += 2.0 * away / np.linalg.norm(away)
        severed = geo.model_copy(update={"coordinates": coords})
        stereo = protomol.with_parities(
            protomol.transition_state(protomol.low_t(rxn)), geo
        )
        flipped = protomol.enantiomer(stereo)
        with graph_database.session() as session:
            stp = StationaryPointRow(
                geometry=GeometryRow(**severed.model_dump()),
                calculation=make_calculation(),
                order=1,
            )
            caller = GraphAssignmentRow(stationary=stp, graph=flipped)
            session.add(caller)
            session.commit()

            _, correction = stp.graph_assignments
            assert correction.is_current
            assert correction.corrects is caller
            connectivity = {"distant_reacting_bonds": [[0, 6], [2, 6]]}
            assert caller.check_details == {
                "connectivity": connectivity,
                "stereo": [1],
            }
            assert correction.check_details == {"connectivity": connectivity}


def _reversed_identity_fn(
    geo: Geometry,
    gra: AnyGraph | None = None,  # noqa: ARG001
    other_geos: Mapping[str, Geometry] | None = None,  # noqa: ARG001
) -> IdentityResult:
    """A fake canonical identity: the atom count, with the atoms reversed."""
    natoms = geo.atom_count
    atom_map = list(reversed(range(natoms)))
    return IdentityResult(str(natoms), atom_map=atom_map, cache={"natoms": natoms})


def _bad_map_identity_fn(
    geo: Geometry,  # noqa: ARG001
    gra: AnyGraph | None = None,  # noqa: ARG001
    other_geos: Mapping[str, Geometry] | None = None,  # noqa: ARG001
) -> IdentityResult:
    """A broken identity whose atom map repeats an atom."""
    return IdentityResult("bad", atom_map=[0, 0, 1])


@pytest.fixture
def result_database(
    db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[Database]:
    """A database with algorithms returning a good and a bad `IdentityResult`."""
    monkeypatch.setattr(
        IdentityAlgorithmRegistry,
        "algorithms",
        list(IdentityAlgorithmRegistry.algorithms),
    )
    IdentityAlgorithmRegistry.register(
        name="reversed@1", kind=IdentityKind.FORMULA, identity_fn=_reversed_identity_fn
    )
    IdentityAlgorithmRegistry.register(
        name="bad_map@1", kind=IdentityKind.FORMULA, identity_fn=_bad_map_identity_fn
    )
    with Database(db_path) as db:
        yield db


class TestIdentityResult:
    """An `IdentityResult` sets the link's `atom_map` and `algorithm_cache`."""

    def test_atom_map_and_cache(
        self,
        result_database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """A good result is stored on the link; a bad atom map skips the identity."""
        with result_database.session() as session:
            stp = StationaryPointRow(
                geometry=make_geometry_water(), calculation=make_calculation()
            )
            session.add(stp)
            with pytest.warns(IdentityGenerationWarning, match="not a permutation"):
                session.commit()
            session.expire_all()

            link = _link_for_algorithm(stp, "reversed@1")
            assert link.identity.value == "3"
            assert link.atom_map == [2, 1, 0]
            assert link.algorithm_cache == {"natoms": 3}
            names = {i.algorithm_name for i in _identities(stp)}
            assert "bad_map@1" not in names
            assert link.identity.algorithm_cache is None
            # A plain-string identity has neither
            formula = _link_for_algorithm(stp, "hill_formula@1")
            assert formula.atom_map is None
            assert formula.algorithm_cache is None

    @pytest.mark.parametrize("atom_map", [[0, 1], [0, 1, 3], [0, 0, 1]])
    def test_bad_atom_map_written_directly_raises(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
        atom_map: list[int],
    ) -> None:
        """An atom map that doesn't permute the point's atoms fails the flush."""
        with database.session() as session:
            stp = StationaryPointRow(
                geometry=make_geometry_water(), calculation=make_calculation()
            )
            session.add(stp)
            session.commit()

            link = _link_for_algorithm(stp, "hill_formula@1")
            link.atom_map = atom_map
            with pytest.raises(ValueError, match=f"'hill_formula@1'.*{stp.id}"):
                session.flush()
            session.rollback()

            link.atom_map = [1, 2, 0]
            session.commit()
            session.expire_all()
            assert link.atom_map == [1, 2, 0]


class TestPersistedSiblingIdentities:
    """Child identities of persisted siblings are passed to algorithms."""

    def test_sibling_smiles_reused(
        self,
        database: Database,
        make_calculation: Callable[[], CalculationRow],
        make_geometry_water: Callable[[], GeometryRow],
    ) -> None:
        """A new stationary point reuses its persisted sibling's SMILES."""
        with database.session() as session:
            calc = make_calculation()
            stp1 = StationaryPointRow(geometry=make_geometry_water(), calculation=calc)
            session.add(stp1)
            session.commit()

            # Replace the canonical SMILES with an equivalent, non-canonical one
            smiles_link = _link_for_algorithm(stp1, "rdkit_smiles@1")
            stp1.identity_links.remove(smiles_link)
            stp1.identity_links.append(
                IdentityStationaryLink(
                    identity=IdentityRow(
                        algorithm_name="rdkit_smiles@1", value="[H]O[H]"
                    )
                )
            )
            session.commit()

            stp2 = StationaryPointRow(geometry=make_geometry_water(), calculation=calc)
            session.add(stp2)
            session.commit()

            assert _identity_for_algorithm(stp2, "rdkit_smiles@1").value == "[H]O[H]"


def _failing_hash_fn(
    program: str,  # noqa: ARG001
    method: str,  # noqa: ARG001
    basis: str | None,  # noqa: ARG001
    keywords: Any,  # noqa: ANN401, ARG001
) -> str:
    """Hash function that always raises."""
    msg = "cannot hash"
    raise ValueError(msg)


def _empty_hash_fn(
    program: str,  # noqa: ARG001
    method: str,  # noqa: ARG001
    basis: str | None,  # noqa: ARG001
    keywords: Any,  # noqa: ANN401, ARG001
) -> str:
    """Hash function that returns an empty string."""
    return ""


def _long_hash_fn(
    program: str,  # noqa: ARG001
    method: str,  # noqa: ARG001
    basis: str | None,  # noqa: ARG001
    keywords: Any,  # noqa: ANN401, ARG001
) -> str:
    """Hash function that returns a value at the length limit."""
    return "x" * MAX_MODEL_HASH_LENGTH


def _registered(
    name: str,
    hash_fn: ModelHashProtocol,
    programs: set[str] | None = None,
) -> Generator[ModelHashAlgorithm]:
    """Register a test algorithm, and remove it from the registry afterwards."""
    algorithm = ModelHashAlgorithmRegistry.register(
        name, ModelHashKind.FINE, hash_fn, programs=programs
    )
    yield algorithm
    ModelHashAlgorithmRegistry.algorithms.remove(algorithm)


@pytest.fixture
def failing_hash_database(db_path: Path) -> Generator[Database]:
    """A database opened with an always-failing model hash algorithm registered."""
    # Registered before the database opens, so that the algorithm is seeded
    for _ in _registered("failing_test@1", _failing_hash_fn):
        with Database(db_path) as db:
            yield db


def _orca_hash_fn(
    program: str,
    method: str,
    basis: str | None,  # noqa: ARG001
    keywords: Any,  # noqa: ANN401, ARG001
) -> str:
    """Hash function for ORCA models."""
    return f"{program}:{method}"


@pytest.fixture
def orca_database(db_path: Path) -> Generator[Database]:
    """A database opened with an ORCA-only model hash algorithm registered."""
    for _ in _registered("orca_test@1", _orca_hash_fn, programs={"orca"}):
        with Database(db_path) as db:
            yield db


@pytest.fixture
def empty_hash_database(db_path: Path) -> Generator[Database]:
    """A database opened with an empty-valued model hash algorithm registered."""
    for _ in _registered("empty_test@1", _empty_hash_fn):
        with Database(db_path) as db:
            yield db


@pytest.fixture
def long_hash_database(db_path: Path) -> Generator[Database]:
    """A database opened with a too-long-valued model hash algorithm registered."""
    for _ in _registered("long_test@1", _long_hash_fn):
        with Database(db_path) as db:
            yield db


def _hash_values(model: ModelRow) -> dict[str | None, str]:
    """Return the model's hash values keyed by algorithm name."""
    return {link.hash.algorithm_name: link.hash.value for link in model.hash_links}


def _hash_rows(session: Session, algorithm_name: str) -> list[ModelHashRow]:
    """Return every stored hash row of an algorithm."""
    return list(
        session.exec(
            select(ModelHashRow).where(ModelHashRow.algorithm_name == algorithm_name)
        )
    )


class TestModelHashes:
    """Models get hashes from the registered algorithms on flush."""

    def test_new_model_gets_builtin_hashes(self, database: Database) -> None:
        """A new model is linked to one hash per built-in algorithm."""
        with database.session() as session:
            model = ModelRow(program="ORCA", method="B3LYP", basis="6-31G*")
            session.add(model)
            session.commit()

            assert len(model.hash_links) == N_BUILTIN_HASHES
            hashes = _hash_values(model)
            assert set(hashes) == {"minimal@1", "exact@1"}
            assert hashes["minimal@1"] == "b3lyp/6-31g*"
            assert len(hashes["exact@1"]) == 64

    def test_same_method_different_keywords(self, database: Database) -> None:
        """Models differing in keywords share minimal@1 but not exact@1."""
        with database.session() as session:
            models = [
                ModelRow(program="orca", method="b3lyp", keywords={"a": 1}),
                ModelRow(program="orca", method="b3lyp", keywords={"a": 2}),
            ]
            session.add_all(models)
            session.commit()

            assert len(_hash_rows(session, "minimal@1")) == 1
            assert len(_hash_rows(session, "exact@1")) == NDIM_2  # one per model
            assert (
                _hash_values(models[0])["minimal@1"]
                == _hash_values(models[1])["minimal@1"]
            )

    def test_identical_models_share_hash_rows(self, database: Database) -> None:
        """Identical models are stored twice and share their hash rows."""
        with database.session() as session:
            first = ModelRow(program="orca", method="b3lyp", keywords={"a": 1})
            second = ModelRow(program="orca", method="b3lyp", keywords={"a": 1})
            # Same flush: the per-flush cache's job
            session.add_all([first, second])
            session.commit()
            third = ModelRow(program="orca", method="b3lyp", keywords={"a": 1})
            # Later flush: found in the database
            session.add(third)
            session.commit()

            assert len(session.exec(select(ModelRow)).all()) == NDIM_3
            assert len(_hash_rows(session, "minimal@1")) == 1
            assert len(_hash_rows(session, "exact@1")) == 1
            ids = {
                frozenset(link.hash_id for link in m.hash_links)
                for m in (first, second, third)
            }
            assert len(ids) == 1

    def test_failing_hash_warns(self, failing_hash_database: Database) -> None:
        """A hash function that raises is skipped with a warning; the rest attach."""
        with failing_hash_database.session() as session:
            model = ModelRow(program="orca", method="b3lyp")
            session.add(model)
            with pytest.warns(
                ModelHashGenerationWarning, match=r"failing_test@1.*ValueError"
            ):
                session.flush()

            assert set(_hash_values(model)) == {"minimal@1", "exact@1"}

    def test_empty_hash_skipped(self, empty_hash_database: Database) -> None:
        """An empty hash value is skipped with a warning."""
        with empty_hash_database.session() as session:
            model = ModelRow(program="orca", method="b3lyp")
            session.add(model)
            with pytest.warns(ModelHashGenerationWarning, match="empty hash"):
                session.flush()

            assert "empty_test@1" not in _hash_values(model)

    def test_long_hash_skipped(self, long_hash_database: Database) -> None:
        """A hash value at the length limit is skipped with a warning."""
        with long_hash_database.session() as session:
            model = ModelRow(program="orca", method="b3lyp")
            session.add(model)
            with pytest.warns(ModelHashGenerationWarning, match="255 characters"):
                session.flush()

            assert set(_hash_values(model)) == {"minimal@1", "exact@1"}

    def test_edit_keywords_rehashes(self, database: Database) -> None:
        """Reassigning or extending keywords replaces exact@1 and keeps minimal@1."""
        with database.session() as session:
            model = ModelRow(program="orca", method="b3lyp", keywords={"a": 1})
            session.add(model)
            session.commit()
            links = {
                link.hash.algorithm_name: link.hash_id for link in model.hash_links
            }
            old_exact = _hash_values(model)["exact@1"]

            model.keywords = {"a": 2}  # reassigned
            session.commit()
            reassigned = _hash_values(model)["exact@1"]
            assert reassigned != old_exact

            model.keywords["b"] = 3  # top-level key added in place
            session.commit()
            added = _hash_values(model)["exact@1"]
            assert added not in {old_exact, reassigned}

            new_links = {
                link.hash.algorithm_name: link.hash_id for link in model.hash_links
            }
            assert len(model.hash_links) == N_BUILTIN_HASHES
            assert new_links["minimal@1"] == links["minimal@1"]
            assert new_links["exact@1"] != links["exact@1"]
            # The old exact@1 row stays in the table
            assert len(_hash_rows(session, "exact@1")) == NDIM_3

    def test_edit_method_rehashes(self, database: Database) -> None:
        """Changing the method replaces the minimal@1 link."""
        with database.session() as session:
            model = ModelRow(program="orca", method="b3lyp", basis="def2-svp")
            session.add(model)
            session.commit()

            model.method = "pbe0"
            session.commit()

            assert _hash_values(model)["minimal@1"] == "pbe0/def2-svp"

    def test_unrelated_edit_keeps_links(self, database: Database) -> None:
        """Editing `program_version` doesn't touch the hash links."""
        with database.session() as session:
            model = ModelRow(program="orca", method="b3lyp")
            session.add(model)
            session.commit()
            before = {link.hash_id for link in model.hash_links}

            model.program_version = "6.1"
            session.commit()

            assert {link.hash_id for link in model.hash_links} == before

    def test_program_restricted_algorithm(self, orca_database: Database) -> None:
        """A program-restricted algorithm links models of that program only."""
        with orca_database.session() as session:
            orca = ModelRow(program="ORCA", method="b3lyp")
            psi4 = ModelRow(program="psi4", method="b3lyp")
            session.add_all([orca, psi4])
            session.commit()

            assert _hash_values(orca)["orca_test@1"] == "ORCA:b3lyp"
            assert "orca_test@1" not in _hash_values(psi4)

    def test_delete_model_keeps_hash_rows(self, database: Database) -> None:
        """Deleting a model removes its links and leaves the hash rows."""
        with database.session() as session:
            model = ModelRow(program="orca", method="b3lyp")
            session.add(model)
            session.commit()

            session.delete(model)
            session.commit()

            assert session.exec(select(ModelHashLink)).all() == []
            assert len(session.exec(select(ModelHashRow)).all()) == N_BUILTIN_HASHES
