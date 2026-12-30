"""What the search results show of stationary points and steps.

A `Structure` is a stationary point with everything its card needs, and a `Reaction` a
step. Both are built once per database, so searching never goes back to the records.
"""

import math
import re
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import autogeom

from .database import Record
from .labels import Labels, identities_by_point, short_identity, to_geometry

Data = Mapping[str, Sequence[Record]]

MIXED_LEVELS = "Mixed levels"
NO_REACTION = "Not in a reaction"
IN_REACTION = "In a reaction"


@dataclass(frozen=True)
class Energy:
    """A stored electronic energy, in Hartree.

    Attributes:
        value: The energy.
        model_key: Tells apart models whose energies can't be compared.
        calculation_id: The calculation that gave it.
    """

    value: float
    model_key: str
    calculation_id: Any


@dataclass(frozen=True)
class Structure:
    """A stationary point as its card shows it.

    Attributes:
        id: The point's ID.
        formula: Its formula in Hill order, without the charge.
        identities: Its identity values, by algorithm.
        geometry: Its geometry record, or `None` if that is missing or invalid.
        level: The level of theory it was found at (method/basis).
        program: The program that found it, without the version.
        program_version: That program's version, if stored.
        model_key: The model that found it, comparable with `Energy.model_key`.
        energies: Every electronic energy stored for exactly this geometry.
        reaction_ids: The steps it takes part in.
    """

    id: Any
    formula: str
    identities: Mapping[str, str]
    geometry: Record | None
    atom_count: int
    charge: int
    spin: int
    order: int
    is_validated: bool
    is_pseudo: bool
    level: str
    method: str
    basis: str
    program: str
    program_version: str | None
    calc_type: str
    calculation_id: Any
    model_key: str
    energies: tuple[Energy, ...] = ()
    reaction_ids: tuple[Any, ...] = ()

    @property
    def kind(self) -> str:
        """Whether it is a minimum or a saddle point."""
        return "Minimum" if self.order == 0 else "Saddle point"

    @property
    def multiplicity(self) -> int:
        """Spin multiplicity: `spin` is the number of unpaired electrons."""
        return self.spin + 1

    @property
    def energy_text(self) -> str:
        """The energy at the level that found it. Never one from another level."""
        own = [e for e in self.energies if e.model_key == self.model_key]
        found = [e for e in own if e.calculation_id == self.calculation_id]
        values = [energy.value for energy in found or own]
        if not values:
            return "No energy at this level"
        if any(not math.isclose(v, values[0], abs_tol=1e-8) for v in values):
            return "Several different energies at this level"
        return f"{values[0]:.6f} Hartree"

    @property
    def energy_count_text(self) -> str:
        """How many energies are stored, at any level."""
        count = len(self.energies)
        return f"{count} available {'energy' if count == 1 else 'energies'}"

    def identity(self, name: str) -> str | None:
        """Return the identity of an algorithm, given without its version."""
        return next(
            (v for key, v in self.identities.items() if key.split("@")[0] == name), None
        )

    def identity_text(self, algorithm: str) -> str | None:
        """Return the identity of an algorithm, shortened for a title."""
        value = self.identities.get(algorithm)
        return None if value is None else short_identity(value)


Side = tuple[tuple[int, Structure], ...]
"""One side of a reaction: how many of each structure."""


@dataclass(frozen=True)
class Reaction:
    """A step as its card shows it. The order of its sides carries no direction.

    Attributes:
        id: The step's ID.
        record: The step's record.
        sides: Both sides.
        ts: The transition state's point, or `None` for a barrierless step.
        level: The level that found the transition state, or else the sides.
        validations: The method of each validation.
    """

    id: Any
    record: Record = field(repr=False)
    sides: tuple[Side, Side]
    ts: Structure | None
    level: str
    validations: tuple[str, ...]

    @property
    def structures(self) -> list[Structure]:
        """Every structure that takes part, the transition state included."""
        points = [structure for side in self.sides for _, structure in side]
        return points if self.ts is None else [*points, self.ts]

    def text(self, name: Callable[[Structure], str]) -> str:
        """Return the reaction with each structure called by `name`.

        A step only says that its sides are connected, so the arrow has no direction.
        """
        sides = (
            " + ".join(
                f"{count} {name(point)}" if count > 1 else name(point)
                for count, point in side
            )
            for side in self.sides
        )
        return " ⇌ ".join(side or "(empty)" for side in sides)


def build_structures(data: Data) -> dict[Any, Structure]:
    """Return every stationary point as a structure, by ID."""
    geometries = {r["id"]: r for r in data.get("geometry", [])}
    calculations = {r["id"]: r for r in data.get("calculation", [])}
    models = {r["id"]: r for r in data.get("model", [])}
    model_keys = _model_keys(data)
    identities = identities_by_point(data)
    energies = _energies(data, calculations, model_keys)
    reaction_ids = _reaction_ids(data)

    structures = {}
    for point in data.get("stationary_point", []):
        geometry = geometries.get(point["geometry_id"])
        formula = "?"
        if geometry is not None:
            try:
                formula = autogeom.formula(to_geometry(geometry))
            except Exception:  # noqa: BLE001  (one bad record must not hide the others)
                geometry = None
        calculation = calculations.get(point["calculation_id"], {})
        model = models.get(calculation.get("model_id"), {})
        method, basis = model.get("method") or "", model.get("basis") or ""
        structures[point["id"]] = Structure(
            id=point["id"],
            formula=formula,
            identities=identities[point["id"]],
            geometry=geometry,
            atom_count=0 if geometry is None else len(geometry["symbols"]),
            charge=0 if geometry is None else geometry["charge"],
            spin=0 if geometry is None else geometry["spin"],
            order=point["order"],
            is_validated=bool(point["is_validated"]),
            is_pseudo=bool(point["is_pseudo"]),
            level="/".join(filter(None, [method, basis])) or "Unknown level",
            method=method,
            basis=basis,
            program=model.get("program") or "Unknown program",
            program_version=model.get("program_version"),
            calc_type=calculation.get("calc_type") or "unknown calculation",
            calculation_id=point["calculation_id"],
            model_key=model_keys.get(calculation.get("model_id"), ""),
            energies=tuple(energies[point["geometry_id"]]),
            reaction_ids=tuple(reaction_ids[point["id"]]),
        )
    return structures


def build_reactions(
    data: Data, structures: Mapping[Any, Structure], labels: Labels
) -> dict[Any, Reaction]:
    """Return every step as a reaction, by ID. Its sides are in order of label."""
    stages: defaultdict[Any, list[tuple[int, Structure]]] = defaultdict(list)
    for link in data.get("stage_stationary_link", []):
        structure = structures.get(link["stationary_id"])
        if structure is not None:
            stages[link["stage_id"]].append((link["count"], structure))
    for stage in stages.values():
        stage.sort(key=lambda term: (formula_key(term[1].formula), str(term[1].id)))

    methods = {r["id"]: r["method"] for r in data.get("validation", [])}
    validations: defaultdict[Any, list[str]] = defaultdict(list)
    for link in data.get("step_validation_link", []):
        if link["validation_id"] in methods:
            validations[link["step_id"]].append(methods[link["validation_id"]])

    stage_labels = labels.get("stage", {})
    reactions = {}
    for step in data.get("step", []):
        first, second = sorted(
            (step["stage_id1"], step["stage_id2"]),
            key=lambda key: (stage_labels.get(key, ""), str(key)),
        )
        sides = (tuple(stages[first]), tuple(stages[second]))
        ts = next((point for _, point in stages[step["stage_id_ts"]]), None)
        levels = {point.level for side in sides for _, point in side}
        if ts is not None:
            levels = {ts.level}
        reactions[step["id"]] = Reaction(
            id=step["id"],
            record=step,
            sides=sides,
            ts=ts,
            level=levels.pop() if len(levels) == 1 else MIXED_LEVELS,
            validations=tuple(validations[step["id"]]),
        )
    return reactions


def formula_key(formula: str) -> tuple[tuple[str, int], ...]:
    """Return a sort key that puts C2H6 before C10H22.

    >>> sorted(["C10H22", "C2H6", "CH4"], key=formula_key)
    ['CH4', 'C2H6', 'C10H22']
    """
    return tuple(
        (symbol, int(count or 1))
        for symbol, count in re.findall(r"([A-Z][a-z]?)(\d*)", formula)
    )


def _model_keys(data: Data) -> dict[Any, str]:
    """Return each model's exact hash, or its ID if it has none."""
    hashes = {
        r["id"]: r["value"]
        for r in data.get("model_hash", [])
        if r["algorithm_name"].split("@")[0] == "exact"
    }
    keys = {r["id"]: str(r["id"]) for r in data.get("model", [])}
    for link in data.get("model_hash_link", []):
        if link["hash_id"] in hashes:
            keys[link["model_id"]] = hashes[link["hash_id"]]
    return keys


def _energies(
    data: Data, calculations: Mapping[Any, Record], model_keys: Mapping[Any, str]
) -> defaultdict[Any, list[Energy]]:
    """Return the electronic energies stored for each geometry, by its ID."""
    energies: defaultdict[Any, list[Energy]] = defaultdict(list)
    for record in data.get("property_value", []):
        if record["property_kind_name"] != "energy" or record["value"] is None:
            continue
        calculation = calculations.get(record["calculation_id"], {})
        energies[record["geometry_id"]].append(
            Energy(
                value=float(record["value"].item()),
                model_key=model_keys.get(calculation.get("model_id"), "unknown"),
                calculation_id=record["calculation_id"],
            )
        )
    return energies


def _reaction_ids(data: Data) -> defaultdict[Any, list[Any]]:
    """Return the steps that each point takes part in, by point ID."""
    points: defaultdict[Any, list[Any]] = defaultdict(list)
    for link in data.get("stage_stationary_link", []):
        points[link["stage_id"]].append(link["stationary_id"])
    reaction_ids: defaultdict[Any, list[Any]] = defaultdict(list)
    for step in data.get("step", []):
        stages = {step["stage_id1"], step["stage_id2"], step["stage_id_ts"]}
        for point_id in {p for stage in stages for p in points.get(stage, [])}:
            reaction_ids[point_id].append(step["id"])
    return reaction_ids
