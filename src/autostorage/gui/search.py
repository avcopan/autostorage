"""Find structures and reactions: read the search text, filter, count and sort.

>>> read_term("OCC").inchi
'InChI=1S/C2H6O/c1-2-3/h3H,2H2,1H3'
>>> read_term("OH2").formula
'H2O'
"""

import math
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass

from autogeom import rd
from rdkit import rdBase

from .structures import (
    IN_REACTION,
    NO_REACTION,
    Reaction,
    Structure,
    formula_key,
)

type Facets[T] = Mapping[str, Callable[[T], str]]
"""Ways to filter results: each gives the option that a result falls under."""

STRUCTURE_FACETS: Facets[Structure] = {
    "kind": lambda s: s.kind,
    "level": lambda s: s.level,
    "program": lambda s: s.program,
    "validated": lambda s: "Validated" if s.is_validated else "Not validated",
    "reaction": lambda s: IN_REACTION if s.reaction_ids else NO_REACTION,
}
REACTION_FACETS: Facets[Reaction] = {
    "level": lambda r: r.level,
    "ts": lambda r: "Barrierless" if r.ts is None else "Has a transition state",
    "validation": lambda r: "Has a validation" if r.validations else "No validation",
}

# One or more elements with optional counts, then an optional charge of one
_FORMULA = re.compile(r"((?:[A-Z][a-z]?(?:[1-9]\d*)?)+)([+-]?)")
_ELEMENT = re.compile(r"([A-Z][a-z]?)(\d*)")
_ID_PREFIX = re.compile(r"[0-9a-f]{8}[0-9a-f-]*")
_SYMBOLS = frozenset(
    rd.Chem.GetPeriodicTable().GetElementSymbol(number) for number in range(1, 119)
)


@dataclass(frozen=True)
class Term:
    """One word of the search text, and everything it can mean.

    Attributes:
        text: The word.
        formula: The formula in Hill order, if it is one.
        charge: The charge written after the formula, if any.
        inchi: The InChI of the molecule, if it is a SMILES or an InChI.
        is_exact: Whether `inchi` says which stereoisomer is meant. If not, it has no
            stereo, and finds them all.
    """

    text: str
    formula: str | None = None
    charge: int | None = None
    inchi: str | None = None
    is_exact: bool = False

    @property
    def is_chemical(self) -> bool:
        """Whether it is a formula, a SMILES or an InChI."""
        return self.formula is not None or self.inchi is not None

    def matches(self, structure: Structure) -> bool:
        """Whether any meaning of the word fits the structure."""
        return (
            self._matches_formula(structure)
            or self._matches_inchi(structure)
            or self.matches_id(structure.id)
            or self.matches_name(structure)
        )

    def matches_id(self, key: object) -> bool:
        """Whether it is the start of an ID, of at least 8 characters."""
        text = self.text.lower()
        return bool(_ID_PREFIX.fullmatch(text)) and str(key).startswith(text)

    def matches_name(self, structure: Structure) -> bool:
        """Whether it names the method, basis, program or calculation type.

        Part of a name is enough, ignoring case. But a formula or a SMILES must be a
        whole word of it, in the same case: `CC` isn't a search for cc-pVTZ.
        """
        program = f"{structure.program} {structure.program_version or ''}".strip()
        names = [structure.level, program, structure.calc_type]
        if self.is_chemical:
            return any(self.text in re.split(r"[\s/-]+", name) for name in names)
        return any(self.text.casefold() in name.casefold() for name in names)

    def _matches_formula(self, structure: Structure) -> bool:
        return self.formula == structure.formula and (
            self.charge is None or self.charge == structure.charge
        )

    def _matches_inchi(self, structure: Structure) -> bool:
        algorithm = "rdkit_inchi" if self.is_exact else "rdkit_inchi_conn"
        return self.inchi is not None and self.inchi == structure.identity(algorithm)


def read_terms(text: str) -> list[Term]:
    """Read search text as words that must all match."""
    return [read_term(word) for word in text.split()]


def read_term(word: str) -> Term:
    """Read a word as every kind of search it can be.

    "CO" is the formula of carbon monoxide and the SMILES of methanol. Both are kept,
    since choosing one could hide a molecule that is in the database.
    """
    formula = charge = None
    match = _FORMULA.fullmatch(word)
    if match:
        formula = _hill_formula(match[1])
        charge = {"+": 1, "-": -1}.get(match[2])

    inchi, is_exact = None, False
    try:
        with rdBase.BlockLogs():
            is_inchi = word.startswith("InChI=")
            mol = rd.from_inchi(word) if is_inchi else rd.from_smiles(word)
            # A molecule has many SMILES, and the stored one can be any of them
            inchi, is_exact = _inchi(mol)
    except ValueError:
        pass  # not a molecule: it can still be a formula or a name
    return Term(word, formula, charge, inchi, is_exact)


def describe(term: Term, structures: Iterable[Structure]) -> str:
    """Return what a word was read as, e.g. `a formula or a SMILES`."""
    structures = list(structures)
    readings = []
    if term.formula is not None:
        readings.append("a formula")
    if term.inchi is not None:
        is_inchi = term.text.startswith("InChI=")
        readings.append("an InChI" if is_inchi else "a SMILES")
    if _ID_PREFIX.fullmatch(term.text.lower()):
        readings.append("an ID")
    if not readings or any(term.matches_name(s) for s in structures):
        readings.append("a name of a method, basis, program or calculation type")
    return " or ".join(readings)


def find_structures(
    structures: Iterable[Structure], terms: Collection[Term]
) -> list[Structure]:
    """Return the structures that every term matches."""
    return [s for s in structures if all(term.matches(s) for term in terms)]


def find_reactions(
    reactions: Iterable[Reaction], terms: Collection[Term]
) -> list[Reaction]:
    """Return the reactions with a structure that every term matches.

    It must be one structure: a search for a molecule and a method doesn't find a
    reaction where only another molecule was found with that method.
    """
    return [
        reaction
        for reaction in reactions
        if find_structures(reaction.structures, terms)
        or all(term.matches_id(reaction.id) for term in terms)
    ]


def narrow[T](
    items: Iterable[T], facets: Facets[T], chosen: Mapping[str, Collection[str]]
) -> list[T]:
    """Return the items under a chosen option of every facet that has one."""
    return [
        item
        for item in items
        if all(
            not chosen.get(name) or option(item) in chosen[name]
            for name, option in facets.items()
        )
    ]


def count_options[T](
    items: Collection[T], facets: Facets[T], chosen: Mapping[str, Collection[str]]
) -> dict[str, Counter[str]]:
    """Count the items under each option, given the choices for the *other* facets.

    So a count is what choosing that option would show. A chosen option is always
    listed, even with no items, or it couldn't be switched off.
    """
    counts = {}
    for name, option in facets.items():
        others = {key: value for key, value in chosen.items() if key != name}
        counts[name] = Counter(map(option, narrow(items, facets, others)))
        for value in chosen.get(name, ()):
            counts[name].setdefault(value, 0)
    return counts


def sort_structures(
    structures: Iterable[Structure], algorithm: str, order: str = "formula"
) -> list[Structure]:
    """Sort by formula, then identity, then energy within one level of theory.

    With `order` `"largest"` or `"smallest"`, the number of atoms comes first.
    """
    sign = {"largest": -1, "smallest": 1}.get(order, 0)

    def key(structure: Structure) -> tuple:
        identity = structure.identities.get(algorithm)
        own = [
            e.value for e in structure.energies if e.model_key == structure.model_key
        ]
        return (
            sign * structure.atom_count,
            formula_key(structure.formula),
            identity is None,
            identity or "",
            structure.level,
            structure.model_key,
            min(own, default=math.inf),
            str(structure.id),
        )

    return sorted(structures, key=key)


def _inchi(mol: rd.Mol) -> tuple[str, bool]:
    """Return the InChI to search for, and whether it is of one stereoisomer."""
    full = rd.inchi(mol)
    without_stereo = rd.inchi(mol, stereo=False)
    # "?" marks a stereocenter left open while another was given. No stored InChI has
    # one, so find every stereoisomer instead of nothing
    is_exact = full != without_stereo and "?" not in full
    return (full if is_exact else without_stereo), is_exact


def _hill_formula(text: str) -> str | None:
    """Return a formula in the Hill order of `autogeom.formula`, if it is one."""
    counts: Counter[str] = Counter()
    for symbol, number in _ELEMENT.findall(text):
        if symbol not in _SYMBOLS:
            return None
        counts[symbol] += int(number or 1)  # adds up, so that CH3OH is CH4O
    first = ["C", "H"] if "C" in counts else []
    order = [s for s in first if s in counts] + sorted(counts.keys() - set(first))
    return "".join(s if counts[s] == 1 else f"{s}{counts[s]}" for s in order)
