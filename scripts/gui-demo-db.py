#!/usr/bin/env python
"""Write a demo database for the GUI: `pixi run gui-demo-db demo.db`.

With `--large`, add about 750 structures and 300 reactions, to try the search, filters
and paging on (it takes under a minute).

THE ENERGIES AND HESSIANS ARE INVENTED, and the structures are rough guesses: no
quantum chemistry was run. Every program is stored as "invented" or "invented-...".

Each step is a case that the GUI must handle (`STEPS` names them).
"""

import argparse
import logging
import random
import sys
import warnings
from collections.abc import Iterator
from pathlib import Path

import autogeom
import numpy as np
import protomol
from autogeom import Geometry
from autogeom.vib import PESPoint, vibrational_analysis
from rdkit import Chem, RDLogger
from rdkit.Chem import AllChem
from scipy.spatial.transform import Rotation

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

# Program, method and basis. One level occurs with two programs, and one has no basis
LEVELS = [
    ("invented-orca", "wB97X-D3", "def2-TZVP"),
    ("invented-orca", "B3LYP", "def2-SVP"),
    ("invented-psi4", "B3LYP", "def2-SVP"),
    ("invented-psi4", "HF", "cc-pVDZ"),
    ("invented-xtb", "GFN2-xTB", None),
]
SINGLE_POINT = ("invented-orca", "DLPNO-CCSD(T)", "cc-pVTZ")
MOLECULES = """
    C CC CCC CCCC CC(C)C CCCCC CC(C)CC CC(C)(C)C C1CC1 C1CCC1 C1CCCC1 C1CCCCC1
    C=C CC=C C/C=C/C C/C=C\\C C=CC=C C#C CC#C c1ccccc1 Cc1ccccc1
    CO CCO CCCO CC(C)O CC[C@H](C)O CC[C@@H](C)O OCCO COC CCOC C1CO1 C1CCOC1
    C=O CC=O CCC=O CC(C)=O OC=O CC(=O)O COC=O
    CN CCN CNC NCCO CC#N NC=O C[C@H](N)C(=O)O C[C@@H](N)C(=O)O
    CF CCl CCCl C[C@H](O)F C[C@@H](O)F ClCCCl CS CCS CSC OO COO CCOO
""".split()  # noqa: SIM905
IONS = ["[NH4+]", "[OH3+]", "C[NH3+]", "[OH-]", "C[O-]", "CC(=O)[O-]"]
# Each radical that abstracts an H: its attacking atom, and what it becomes
ABSTRACTORS = {
    "[OH]": (0, "O"),
    "[H]": (0, "[H][H]"),
    "[NH2]": (0, "N"),
    "O[O]": (1, "OO"),
}
RECOMBINATIONS = {
    "CC": ("[CH3]", "[CH3]"),
    "CO": ("[CH3]", "[OH]"),
    "CN": ("[CH3]", "[NH2]"),
    "COO": ("[CH3]", "O[O]"),
    "CCO": ("C[CH2]", "[OH]"),
    "CCC": ("C[CH2]", "[CH3]"),
    "CCCC": ("C[CH2]", "C[CH2]"),
    "CCOO": ("C[CH2]", "O[O]"),
}
MAX_CONFORMERS = 5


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


def add_large(path: Path) -> None:
    """Add many molecules, at several levels of theory, and reactions between them."""
    rng = random.Random(0)  # noqa: S311  (the same database every time)
    with Database(path) as db, db.session() as session:
        single = invented_model(*SINGLE_POINT)
        best = {}  # the lowest conformer, by level and SMILES
        for i, level in enumerate(LEVELS):
            model = invented_model(*level)
            molecules = rng.sample(MOLECULES, 40) if i else MOLECULES
            needed = {s for a, (_, b) in ABSTRACTORS.items() for s in (a, b)}
            needed |= {s for pair in RECOMBINATIONS.values() for s in pair}
            for smiles in dict.fromkeys([*molecules, *IONS, *sorted(needed)]):
                for n, (geo, energy) in enumerate(conformers(smiles)):
                    if n and rng.random() < 0.3 * bool(i):
                        continue
                    point = add_point(
                        session,
                        model,
                        scaled(geo, 1 + 0.002 * (i + 1)),
                        None if rng.random() < 0.06 else energy - 0.01 * i,  # noqa: PLR2004
                        is_validated=rng.random() < 0.8,  # noqa: PLR2004
                    )
                    best.setdefault((i, smiles), point)
                    if i < 2 and n == 0 and rng.random() < 0.6:  # noqa: PLR2004
                        add_energy(session, point, single, energy - 0.2)
            for smiles in rng.sample(molecules, 5):  # as from a constrained search
                geo, energy = next(conformers(smiles))
                add_point(
                    session,
                    model,
                    scaled(geo, 1.03 + 0.002 * i),
                    energy + 0.02,
                    is_pseudo=True,
                )
            if i < 3:  # noqa: PLR2004
                add_abstractions(session, model, i, best, rng)
            for product, radicals in RECOMBINATIONS.items():
                if (i, product) in best:
                    sides = [best[i, s] for s in radicals], [best[i, product]]
                    add_step(session, *sides, None)
            session.commit()

        # The two sides needn't be at one level of theory
        hydroxyls = [best[1, "[OH]"]] * 2
        add_step(session, hydroxyls, [best[0, "OO"]], None)
        session.commit()


def add_abstractions(
    session: AutostorageSession,
    model: ModelRow,
    level: int,
    best: dict[tuple[int, str], StationaryPointRow],
    rng: random.Random,
) -> None:
    """Add reactions that take an H from each kind of carbon of some molecules."""
    for smiles in [s for s in MOLECULES if (level, s) in best and len(s) < 6]:  # noqa: PLR2004
        geo = next(conformers(smiles))[0]
        for carbon, hydrogen, radical in abstraction_sites(smiles):
            if (level, radical) not in best:
                radical_geo, energy = next(conformers(radical))
                radical_geo = scaled(radical_geo, 1 + 0.002 * (level + 1))
                best[level, radical] = add_point(session, model, radical_geo, energy)
            for abstractor, (attacker, product) in ABSTRACTORS.items():
                if rng.random() < 0.5:  # noqa: PLR2004
                    continue
                ts_geo, graph = abstraction_ts(
                    geo, (carbon, hydrogen), autogeom.from_smiles(abstractor), attacker
                )
                has_graph = rng.random() < 0.85  # noqa: PLR2004
                ts = add_point(
                    session,
                    model,
                    scaled(ts_geo, 1 + 0.002 * level),
                    invented_energy(ts_geo) + rng.uniform(0.01, 0.04),
                    graph if has_graph else None,
                    order=1,
                    calc_type="opt-ts",
                )
                step = add_step(
                    session,
                    [best[level, smiles], best[level, abstractor]],
                    [best[level, radical], best[level, product]],
                    ts,
                )
                if has_graph and rng.random() < 0.6:  # noqa: PLR2004
                    irc = CalculationRow(
                        model=model, calc_type="irc", output_provenance=NOTE
                    )
                    session.add(ValidationRow(calculation=irc, step=step, method="irc"))


def conformers(smiles: str) -> Iterator[tuple[Geometry, float]]:
    """Yield a molecule's conformers from RDKit with invented energies, lowest first."""
    first = autogeom.from_smiles(smiles)
    mol = Chem.AddHs(Chem.MolFromSmiles(smiles))
    ids = list(
        AllChem.EmbedMultipleConfs(
            mol, MAX_CONFORMERS, randomSeed=1, pruneRmsThresh=0.4
        )
    )
    if len(ids) < 2 or not AllChem.MMFFHasAllMoleculeParams(mol):  # noqa: PLR2004
        yield first, invented_energy(first)
        return
    energies = [energy for _, energy in AllChem.MMFFOptimizeMoleculeConfs(mol)]
    for energy, i in sorted(zip(energies, ids, strict=True)):
        geo = Geometry(
            symbols=[atom.GetSymbol() for atom in mol.GetAtoms()],
            coordinates=mol.GetConformer(i).GetPositions(),
            charge=first.charge,
            spin=first.spin,
        )
        yield geo, invented_energy(geo) + (energy - min(energies)) / 627.5


def abstraction_sites(smiles: str) -> list[tuple[int, int, str]]:
    """Return a C, one of its H atoms and the radical left, for each kind of C-H."""
    mol = Chem.AddHs(Chem.MolFromSmiles(smiles))
    ranks = Chem.CanonicalRankAtoms(mol, breakTies=False)
    sites = {}
    for atom in mol.GetAtoms():
        hydrogens = [a.GetIdx() for a in atom.GetNeighbors() if a.GetSymbol() == "H"]
        if atom.GetSymbol() == "C" and hydrogens and ranks[atom.GetIdx()] not in sites:
            radical = Chem.RWMol(mol)
            radical.GetAtomWithIdx(atom.GetIdx()).SetNumRadicalElectrons(1)
            radical.RemoveAtom(hydrogens[0])
            name = Chem.MolToSmiles(Chem.RemoveHs(radical))
            sites[ranks[atom.GetIdx()]] = (atom.GetIdx(), hydrogens[0], name)
    return list(sites.values())


def abstraction_ts(
    geo: Geometry, bond: tuple[int, int], radical: Geometry, attacker: int
) -> tuple[Geometry, protomol.ReactionGraph]:
    """Return a rough saddle point where `radical` takes the H of a C-H bond."""
    carbon, hydrogen = bond
    xyz = np.array(geo.coordinates)
    axis = xyz[hydrogen] - xyz[carbon]
    axis /= np.linalg.norm(axis)
    xyz[hydrogen] = xyz[carbon] + 1.25 * axis
    reach = 0.9 if radical.symbols[attacker] == "H" else 1.3
    others = np.array(radical.coordinates) - radical.coordinates[attacker]
    if len(others) > 1:  # turn the rest of the radical away, at an angle
        side = np.cross(axis, np.eye(3)[np.argmin(np.abs(axis))])
        away = 0.4 * axis + side / np.linalg.norm(side)
        turn, _ = Rotation.align_vectors([away], [others.sum(axis=0)])
        others = turn.apply(others)
    start = geo.atom_count
    molecule_bonds, radical_bonds = (
        [
            (int(i) + shift, int(j) + shift)
            for i, j in np.argwhere(np.triu(autogeom.adjacency_matrix(g)))
        ]
        for g, shift in ((geo, 0), (radical, start))
    )
    breaking, forming = tuple(sorted(bond)), (hydrogen, start + attacker)
    ts = Geometry(
        symbols=[*geo.symbols, *radical.symbols],
        coordinates=np.vstack([xyz, others + xyz[hydrogen] + reach * axis]),
        charge=0,
        spin=1,
    )
    graph = protomol.ReactionGraph(
        symbols=tuple(ts.symbols),
        bonds=(*molecule_bonds, *radical_bonds, forming),
        breaking=(breaking,),
        forming=(forming,),
        spin=1,
        # Said outright, since an unsaturated molecule could be a triplet too
        reactant_fragments=(
            protomol.Fragment(atoms=tuple(range(start)), charge=0, spin=0),
            protomol.Fragment(
                atoms=tuple(range(start, ts.atom_count)), charge=0, spin=1
            ),
        ),
        product_fragments=(
            protomol.Fragment(
                atoms=tuple(i for i in range(start) if i != hydrogen), charge=0, spin=1
            ),
            protomol.Fragment(
                atoms=(hydrogen, *range(start, ts.atom_count)), charge=0, spin=0
            ),
        ),
    )
    return ts, graph


def invented_model(program: str, method: str, basis: str | None) -> ModelRow:
    """Return a model of an invented program."""
    return ModelRow(program=program, program_version="0.0", method=method, basis=basis)


def invented_energy(geo: Geometry) -> float:
    """Return an energy of about the right size, in Hartree."""
    atoms = {"H": -0.6, "C": -38.0, "N": -54.7, "O": -75.2, "F": -99.8}
    atoms |= {"S": -398.2, "Cl": -460.2}
    return sum(atoms[symbol] for symbol in geo.symbols)


def add_energy(
    session: AutostorageSession,
    point: StationaryPointRow,
    model: ModelRow,
    energy: float,
) -> None:
    """Add an energy at another level of theory than the one that found the point."""
    calculation = CalculationRow(
        model=model, calc_type="energy", output_provenance=NOTE
    )
    session.add(
        PropertyValueRow(
            geometry=point.geometry,
            calculation=calculation,
            property_kind_name="energy",
            value=energy,
        )
    )


def add_point(  # noqa: PLR0913
    session: AutostorageSession,
    model: ModelRow,
    geo: Geometry,
    energy: float | None,
    graph: protomol.ReactionGraph | None = None,
    *,
    order: int | None = None,
    calc_type: str = "opt",
    is_validated: bool = True,
    is_pseudo: bool = False,
) -> StationaryPointRow:
    """Add a point found by an invented optimization; one with a `graph` is a saddle.

    A Hessian is what validates a point, so one that isn't validated has none.
    """
    order = int(graph is not None) if order is None else order
    # An atom has the same geometry at every level of theory, and it is stored once
    row = GeometryRow.get_or_create(session, geo)
    calculation = CalculationRow(
        model=model, calc_type=calc_type, output_provenance=NOTE
    )
    point = StationaryPointRow(
        geometry=row, calculation=calculation, order=order, is_pseudo=is_pseudo
    )
    session.add(point)
    if graph is not None:
        session.add(GraphAssignmentRow(stationary=point, graph=graph))
    values = {} if energy is None else {"energy": energy}
    if geo.atom_count > 1 and is_validated and not is_pseudo:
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
    parser = argparse.ArgumentParser(prog="pixi run gui-demo-db")
    parser.add_argument("path", type=Path, help="The new database file.")
    parser.add_argument(
        "--large",
        action="store_true",
        help="Add about 750 structures and 300 reactions.",
    )
    args = parser.parse_args()
    if args.path.exists():
        sys.exit(f"{args.path} already exists: choose another path, or delete it first")
    # Identities that an algorithm can't give are expected here
    warnings.simplefilter("ignore")
    logging.disable(logging.WARNING)
    RDLogger.DisableLog("rdApp.*")
    write_demo(args.path)
    if args.large:
        add_large(args.path)
    print(f"Wrote {args.path}")  # noqa: T201
