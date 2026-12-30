"""Tests of the temporary GUI's search: what is found, and what its pages show."""

import re
from pathlib import Path

import autogeom
import numpy as np
import pytest
from autogeom import Geometry
from streamlit.testing.v1 import AppTest

from autostorage.database import Database
from autostorage.gui import cli
from autostorage.gui.database import DB_ENV, read_all
from autostorage.gui.labels import build_labels
from autostorage.gui.render import broadside, geometry_svg
from autostorage.gui.search import (
    STRUCTURE_FACETS,
    count_options,
    find_reactions,
    find_structures,
    narrow,
    read_term,
    read_terms,
    sort_structures,
)
from autostorage.gui.structures import (
    Reaction,
    Structure,
    build_reactions,
    build_structures,
)
from autostorage.models import (
    CalculationRow,
    GeometryRow,
    ModelRow,
    PropertyValueRow,
    StageRow,
    StationaryPointRow,
    StepRow,
)

APP = Path(cli.__file__).with_name("app.py")
SMILES = "rdkit_smiles@0"
ETHANOLS = 12  # conformers, enough for two pages


@pytest.fixture(scope="module")
def db_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Write ethanol conformers, and other molecules at a second level of theory.

    Only the first ethanol has energies at both levels. Dimethyl ether has one at the
    other level alone. Ethanol and dimethyl ether are connected by a barrierless step.
    """
    path = tmp_path_factory.mktemp("gui") / "search.db"
    with Database(path) as db, db.session() as session:
        b3lyp = ModelRow(
            program="orca", program_version="7.0.0", method="B3LYP", basis="def2-SVP"
        )
        hf = ModelRow(program="psi4", method="HF", basis="cc-pVDZ")

        def add(geo: Geometry, model: ModelRow, order: int = 0) -> StationaryPointRow:
            row = StationaryPointRow(
                geometry=GeometryRow(**geo.model_dump()),
                calculation=CalculationRow(model=model, calc_type="opt"),
                order=order,
            )
            session.add(row)
            return row

        def add_energy(
            point: StationaryPointRow, model: ModelRow, value: float
        ) -> None:
            is_own = point.calculation.model is model
            calculation = (
                point.calculation
                if is_own
                else CalculationRow(model=model, calc_type="energy")
            )
            session.add(
                PropertyValueRow(
                    geometry=point.geometry,
                    calculation=calculation,
                    property_kind_name="energy",
                    value=value,
                )
            )

        ethanol = autogeom.from_smiles("CCO")
        points = [add(stretched(ethanol, i), b3lyp) for i in range(ETHANOLS)]
        for i, point in enumerate(points):
            add_energy(point, b3lyp, -155.0 + 0.01 * i)
        add_energy(points[0], hf, -154.0)
        ether = add(autogeom.from_smiles("COC"), b3lyp)
        add_energy(ether, hf, -153.9)
        for smiles in ("CC", "CO", "C[C@H](O)F", "C[C@@H](O)F", "[OH3+]"):
            add(autogeom.from_smiles(smiles), hf)
        add(stretched(autogeom.from_smiles("CO"), 1), hf, order=1)
        session.flush()
        stages = [StageRow.from_points([point]) for point in (points[0], ether)]
        session.add_all(stages)
        session.flush()
        session.add(StepRow(stage1=stages[0], stage2=stages[1], is_barrierless=True))
        session.commit()
    return path


@pytest.fixture(scope="module")
def structures(db_path: Path) -> list[Structure]:
    """The structures of the test database."""
    return list(build_structures(read_all(db_path)).values())


@pytest.fixture(scope="module")
def reactions(db_path: Path) -> list[Reaction]:
    """The reactions of the test database."""
    data = read_all(db_path)
    found = build_reactions(data, build_structures(data), build_labels(data))
    return list(found.values())


class TestFindStructures:
    """`read_terms` and `find_structures`."""

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("", ETHANOLS + 7),
            ("OCC", ETHANOLS),  # another spelling than the stored one
            ("InChI=1S/C2H6O/c1-2-3/h3H,2H2,1H3", ETHANOLS),
            ("OH6C2", ETHANOLS + 1),  # not in Hill order; dimethyl ether too
            ("CC(O)F", 2),  # without stereo: both enantiomers
            ("C[C@H](O)F", 1),
            ("CH3OH", 2),  # the saddle point too, which has no SMILES
            ("CO", 1),  # methanol by SMILES; nothing is carbon monoxide
            ("H3O+", 1),
            ("H3O-", 0),
            ("CC", 1),  # ethane, not everything with a cc-pVDZ basis
            ("b3lyp", ETHANOLS + 1),
            ("HF", 6),  # hydrogen fluoride or Hartree-Fock
            ("C2H6O PSI4", 0),  # both words must match one structure
            ("ethanol", 0),
        ],
    )
    def test_finds(self, structures: list[Structure], text: str, expected: int) -> None:
        """Each kind of text finds the structures it means."""
        assert len(find_structures(structures, read_terms(text))) == expected

    def test_partial_stereo(self) -> None:
        """A SMILES that leaves one of its stereocenters open is searched loosely."""
        assert not read_term("C[C@H](O)C(F)Cl").is_exact

    def test_reactions(
        self, structures: list[Structure], reactions: list[Reaction]
    ) -> None:
        """Reactions are found by one structure that matches every word, or by ID."""

        def count(text: str) -> int:
            return len(find_reactions(reactions, read_terms(text)))

        (ether,) = find_structures(structures, read_terms("COC"))
        assert count("CCO b3lyp") == count(str(ether.id)[:8]) == 1
        assert count(str(reactions[0].id)) == 1
        assert count("CCO COC") == count("CO") == count(str(ether.id)[:7]) == 0


class TestFilters:
    """`narrow`, `count_options` and `sort_structures`."""

    def test_counts_are_what_a_choice_shows(self, structures: list[Structure]) -> None:
        """Each count is the number of results after also choosing that option."""
        chosen = {"level": ["HF/cc-pVDZ"], "kind": ["Minimum"]}
        counts = count_options(structures, STRUCTURE_FACETS, chosen)
        for name, options in counts.items():
            for option, count in options.items():
                shown = narrow(structures, STRUCTURE_FACETS, chosen | {name: [option]})
                assert len(shown) == count
        assert counts["level"]["B3LYP/def2-SVP"] == ETHANOLS + 1

    def test_unavailable_choice_is_listed(self, structures: list[Structure]) -> None:
        """A choice that nothing falls under is still listed, to switch it off."""
        counts = count_options(structures, STRUCTURE_FACETS, {"level": ["gone"]})
        assert counts["level"]["gone"] == 0

    def test_sort(self, structures: list[Structure]) -> None:
        """Conformers are together, the lowest energy first."""
        ordered = sort_structures(structures, SMILES)
        names = [s.identities.get(SMILES) for s in ordered]
        start = names.index("CCO")
        assert names[start : start + ETHANOLS] == ["CCO"] * ETHANOLS
        energies = [s.energy_text for s in ordered[start : start + ETHANOLS]]
        assert energies == sorted(energies, reverse=True)  # text of negative numbers


class TestEnergyText:
    """`Structure.energy_text` and `Structure.energy_count_text`."""

    def test_never_from_another_level(self, structures: list[Structure]) -> None:
        """An energy at another level is counted, but not shown."""
        (ether,) = find_structures(structures, read_terms("COC"))
        assert ether.energy_text == "No energy at this level"
        assert ether.energy_count_text == "1 available energy"

    def test_own_level(self, structures: list[Structure]) -> None:
        """With several levels, the energy is the one of the level that found it."""
        (both,) = [s for s in structures if len(s.energies) == 2]
        assert both.energy_text == "-155.000000 Hartree"
        assert both.energy_count_text == "2 available energies"


class TestGeometrySvg:
    """`geometry_svg` and `broadside`."""

    def test_handedness(self) -> None:
        """The view is a rotation: distances and handedness are unchanged."""
        xyz = np.asarray(autogeom.from_smiles("C[C@H](O)F").coordinates)
        turned = broadside(xyz)

        def volume(points: np.ndarray) -> float:
            return float(np.linalg.det(points[1:4] - points[0]))

        assert abs(volume(xyz)) > 0.1
        assert volume(turned) == pytest.approx(volume(xyz))

    @pytest.mark.parametrize("smiles", ["[H]", "C#N", "O", "c1ccccc1"])
    def test_atoms(self, smiles: str) -> None:
        """Every atom is drawn, also for one atom, a line and a plane."""
        geo = autogeom.from_smiles(smiles)
        svg = geometry_svg(geo)
        assert svg.count("<circle") == geo.atom_count
        assert "nan" not in svg


CARDS = [
    "Structure",
    "Calculation",
    "Energies and properties",
    "Identities",
    "Reactions",
]


class TestPages:
    """The home, results, structure and reaction pages."""

    @staticmethod
    def run(
        monkeypatch: pytest.MonkeyPatch, db_path: Path, name: str, /, **params: str
    ) -> AppTest:
        """Open a page of the app with parameters in its address."""
        monkeypatch.setenv(DB_ENV, str(db_path))
        at = AppTest.from_file(str(APP), default_timeout=30).run()
        at.switch_page(f"app_pages/{name}.py")
        for param, value in params.items():
            at.query_params[param] = value
        at.run()
        assert not at.exception
        return at

    @staticmethod
    def ids(at: AppTest) -> list[str]:
        """The IDs shown in small print, one per card."""
        return [c.value for c in at.caption if re.fullmatch(r"[0-9a-f-]{36}", c.value)]

    def test_search(self, monkeypatch: pytest.MonkeyPatch, db_path: Path) -> None:
        """Searching from the home page opens the results."""
        at = self.run(monkeypatch, db_path, "home")
        at.text_input[0].set_value("COC")
        at.button[0].click().run()
        assert not at.exception
        assert at.query_params["q"] in ("COC", ["COC"])
        assert len(self.ids(at)) == 1

    def test_paging(self, monkeypatch: pytest.MonkeyPatch, db_path: Path) -> None:
        """Pages show 10 results, without repeats; a filter returns to the first."""
        at = self.run(monkeypatch, db_path, "results", q="CCO")
        first = self.ids(at)
        assert len(first) == 10
        at.pagination[0].set_value(2).run()
        second = self.ids(at)
        assert len(second) == ETHANOLS - 10
        assert not set(first) & set(second)
        at.pills(key="results_reaction").set_value(["Not in a reaction"]).run()
        assert not at.exception
        assert "page" not in at.query_params
        assert len(self.ids(at)) == 10

    def test_address(self, monkeypatch: pytest.MonkeyPatch, db_path: Path) -> None:
        """The address restores a search, and a value that isn't valid is ignored."""
        params = {"level": "HF/cc-pVDZ", "kind": "Saddle point", "algorithm": SMILES}
        at = self.run(monkeypatch, db_path, "results", **params)
        assert len(self.ids(at)) == 1
        at = self.run(monkeypatch, db_path, "results", page="99", size="7", show="x")
        assert len(self.ids(at)) == ETHANOLS + 7 - 10  # the last page

    def test_result_pages(
        self,
        monkeypatch: pytest.MonkeyPatch,
        db_path: Path,
        structures: list[Structure],
        reactions: list[Reaction],
    ) -> None:
        """Every structure and reaction opens, and an unknown ID says so."""
        for structure in structures[-8:]:
            at = self.run(monkeypatch, db_path, "structure", id=str(structure.id))
            assert structure.formula in at.header[0].value
            headings = [heading.value for heading in at.subheader]
            assert headings == CARDS
        at = self.run(monkeypatch, db_path, "reaction", id=str(reactions[0].id))
        assert at.header[0].value == "C2H6O ⇌ C2H6O"
        at = self.run(monkeypatch, db_path, "structure", id="no")
        assert at.error


def stretched(geo: Geometry, steps: int) -> Geometry:
    """Return a slightly larger structure, to store as another point."""
    return geo.model_copy(
        update={"coordinates": np.asarray(geo.coordinates) * (1 + 0.002 * steps)}
    )
