"""Identity algorithm registry with default definitions."""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, Protocol, TypeGuard, runtime_checkable

import amchi
import autogeom
import protomol
from autogeom import Geometry
from protomol import AnyGraph

from .types import IdentityKind

__all__ = [
    "IdentityAlgorithm",
    "IdentityAlgorithmRegistry",
    "IdentityKind",
    "IdentityProtocol",
    "IdentityResult",
    "amchi_low_t",
    "hill_formula",
    "pm_conn",
    "pm_low_t",
    "rdkit_inchi",
    "rdkit_inchi_conn",
    "rdkit_smiles",
]

# `Mapping` is covariant in its values, so `dict[str, GeometryRow]` is accepted
type OtherGeometries = Mapping[str, Geometry] | None


@dataclass(frozen=True)
class IdentityResult:
    """An identity value with per-point data, returned by an identity function.

    Attributes:
        value: The identity value.
        atom_map: ``atom_map[k]`` is the geometry index of canonical atom ``k``, for
            an identity built from a canonical form. Stored on the point's link
            and checked on flush to be a permutation of the geometry's atoms.
        cache: Algorithm-specific data, stored in the link's `algorithm_cache`.
    """

    value: str
    atom_map: Sequence[int] | None = None
    cache: dict[str, Any] | None = None


@runtime_checkable
class IdentityProtocol(Protocol):
    """Protocol for identity functions."""

    def __call__(
        self,
        geo: Geometry,
        gra: AnyGraph | None = None,
        other_geos: OtherGeometries = None,
    ) -> str | IdentityResult:
        """Generate the identity of `geo`, given its graph and peer geometries.

        `gra` is the protomol graph of `geo`, index-aligned with it, or `None`.
        `other_geos` holds peer geometries keyed by their identity value. Return
        the value, or an `IdentityResult` to also store an atom map or a cache.
        """
        ...


@dataclass(frozen=True)
class IdentityAlgorithm:
    """A registered identity algorithm.

    Attributes:
        name: Unique algorithm name (mirrored into `IdentityAlgorithmRow`).
        kind: Category of identity produced.
        identity_fn: ``(geo, gra=None, other_geos=None) -> str | IdentityResult``,
            generating the identity.
        parent: Algorithm whose identity selects the `other_geos` passed to
            `identity_fn`, if any.
        orders: Stationary point orders the algorithm applies to. `None` if it
            applies to any order.
        uses_graph: Whether `identity_fn` reads `gra`. Such an algorithm is passed
            the point's graph, perceived from the geometry for a minimum, and is
            skipped for a saddle point without one.
        stores_graph: Whether the value is the canonical graph (`protomol.to_json`)
            and the result's `atom_map` maps it to the geometry, so that the
            point's graph can be rebuilt from the link. Implies `uses_graph`.
    """

    name: str
    kind: IdentityKind
    identity_fn: IdentityProtocol
    parent: "IdentityAlgorithm | None" = None
    orders: frozenset[int] | None = None
    uses_graph: bool = False
    stores_graph: bool = False

    def applies_to(self, order: int) -> bool:
        """Check whether algorithm applies to a given order."""
        return self.orders is None or order in self.orders

    def __post_init__(self) -> None:
        """Check the function and that the orders are a subset of the parent's.

        Raises:
            TypeError: If `identity_fn` isn't callable.
            ValueError: If the orders aren't a subset of the parent's orders, or
                `stores_graph` is set without `uses_graph`.
        """
        if not callable(self.identity_fn):
            msg = f"Identity function of {self.name!r} is not callable."
            raise TypeError(msg)

        if self.stores_graph and not self.uses_graph:
            msg = (
                f"Identity algorithm {self.name!r} stores a graph, so it must use one."
            )
            raise ValueError(msg)

        if self.parent is None or self.parent.orders is None:
            return

        if self.orders is None or not self.orders <= self.parent.orders:
            child = "all" if self.orders is None else sorted(self.orders)
            parent = sorted(self.parent.orders)
            msg = (
                f"Orders {child} for child identity algorithm {self.name} "
                f"are not compatible with orders {parent} or parent identity "
                f"algorithm {self.parent.name}."
            )
            raise ValueError(msg)


class IdentityAlgorithmRegistry:
    """Central registry of all known identity algorithms."""

    algorithms: ClassVar[list[IdentityAlgorithm]] = []

    @classmethod
    def register(  # noqa: PLR0913
        cls,
        name: str,
        kind: IdentityKind,
        identity_fn: IdentityProtocol,
        *,
        parent: IdentityAlgorithm | None = None,
        orders: Iterable[int] | None = None,
        uses_graph: bool = False,
        stores_graph: bool = False,
    ) -> IdentityAlgorithm:
        """Create and register an identity algorithm.

        Register algorithms before opening a `Database`, which mirrors them into
        its `identity_algorithm` table.

        Args:
            name: Unique algorithm name.
            kind: Category of identity produced.
            identity_fn: Function generating the identity string of a geometry.
            parent: Algorithm whose identity selects `other_geos`. If given,
                `identity_fn` receives one geometry per existing identity value
                among the stationary points that share the parent identity.
            orders: Stationary point orders the algorithm applies to. `None` if it
                applies to any order.
            uses_graph: Whether `identity_fn` reads its `gra` argument. Graphs are
                only perceived for points that such an algorithm applies to.
            stores_graph: Whether `identity_fn` returns an `IdentityResult` whose
                value is the canonical graph's JSON and whose `atom_map` maps it to
                the geometry. The point's `graph` is read back from such a link.
                Sets `uses_graph`.

        Raises:
            ValueError: If an algorithm named `name` is already registered, or
                `orders` isn't a subset of the parent's orders.
        """
        if any(name == a.name for a in cls.algorithms):
            msg = f"Identity algorithm {name!r} is already registered."
            raise ValueError(msg)
        orders = None if orders is None else frozenset(orders)
        algorithm = IdentityAlgorithm(
            name=name,
            kind=kind,
            identity_fn=identity_fn,
            parent=parent,
            orders=orders,
            uses_graph=uses_graph or stores_graph,
            stores_graph=stores_graph,
        )
        cls.algorithms.append(algorithm)
        return algorithm

    @classmethod
    def get(cls, name: str) -> IdentityAlgorithm:
        """Get a registered identity algorithm by name.

        Raises:
            KeyError: If no algorithm named `name` is registered.
        """
        try:
            return next(a for a in cls.algorithms if a.name == name)
        except StopIteration:
            available = ", ".join(sorted(a.name for a in cls.algorithms))
            msg = f"Unknown identity algorithm {name!r}. Available: {available}"
            raise KeyError(msg) from None


def rdkit_inchi_conn_identity_fn(
    geo: Geometry,
    gra: AnyGraph | None = None,  # noqa: ARG001
    other_geos: OtherGeometries = None,  # noqa: ARG001
) -> str:
    """Generate a connectivity InChI string with RDKit."""
    return autogeom.inchi(geo, stereo=False, resonance=True)


rdkit_inchi_conn = IdentityAlgorithmRegistry.register(
    name="rdkit_inchi_conn@0",
    kind=IdentityKind.ISOMER,
    identity_fn=rdkit_inchi_conn_identity_fn,
    orders={0},
)
"""Connectivity InChI from RDKit (kind: isomer; minima only).

The smallest over the lowest-cost Lewis structures, as for `rdkit_inchi`.
"""


def rdkit_inchi_identity_fn(
    geo: Geometry,
    gra: AnyGraph | None = None,  # noqa: ARG001
    other_geos: OtherGeometries = None,  # noqa: ARG001
) -> str:
    """Generate a standard InChI string with RDKit."""
    return autogeom.inchi(geo, resonance=True)


rdkit_inchi = IdentityAlgorithmRegistry.register(
    name="rdkit_inchi@0",
    kind=IdentityKind.STEREOISOMER,
    identity_fn=rdkit_inchi_identity_fn,
    orders={0},
)
"""Standard InChI from RDKit (kind: stereoisomer; minima only).

The smallest InChI over the geometry's lowest-cost Lewis structures
(`autogeom.inchi(geo, resonance=True)`): a charged species' InChI can depend on the
structure written, even in its formula layer. `@0` marks how the InChI's input
structure is chosen as experimental.
"""


def rdkit_smiles_identity_fn(
    geo: Geometry,
    gra: AnyGraph | None = None,  # noqa: ARG001
    other_geos: OtherGeometries = None,
) -> str:
    """Generate a SMILES string with RDKit.

    If a geometry in `other_geos` has the same InChI, its SMILES key is returned,
    so that equivalent species share one (possibly non-canonical) SMILES.
    Otherwise, RDKit's canonical SMILES is returned.
    """
    if other_geos:
        inchi = autogeom.inchi(geo)
        for smiles, other_geo in other_geos.items():
            if autogeom.inchi(other_geo) == inchi:
                return smiles
    return autogeom.smiles(geo)


rdkit_smiles = IdentityAlgorithmRegistry.register(
    name="rdkit_smiles@0",
    kind=IdentityKind.STEREOISOMER,
    identity_fn=rdkit_smiles_identity_fn,
    parent=rdkit_inchi,
    orders={0},
)
"""SMILES from RDKit (kind: stereoisomer; parent: `rdkit_inchi`; minima only).

The SMILES of an existing stationary point with the same InChI is reused.
"""


def hill_formula_identity_fn(
    geo: Geometry,
    gra: AnyGraph | None = None,  # noqa: ARG001
    other_geos: OtherGeometries = None,  # noqa: ARG001
) -> str:
    """Generate the molecular formula in Hill order."""
    return autogeom.formula(geo)


hill_formula = IdentityAlgorithmRegistry.register(
    name="hill_formula@0",
    kind=IdentityKind.FORMULA,
    identity_fn=hill_formula_identity_fn,
)
"""Molecular formula in Hill order (kind: formula)."""


def _is_reaction(
    gra: AnyGraph,
) -> TypeGuard[protomol.ReactionGraph | protomol.StereoReactionGraph]:
    """Whether `gra` is a reaction graph (a TS graph)."""
    return isinstance(gra, protomol.ReactionGraph | protomol.StereoReactionGraph)


def _graph_result(gra: AnyGraph) -> IdentityResult:
    """The canonical JSON of `gra` in its canonical direction, with its atom map."""
    reverse = False
    if _is_reaction(gra):
        gra, reverse = protomol.canonical_direction(gra)
    canonical, atom_map = protomol.canonical_form(gra)
    cache = {"reversed": reverse} if _is_reaction(gra) else None
    return IdentityResult(protomol.to_json(canonical), atom_map=atom_map, cache=cache)


def pm_conn_identity_fn(
    geo: Geometry,  # noqa: ARG001
    gra: AnyGraph | None = None,
    other_geos: OtherGeometries = None,  # noqa: ARG001
) -> IdentityResult:
    """The canonical JSON of the stereo-free graph, with the atom map to the geometry.

    A reaction graph is put in its canonical direction (of the stereo-free graph),
    and `algorithm_cache["reversed"]` says whether it was reversed.

    Raises:
        ValueError: If no graph is given.
    """
    if gra is None:
        msg = "pm_conn@0 needs a graph."
        raise ValueError(msg)
    if isinstance(gra, protomol.StereoMolGraph | protomol.StereoReactionGraph):
        gra = protomol.without_stereo(gra)
    return _graph_result(gra)


pm_conn = IdentityAlgorithmRegistry.register(
    name="pm_conn@0",
    kind=IdentityKind.ISOMER,
    identity_fn=pm_conn_identity_fn,
    uses_graph=True,
)
"""Stereo-free canonical graph (kind: isomer; any point with a graph).

It does not store the graph (`stores_graph=False`): the stored graph would be
stereo-free, and `IdentityKind.graph_preference` ranks `isomer` above `graph`, so it
would displace `pm_low_t@0`'s stereo graph as the one a point reads and passes to its
`uses_graph` algorithms. A reaction graph is put in its canonical direction first.
"""


def pm_low_t_identity_fn(
    geo: Geometry,
    gra: AnyGraph | None = None,
    other_geos: OtherGeometries = None,  # noqa: ARG001
) -> IdentityResult:
    """The canonical graph under the low-T scheme, with the atom map to the geometry.

    The graph's sites are reassigned by `protomol.low_t` (pm P54, P57): a site the
    graph has keeps its parity, and a site the scheme adds gets its parity from the
    geometry (`protomol.with_parities`), or stays undetermined where the coordinates
    don't decide it. A reaction graph's side slots are all read at the TS geometry
    (pm P97), it is made the TS of its channel (`protomol.transition_state`, pm P74),
    and it is put in its canonical direction, with `algorithm_cache["reversed"]`
    saying whether it was reversed. Each enantiomer keeps its own value (pm P99).

    Raises:
        ValueError: If no graph is given.
    """
    if gra is None:
        msg = "pm_low_t@0 needs a graph."
        raise ValueError(msg)
    sg = protomol.with_parities(protomol.low_t(gra), geo)
    if isinstance(sg, protomol.StereoReactionGraph):
        sg = protomol.transition_state(sg)
    return _graph_result(sg)


pm_low_t = IdentityAlgorithmRegistry.register(
    name="pm_low_t@0",
    kind=IdentityKind.LOW_T_STEREOISOMER,
    identity_fn=pm_low_t_identity_fn,
    stores_graph=True,
)
"""Canonical graph under the low-T scheme (kind: low_t_stereoisomer; any point with a
graph; stores the graph).

A species graph gives a species value at any order (a conformational saddle point
shares its species' bin), and a reaction graph gives the TS's value (pm P97, P98).
It is the point's stored graph, and the one its `uses_graph` algorithms are passed
on regeneration (`IdentityKind.graph_preference` ranks `low_t_stereoisomer` first).
Unlike `rdkit_inchi`, it tells apart configurations that only interconvert at high
temperature, such as the two invertomers of an amine N.
"""


def amchi_low_t_identity_fn(
    geo: Geometry,
    gra: AnyGraph | None = None,
    other_geos: OtherGeometries = None,  # noqa: ARG001
) -> IdentityResult:
    """The direction-free AMChI of the geometry, with the bonds of its graph.

    amchi reads only the graph's `symbols`, `bonds`, `breaking`, `forming` and
    `charge`, perceives its own stereo candidates from them (the low-T scheme), and
    reads their parities from the geometry. A TS's string ends in `/r2`, so a TS and
    its reverse share one value.

    Raises:
        ValueError: If no graph is given.
        amchi.UnsupportedChargeError: If the graph or the geometry is charged.
    """
    if gra is None:
        msg = "amchi_low_t@0 needs a graph."
        raise ValueError(msg)
    if geo.charge != 0:
        msg = f"Formal charges are out of scope: charge {geo.charge}"
        raise amchi.UnsupportedChargeError(msg)
    sg = amchi.with_parities(amchi.low_t(gra), geo)
    value, atom_map = amchi.canonical_string(sg, directed=False)
    return IdentityResult(value, atom_map=atom_map)


amchi_low_t = IdentityAlgorithmRegistry.register(
    name="amchi_low_t@0",
    kind=IdentityKind.LOW_T_STEREOISOMER,
    identity_fn=amchi_low_t_identity_fn,
    uses_graph=True,
)
"""The AMChI under the low-T scheme (kind: low_t_stereoisomer; any point with a graph;
doesn't store the graph).

Computed by amchi from the bonds of the point's graph, so it agrees with the
protomol identities on the bonds. A TS's value is direction-free (`/r2`): a TS and
its reverse share it, and enantiomers don't (`/m`). It does not store the graph
(`stores_graph=False`), so `pm_low_t@0` stays the point's stored graph.
"""
