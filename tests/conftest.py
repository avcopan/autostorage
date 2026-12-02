"""Pytest configuration and shared fixtures."""

import itertools
from collections.abc import Callable

import protomol
import pytest
from autogeom import Geometry

from autostorage.models import (
    CalculationRow,
    GeometryRow,
    ModelRow,
    StageRow,
    StationaryPointRow,
)

# Local, git-ignored scratch scripts (see .gitignore) are not tests, but
# `--doctest-modules` would otherwise import (and run) them.
collect_ignore_glob = ["scratch*"]

_TS_GRAPH = (
    '{"type": "ReactionGraph", "symbols": ["C", "C", "C", "O", "H", "H", "H", "H", '
    '"H", "H"], "bonds": [[0, 1], [0, 2], [0, 3], [0, 5], [0, 6], [1, 7], [1, 8], '
    '[1, 9], [2, 3], [2, 4], [2, 6]], "charge": 0, "spin": 0, "breaking": [[0, 6]], '
    '"forming": [[0, 3], [2, 6]]}'
)
_TS_COORDINATES = [
    [-0.461, -0.6904, -0.1063],
    [-1.4824, 0.3368, 0.0885],
    [0.9638, -0.4233, 0.1414],
    [1.1948, 0.8514, -0.1552],
    [1.52, -1.14, -0.5125],
    [-0.7631, -1.5954, -0.6368],
    [1.2184, -0.79, 1.1776],
    [-1.6979, 0.8446, -0.8627],
    [-2.4262, -0.1232, 0.4015],
    [-1.1255, 1.1143, 0.7667],
]


@pytest.fixture
def ts_point() -> tuple[Geometry, protomol.ReactionGraph]:
    """A chiral TS and its reaction graph: RGD1 MR_3080_0, propanal to methyloxirane."""
    rxn = protomol.from_json(_TS_GRAPH)
    assert isinstance(rxn, protomol.ReactionGraph)
    geo = Geometry(
        symbols=list(rxn.symbols), coordinates=_TS_COORDINATES, charge=0, spin=0
    )
    return geo, rxn


@pytest.fixture
def make_point() -> Callable[..., StationaryPointRow]:
    """Create factory for unsaved stationary points sharing one calculation.

    Each point gets its own geometry (H2 by default), translated further along x
    on each call so that the stored geometries are distinct.
    """
    calculation = CalculationRow(
        model=ModelRow(program="psi4", method="B3LYP"), calc_type="opt"
    )
    shifts = itertools.count()

    def _make(
        symbols: list[str] | None = None,
        *,
        charge: int = 0,
        spin: int = 0,
        order: int = 0,
    ) -> StationaryPointRow:
        symbols = symbols or ["H", "H"]
        shift = 0.01 * next(shifts)
        coords = [[shift, 0.0, 0.74 * i] for i in range(len(symbols))]
        geo = GeometryRow(symbols=symbols, coordinates=coords, charge=charge, spin=spin)
        return StationaryPointRow(geometry=geo, calculation=calculation, order=order)

    return _make


@pytest.fixture
def make_stage(
    make_point: Callable[..., StationaryPointRow],
) -> Callable[..., StageRow]:
    """Create factory for unsaved stages holding one new H2 point each."""

    def _make(*, is_ts: bool = False) -> StageRow:
        return StageRow.from_points([make_point(order=int(is_ts))], is_ts=is_ts)

    return _make
