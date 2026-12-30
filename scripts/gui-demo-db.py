#!/usr/bin/env python
"""Write a demo database for the GUI: `pixi run gui-demo-db demo.db`.

THE ENERGIES AND HESSIANS ARE INVENTED, and the structures are rough guesses: no
quantum chemistry was run. The program is stored as "invented", so every level of
theory says so.

Each step is a case that the GUI must handle (`STEPS` names them).
"""

import sys
from pathlib import Path

import autogeom
import numpy as np
import protomol
from autogeom import Geometry
from autogeom.vib import PESPoint, vibrational_analysis

from autostorage import (
    AutostorageSession,
    CalculationRow,
    Database,
    GeometryRow,
    GraphAssignmentRow,
    ModelRow,
    PropertyValueRow,
    StageRow,
    StationaryPointRow,
    StepRow,
    ValidationRow,
)

STEPS = {
    "plain": "HCN to HNC, with an IRC validation and a TS graph that connects them",
    "perceived": "The same sides, but the TS graph was only read from the geometry",
    "mismatch": "The same TS graph between two structures of HCN: it must not fit",
    "barrierless": "2 OH to H2O2: a repeated point (A + A), and no TS",
    "shared": "2 OH to H2O + O: shares the stage 2 OH with the barrierless step",
    "exchange": "H + H2 to itself: one stage on both sides, so the TS fits either way",
}

NOTE = {"note": "Invented values, for GUI development only"}
ENERGIES = {
    "C#N": -93.36,
    "[C-]#[NH+]": -93.34,
    "[OH]": -75.69,
    "OO": -151.46,
    "O": -76.32,
    "[O]": -75.03,
    "[H]": -0.50,
    "[H][H]": -1.17,
}


def write_demo(path: Path) -> dict[str, str]:
    """Write the database to a new file at `path`, and return each step's ID by case."""
    with Database(path) as db, db.session() as session:
        model = ModelRow(program="invented", method="B3LYP", basis="def2-SVP")
        points = {
            smiles: add_point(session, model, autogeom.from_smiles(smiles), energy)
            for smiles, energy in ENERGIES.items()
        }
        hcn, hnc = points["C#N"], points["[C-]#[NH+]"]
        stretched = add_point(session, model, scaled(hcn.geometry, 1.01), -93.35)

        # The H moves from C (atom 0) to N (atom 1)
        saddle = Geometry(
            symbols=["C", "N", "H"],
            coordinates=[[0, 0, 0], [1.18, 0, 0], [0.35, 1.13, 0]],
            charge=0,
            spin=0,
        )
        shift = protomol.ReactionGraph(
            symbols=("C", "N", "H"),
            bonds=((0, 1), (0, 2), (1, 2)),
            breaking=((0, 2),),
            forming=((1, 2),),
            spin=0,
        )
        hcn_ts = add_point(session, model, saddle, -93.28, shift)
        bare_ts = add_point(session, model, scaled(saddle, 1.01), -93.27, order=1)

        # Atom 1, an H, moves from atom 0 to atom 2 in both of these
        abstraction = Geometry(
            symbols=["O", "H", "O", "H"],
            coordinates=[[-1.15, 0, 0], [0.02, 0.25, 0], [1.15, 0, 0], [1.4, -0.93, 0]],
            charge=0,
            spin=2,
        )
        abstraction_graph = protomol.ReactionGraph(
            symbols=("O", "H", "O", "H"),
            bonds=((0, 1), (1, 2), (2, 3)),
            breaking=((0, 1),),
            forming=((1, 2),),
            spin=2,
        )
        exchange = Geometry(
            symbols=["H", "H", "H"],
            coordinates=[[-0.93, 0, 0], [0, 0, 0], [0.93, 0, 0]],
            charge=0,
            spin=1,
        )
        exchange_graph = protomol.ReactionGraph(
            symbols=("H", "H", "H"),
            bonds=((0, 1), (1, 2)),
            breaking=((0, 1),),
            forming=((1, 2),),
            spin=1,
        )
        oh_ts = add_point(session, model, abstraction, -151.35, abstraction_graph)
        h3_ts = add_point(session, model, exchange, -1.65, exchange_graph)

        hydroxyls = [points["[OH]"]] * 2
        hydrogens = [points["[H]"], points["[H][H]"]]
        steps = {
            "plain": add_step(session, [hcn], [hnc], hcn_ts),
            "perceived": add_step(session, [hcn], [hnc], bare_ts),
            "mismatch": add_step(session, [hcn], [stretched], hcn_ts),
            "barrierless": add_step(session, hydroxyls, [points["OO"]], None),
            "shared": add_step(session, hydroxyls, [points["O"], points["[O]"]], oh_ts),
            "exchange": add_step(session, hydrogens, hydrogens, h3_ts),
        }
        irc = CalculationRow(model=model, calc_type="irc", output_provenance=NOTE)
        session.add(ValidationRow(calculation=irc, step=steps["plain"], method="irc"))
        session.commit()
        return {case: str(step.id) for case, step in steps.items()}


def add_point(  # noqa: PLR0913
    session: AutostorageSession,
    model: ModelRow,
    geo: Geometry,
    energy: float,
    graph: protomol.ReactionGraph | None = None,
    *,
    order: int | None = None,
) -> StationaryPointRow:
    """Add a point found by an invented optimization; one with a `graph` is a saddle."""
    order = int(graph is not None) if order is None else order
    row = GeometryRow(**geo.model_dump(include=set(Geometry.model_fields)))
    calculation = CalculationRow(model=model, calc_type="opt", output_provenance=NOTE)
    point = StationaryPointRow(geometry=row, calculation=calculation, order=order)
    session.add(point)
    if graph is not None:
        session.add(GraphAssignmentRow(stationary=point, graph=graph))
    values = {"energy": energy}
    if geo.atom_count > 1:
        values["hessian"] = invented_hessian(geo, order)
    session.add_all(
        PropertyValueRow(
            geometry=row, calculation=calculation, property_kind_name=kind, value=value
        )
        for kind, value in values.items()
    )
    return point


def add_step(
    session: AutostorageSession,
    side1: list[StationaryPointRow],
    side2: list[StationaryPointRow],
    ts: StationaryPointRow | None,
) -> StepRow:
    """Add a step between two sides, sharing the stages that are already stored."""
    session.flush()  # stages are shared by their points' IDs
    step = StepRow(
        stage1=StageRow.get_or_create(session, side1),
        stage2=StageRow.get_or_create(session, side2),
        stage_ts=ts and StageRow.get_or_create(session, [ts], is_ts=True),
        is_barrierless=ts is None,
    )
    session.add(step)
    return step


def invented_hessian(geo: Geometry, order: int) -> np.ndarray:
    """Return a Hessian with `order` (0 or 1) negative eigenvalues."""
    hessian = 0.3 * np.eye(3 * geo.atom_count)
    if order == 1:
        vib = vibrational_analysis(PESPoint(geometry=geo, hessian=hessian))
        mode = vib.modes[0].ravel()
        hessian -= 2.0 * np.outer(mode, mode)
    return hessian


def scaled(geo: Geometry, factor: float) -> Geometry:
    """Return a slightly larger structure, as another search might give."""
    return Geometry(
        symbols=geo.symbols,
        coordinates=np.asarray(geo.coordinates) * factor,
        charge=geo.charge,
        spin=geo.spin,
    )


if __name__ == "__main__":
    if len(sys.argv) != 2:  # noqa: PLR2004
        sys.exit("Usage: pixi run gui-demo-db PATH")
    target = Path(sys.argv[1])
    if target.exists():
        sys.exit(f"{target} already exists: choose another path, or delete it first")
    write_demo(target)
    print(f"Wrote {target}")  # noqa: T201
