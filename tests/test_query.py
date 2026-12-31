"""Query module tests."""

from collections.abc import Generator
from pathlib import Path
from typing import Any

import numpy as np
import protomol
import pytest
from autogeom import Geometry
from sqlmodel import Session
from sqlmodel.sql.expression import SelectOfScalar

from autostorage import (
    CalculationGeometryLink,
    CalculationRow,
    Database,
    GeometryRow,
    GraphAssignmentRow,
    GraphCheck,
    GraphSource,
    IdentityAlgorithmRow,
    Model,
    ModelHashAlgorithm,
    ModelHashAlgorithmRow,
    ModelRow,
    PropertyValueRow,
    Role,
    StageRow,
    StationaryPointRow,
    StepRow,
    hill_formula,
    minimal_hash,
    query,
    rdkit_inchi,
)

WATER_INCHI = "InChI=1S/H2O/h1H2"


WATER = Geometry(
    symbols=["O", "H", "H"],
    coordinates=[[0.0, 0.0, 0.0], [0.0, 0.76, 0.59], [0.0, -0.76, 0.59]],
    charge=0,
    spin=0,
)
HF = Model(program="orca", method="hf", basis="sto-3g")
MP2 = Model(program="orca", method="mp2", basis="sto-3g")


@pytest.fixture
def database(tmp_path: Path) -> Generator[Database]:
    """Create an empty database."""
    with Database(tmp_path / "test.db") as db:
        yield db


def _add_point(
    session: Session,
    *,
    shift: float = 0.0,
    model: Model = HF,
    calc_type: str = "opt",
    **kwargs: Any,  # noqa: ANN401
) -> StationaryPointRow:
    """Add a water stationary point, shifted so that its geometry is distinct.

    Its calculation starts from that geometry too.
    """
    geo = WATER.model_copy(update={"coordinates": WATER.coordinates + shift})
    row = GeometryRow.get_or_create(session, geo)
    calc = CalculationRow(
        model=ModelRow.get_or_create(session, model),
        calc_type=calc_type,
        geometry_links=[CalculationGeometryLink(geometry=row, role=Role.INPUT)],
    )
    point = StationaryPointRow(geometry=row, calculation=calc, **kwargs)
    session.add(point)
    return point


@pytest.mark.parametrize("form", ["algorithm", "name", "algorithm row", "identity row"])
def test_stationary_points_by_identity(database: Database, form: str) -> None:
    """An identity can be given in any form, and pseudo points are left out."""
    with database.session() as session:
        point = _add_point(session)
        _add_point(session, shift=0.1, is_pseudo=True)
        session.commit()
        identity = {
            "algorithm": (rdkit_inchi, WATER_INCHI),
            "name": ("rdkit_inchi@1", WATER_INCHI),
            "algorithm row": (
                session.get_one(IdentityAlgorithmRow, "rdkit_inchi@1"),
                WATER_INCHI,
            ),
            "identity row": session.exec(query.identities(rdkit_inchi)).one(),
        }[form]

        assert session.exec(query.stationary_points(identity=identity)).all() == [point]
        other = query.stationary_points(identity=(rdkit_inchi, "InChI=1S/X"))
        assert session.exec(other).all() == []


def test_stationary_points_filters_combine(database: Database) -> None:
    """Each filter selects its own points, and several filters combine with AND."""
    with database.session() as session:
        a = _add_point(session)
        b = _add_point(session, shift=0.1, model=MP2)
        c = _add_point(session, shift=0.2, calc_type="goat")
        d = _add_point(session, shift=0.3, order=1)
        e = _add_point(session, shift=0.4, is_pseudo=True)
        session.commit()

        def select_ids(**filters: Any) -> set[object]:  # noqa: ANN401
            return {p.id for p in session.exec(query.stationary_points(**filters))}

        assert select_ids() == {a.id, b.id, c.id, d.id}
        assert select_ids(include_pseudo=True) == {a.id, b.id, c.id, d.id, e.id}
        assert select_ids(model=MP2) == {b.id}
        assert select_ids(calc_type="goat") == {c.id}
        assert select_ids(order=1) == {d.id}
        # InChIs are for minima only
        assert select_ids(unidentified_by=rdkit_inchi) == {d.id}
        assert select_ids(model=HF, calc_type="opt", order=0) == {a.id}


def test_stationary_points_by_graph_source(database: Database) -> None:
    """Points are selected by the source of their current assignment."""
    with database.session() as session:
        perceived = _add_point(session, order=1)
        assigned = _add_point(session, shift=0.1, order=1)
        session.add(
            GraphAssignmentRow(stationary=assigned, graph=protomol.from_geometry(WATER))
        )
        session.commit()

        stmt = query.stationary_points(order=1, graph_source=GraphSource.PERCEIVED)
        assert session.exec(stmt).all() == [perceived]
        stmt = query.stationary_points(graph_source=GraphSource.CALLER)
        assert session.exec(stmt).all() == [assigned]


def test_stationary_points_by_graph_source_follows_corrections(
    database: Database,
) -> None:
    """A graph correction of a perception counts as perceived, not as the caller's."""
    gra = protomol.examples.species()
    species = protomol.embed(gra)
    epimer = protomol.embed(protomol.from_smiles("C[C@H](O)/C=C/C"))

    def _point(session: Session, geo: Geometry) -> StationaryPointRow:
        point = StationaryPointRow(
            geometry=GeometryRow(**geo.model_dump()),
            calculation=CalculationRow(
                model=ModelRow.get_or_create(session, HF), calc_type="opt"
            ),
        )
        session.add(point)
        return point

    with database.session() as session:
        perceived = _point(session, species)
        caller = _point(session, epimer)
        session.add(GraphAssignmentRow(stationary=caller, graph=gra))
        session.commit()
        # The new geometry flips the perceived stereocentre: a graph correction
        perceived.geometry = GeometryRow(
            **epimer.model_dump(exclude={"coordinates"}),
            coordinates=epimer.coordinates + 0.1,
        )
        session.commit()
        current = perceived.current_graph_assignment
        assert current is not None
        assert current.source == GraphSource.CORRECTION

        def select_ids(source: GraphSource) -> set[Any]:
            stmt = query.stationary_points(graph_source=source)
            return {p.id for p in session.exec(stmt)}

        assert select_ids(GraphSource.PERCEIVED) == {perceived.id}
        assert select_ids(GraphSource.CORRECTION) == {perceived.id, caller.id}
        assert select_ids(GraphSource.CALLER) == set()


def test_graph_assignments_by_check_and_correction(database: Database) -> None:
    """Assignments are selected by check result, by being corrected, and by source."""
    gra = protomol.examples.species()
    epimer = protomol.embed(protomol.from_smiles("C[C@H](O)/C=C/C"))
    with database.session() as session:
        assignments = {}
        for name, shift in (("corrected", 0.0), ("forced", 0.1)):
            geo = epimer.model_copy(update={"coordinates": epimer.coordinates + shift})
            point = StationaryPointRow(
                geometry=GeometryRow(**geo.model_dump()),
                calculation=CalculationRow(
                    model=ModelRow.get_or_create(session, HF), calc_type="opt"
                ),
            )
            assignments[name] = GraphAssignmentRow(
                stationary=point, graph=gra, is_forced=name == "forced"
            )
            session.add(assignments[name])
        session.commit()

        def select_ids(**kwargs: Any) -> set[Any]:  # noqa: ANN401
            return {a.id for a in session.exec(query.graph_assignments(**kwargs))}

        corrected, forced = assignments["corrected"], assignments["forced"]
        assert select_ids(check=GraphCheck.INCONSISTENT) == {corrected.id, forced.id}
        # A forced assignment is corrected too, but its correction isn't current
        assert select_ids(is_corrected=True) == {corrected.id, forced.id}
        corrections = {
            a.corrects_id: a
            for a in session.exec(
                query.graph_assignments(source=GraphSource.CORRECTION)
            )
        }
        assert set(corrections) == {corrected.id, forced.id}
        assert select_ids(check=GraphCheck.CONSISTENT) == {corrections[corrected.id].id}
        assert select_ids(is_corrected=False) == {a.id for a in corrections.values()}


def test_stationary_points_model_is_of_the_finding_calculation(
    database: Database,
) -> None:
    """An energy from another model doesn't make it the point's model."""
    with database.session() as session:
        point = _add_point(session, model=HF)
        calc = CalculationRow(model=ModelRow(**MP2.model_dump()), calc_type="energy")
        energy = PropertyValueRow(
            geometry=point.geometry,
            calculation=calc,
            property_kind_name="energy",
            value=-1.0,
        )
        session.add(energy)
        session.commit()

        assert session.exec(query.stationary_points(model=MP2)).all() == []
        values = query.property_values("energy", geometry=point.geometry, model=MP2)
        assert session.exec(values).all() == [energy]


def test_calculations_by_input_geometry(database: Database) -> None:
    """An unsaved geometry finds the calculations that started from it, not others."""
    with database.session() as session:
        calc = _add_point(session).calculation
        other = _add_point(session, shift=0.1).calculation
        water = GeometryRow.get_or_create(session, WATER)
        other.geometry_links.append(
            CalculationGeometryLink(geometry=water, role=Role.OUTPUT)
        )
        session.commit()

        stmt = query.calculations(geometry=WATER, model=HF, calc_type="opt")
        assert session.exec(stmt).all() == [calc]
        stmt = query.calculations(geometry=WATER, calc_type="goat")
        assert session.exec(stmt).all() == []


def test_model_ignores_program_version(database: Database) -> None:
    """Versions of a program match one model, whether the model is stored or not."""
    old, new = (HF.model_copy(update={"program_version": v}) for v in ("6", "7"))
    with database.session() as session:
        calcs = [
            _add_point(session, shift=0.0, model=old).calculation,
            _add_point(session, shift=0.1, model=new).calculation,
        ]
        _add_point(session, shift=0.2, model=MP2)
        session.commit()

        ids = {calc.id for calc in calcs}
        assert calcs[0].model_id != calcs[1].model_id
        for model in (HF, calcs[0].model):
            found = session.exec(query.calculations(model=model)).all()
            assert {calc.id for calc in found} == ids


def test_model_without_hash_matches_itself(database: Database) -> None:
    """A stored model without an exact hash matches only itself."""
    with database.session() as session:
        a = _add_point(session, model=HF).calculation
        b = _add_point(
            session, shift=0.1, model=HF.model_copy(update={"program_version": "7"})
        ).calculation
        session.commit()
        a.model.hash_links.clear()
        session.commit()

        assert session.exec(query.calculations(model=a.model)).all() == [a]
        assert session.exec(query.calculations(model=b.model)).all() == [b]


def test_property_values_filters(database: Database) -> None:
    """Values are selected by kind and by one or several geometries."""
    with database.session() as session:
        points = [_add_point(session, shift=0.1 * i) for i in range(3)]
        for point in points:
            for kind, value in (("energy", -1.0), ("gradient", np.zeros(9))):
                session.add(
                    PropertyValueRow(
                        geometry=point.geometry,
                        calculation=point.calculation,
                        property_kind_name=kind,
                        value=value,
                    )
                )
        session.commit()
        geos = [point.geometry for point in points[:2]]

        def select_keys(stmt: SelectOfScalar[PropertyValueRow]) -> set[object]:
            rows = session.exec(stmt)
            return {(row.geometry_id, row.property_kind_name) for row in rows}

        assert select_keys(query.property_values("energy", geometry=geos)) == {
            (geo.id, "energy") for geo in geos
        }
        assert select_keys(query.property_values(geometry=WATER)) == {
            (geos[0].id, "energy"),
            (geos[0].id, "gradient"),
        }
        assert select_keys(query.property_values(geometry=[])) == set()


def test_steps_in_any_stage(database: Database) -> None:
    """A step is selected once through any of its stages, even by pseudo points."""
    with database.session() as session:
        reactant = _add_point(session, is_pseudo=True)
        product = _add_point(session, shift=0.1)
        ts = _add_point(session, shift=0.2, order=1)
        spectator = _add_point(session, shift=0.3)
        step = StepRow(
            stage1=StageRow.from_points([reactant]),
            stage2=StageRow.from_points([product]),
            stage_ts=StageRow.from_points([ts], is_ts=True),
        )
        # In a stage, but not in a step
        session.add_all([step, StageRow.from_points([spectator])])
        session.commit()

        for point in (reactant, product, ts):
            assert session.exec(query.steps(point=point)).all() == [step]
        assert session.exec(query.steps(point=spectator)).all() == []
        stmt = query.steps(identity=(hill_formula, "H2O"))
        assert session.exec(stmt).all() == [step]

        reacting = session.exec(query.stationary_points(has_steps=True)).all()
        assert {p.id for p in reacting} == {product.id, ts.id}
        stmt = query.stationary_points(has_steps=False)
        assert session.exec(stmt).all() == [spectator]


def test_identities_of_matching_points(database: Database) -> None:
    """Identities are listed once, and only if a matching point has them."""
    with database.session() as session:
        for shift in (0.0, 0.1):
            _add_point(session, shift=shift)
        geo = GeometryRow(symbols=["He"], coordinates=[[0, 0, 0]])
        calc = CalculationRow(model=ModelRow(**MP2.model_dump()), calc_type="opt")
        session.add(StationaryPointRow(geometry=geo, calculation=calc, is_pseudo=True))
        session.commit()

        def select_values(**filters: Any) -> list[str]:  # noqa: ANN401
            rows = session.exec(query.identities(hill_formula, **filters))
            return sorted(row.value for row in rows)

        assert select_values(order=0) == ["H2O"]
        assert select_values(order=1) == []
        assert select_values(include_pseudo=True) == ["H2O", "He"]


@pytest.fixture
def model_database(tmp_path: Path) -> Generator[Database]:
    """Database with two b3lyp/6-31g* models that differ in keywords, and an HF one."""
    with Database(tmp_path / "models.db") as db:
        with db.session() as session:
            session.add_all(
                [
                    ModelRow(
                        program="orca",
                        method="B3LYP",
                        basis="6-31G*",
                        keywords={"TightSCF": True},
                    ),
                    ModelRow(program="psi4", method="b3lyp", basis="6-31g*"),
                    ModelRow(program="psi4", method="hf", basis="sto-3g"),
                ]
            )
            session.commit()
        yield db


@pytest.mark.parametrize("algorithm", [minimal_hash, "minimal@1"])
def test_model_by_hash(
    model_database: Database, algorithm: ModelHashAlgorithm | str
) -> None:
    """Models sharing a minimal@1 value are all selected, by algorithm or name."""
    with model_database.session() as session:
        stmt = query.model_by_hash(algorithm, "b3lyp/6-31g*")
        models = session.exec(stmt).all()

        assert sorted(m.program for m in models) == ["orca", "psi4"]


def test_model_by_hash_from_model(model_database: Database) -> None:
    """A hash computed from an in-memory model finds the stored models."""
    value = minimal_hash.hash(Model(program="orca", method="B3LYP", basis="6-31G*"))
    with model_database.session() as session:
        stmt = query.model_by_hash(minimal_hash, value)

        assert len(session.exec(stmt).all()) == 2


def test_model_by_hash_row(model_database: Database) -> None:
    """Models can be selected by `ModelHashAlgorithmRow`."""
    with model_database.session() as session:
        alg = session.get(ModelHashAlgorithmRow, "minimal@1")
        assert alg is not None
        stmt = query.model_by_hash(alg, "hf/sto-3g")

        assert [m.program for m in session.exec(stmt).all()] == ["psi4"]


def test_model_by_hash_no_match(model_database: Database) -> None:
    """Unknown hash values, and the wrong algorithm, select nothing."""
    with model_database.session() as session:
        assert session.exec(query.model_by_hash("minimal@1", "mp2/cc-pvdz")).all() == []
        assert session.exec(query.model_by_hash("exact@1", "b3lyp/6-31g*")).all() == []
