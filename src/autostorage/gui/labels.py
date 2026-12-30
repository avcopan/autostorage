"""Readable labels for records, and short summaries of cell values.

A record's label stands in for its UUID wherever another record references it.
Tables keyed by a name (algorithms, property kinds) are labeled by it; other tables
without a rule here, and records a rule fails on, are labeled `<table> ·<id prefix>`.
"""

import json
import re
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

import autogeom
import numpy as np
import protomol

from ..models import identity_value_hash
from .database import Record, foreign_keys, single_key, tables

Labels = dict[str, dict[Any, str]]
"""Labels by table, then by primary key."""

MAX_CELL = 60
"""Longest summary shown in a table cell."""

MAX_NAME = 40
"""Longest name of a stationary point."""

ANY_IDENTITY = "Any identity"
NO_IDENTITY = "N/A (any)"
"""Filter entries for the points with and without an identity."""

# Identity algorithms to name a stationary point by, in order of preference, by name
# without the version (`rdkit_smiles@1` is `rdkit_smiles`)
NAMING_ALGORITHMS = ("rdkit_smiles", "amchi_low_t")

GRAPH_TYPES = (
    protomol.MolGraph,
    protomol.StereoMolGraph,
    protomol.ReactionGraph,
    protomol.StereoReactionGraph,
)


@dataclass(frozen=True)
class PointName:
    """What a stationary point is called, and the identity the name stands for.

    Attributes:
        text: The name, shortened for display.
        source: What `value` comes from: an identity algorithm, or `"formula"`.
            `None` if the point has no identity for the chosen algorithm.
        value: The full identity value, or the formula.
    """

    text: str
    source: str | None
    value: str

    @property
    def key(self) -> str:
        """The filter entry of the points that share this identity."""
        return f"{self.source or 'N/A'}: {self.value}"


def point_names(
    data: Mapping[str, Sequence[Record]], algorithm: str | None = None
) -> dict[Any, PointName]:
    """Return every stationary point's name, by ID.

    Points are named by their stored identity for `algorithm`, or `N/A` and their
    formula if they have none. Without an algorithm, they are named by the first of
    `NAMING_ALGORITHMS` they have an identity for, or else by their formula.
    """
    formulas = _formulas(data)
    charges = {r["id"]: _charge(r) for r in data.get("geometry", [])}
    identities = identities_by_point(data)
    names = {}
    for record in data.get("stationary_point", []):
        formula = formulas.get(record["geometry_id"], "?")
        values = identities[record["id"]]
        if algorithm is None:
            values = {name.split("@")[0]: value for name, value in values.items()}
            source = next((a for a in NAMING_ALGORITHMS if a in values), None)
        else:
            source = algorithm if algorithm in values else None

        if source is not None:
            value = values[source]
            if source.split("@")[0] == "hill_formula":  # its value has no charge
                value += charges.get(record["geometry_id"], "")
            name = PointName(_identity_text(value, formula), source, value)
        elif algorithm is None:
            name = PointName(truncate_middle(formula), "formula", formula)
        else:
            text = truncate_middle(f"N/A ({formula})")
            name = PointName(text, None, formula)
        names[record["id"]] = name
    return names


def identities_by_point(
    data: Mapping[str, Sequence[Record]],
) -> defaultdict[Any, dict[str, str]]:
    """Return each stationary point's identity values by algorithm, by point ID."""
    records = {r["id"]: r for r in data.get("identity", [])}
    identities: defaultdict[Any, dict[str, str]] = defaultdict(dict)
    for link in data.get("identity_stationary_link", []):
        identity = records.get(link["identity_id"])
        if identity is not None:
            values = identities[link["stationary_id"]]
            values[identity["algorithm_name"]] = identity["value"]
    return identities


def algorithm_coverage(data: Mapping[str, Sequence[Record]]) -> dict[str, int]:
    """Return each identity algorithm with how many points have its identity."""
    counts = Counter(
        name for values in identities_by_point(data).values() for name in values
    )
    return {
        record["name"]: counts[record["name"]]
        for record in data.get("identity_algorithm", [])
    }


def filter_entries(names: Iterable[PointName], algorithm: str | None) -> dict[str, str]:
    """Return the filter's entries by key, as text with their number of points.

    Points without an identity come last. Entries whose names look the same are told
    apart by the source and hash of their values.
    """
    names = list(names)
    counts = Counter(name.key for name in names)
    unique = {name.key: name for name in names}
    texts = Counter(name.text for name in unique.values())
    entries = {}
    if algorithm is not None:
        missing = sum(name.source is None for name in names)
        entries[ANY_IDENTITY] = f"{ANY_IDENTITY} ({len(names) - missing})"
        entries[NO_IDENTITY] = f"{NO_IDENTITY} ({missing})"
    for key, name in sorted(
        unique.items(), key=lambda item: (item[1].source is None, item[1].text, item[0])
    ):
        text = name.text
        if texts[text] > 1:
            text += f" [{name.source or 'N/A'} #{_short_hash(name.value)}]"
        entries[key] = f"{text} ({counts[key]})"
    return entries


def is_selected(name: PointName, selected: Collection[str]) -> bool:
    """Whether a point matches any selected filter entry (or none is selected)."""
    any_entry = NO_IDENTITY if name.source is None else ANY_IDENTITY
    return not selected or name.key in selected or any_entry in selected


def build_labels(
    data: Mapping[str, Sequence[Record]],
    names: Mapping[Any, PointName] | None = None,
) -> Labels:
    """Return a label for every record with a single-column primary key.

    `names` (default: `point_names(data)`) are the names of the stationary points.
    """
    ctx = _Context(data, point_names(data) if names is None else names)
    order = {name: index for index, name in enumerate(RULES)}
    for table in sorted(tables(), key=lambda t: order.get(t.name, len(order))):
        key = single_key(table)
        if key is None:  # link tables: nothing references them
            continue
        rule = RULES.get(table.name)
        for record in data.get(table.name, []):
            fallback = f"{table.name} ·{short_id(record[key])}"
            if rule is None:
                text = record[key] if isinstance(record[key], str) else fallback
            else:
                try:
                    text = rule(record, ctx)
                except Exception:  # noqa: BLE001
                    text = fallback
            ctx.labels[table.name][record[key]] = text
    return dict(ctx.labels)


def readable_rows(
    table_name: str, records: Sequence[Record], labels: Labels
) -> list[Record]:
    """Return `records` for display: references as labels, other values summarized."""
    table = next(t for t in tables() if t.name == table_name)
    refs = foreign_keys(table)
    key = single_key(table)
    readable = []
    for record in records:
        shown: Record = {}
        if key is not None:
            shown["label"] = label_of(labels, table_name, record[key])
        for name, value in record.items():
            if name in refs and value is not None:
                shown[name] = label_of(labels, refs[name], value)
            else:
                shown[name] = summary(value)
        readable.append(shown)
    return readable


def label_of(labels: Labels, table: str, key: object) -> str:
    """Return the label of a record, or its ID prefix if it has none."""
    return labels.get(table, {}).get(key, short_id(key))


def summary(value: object) -> object:  # noqa: PLR0911
    """Return a short, readable stand-in for a cell value."""
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, uuid.UUID):
        return short_id(value)
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, np.ndarray):
        if value.size == 1:
            return float(value.item())
        return f"array {value.shape}"
    if isinstance(value, dict | list):
        return truncate(json.dumps(value, default=str))
    if isinstance(value, str):
        return truncate(value)
    if isinstance(value, GRAPH_TYPES):
        return f"{type(value).__name__} ({len(value.symbols)} atoms)"
    return truncate(str(value))


def to_geometry(record: Record) -> autogeom.Geometry:
    """Return a geometry record as a geometry (which validates it)."""
    return autogeom.Geometry(
        symbols=record["symbols"],
        coordinates=record["coordinates"],
        charge=record["charge"],
        spin=record["spin"],
    )


def short_id(value: object) -> str:
    """Return the first 8 characters of a UUID."""
    return str(value)[:8]


def truncate(text: str, size: int = MAX_CELL) -> str:
    """Shorten `text` to `size` characters, marking a cut with an ellipsis."""
    return text if len(text) <= size else text[: size - 1] + "…"


def truncate_middle(text: str, size: int = MAX_NAME) -> str:
    """Shorten `text` to `size` characters, replacing its middle with an ellipsis."""
    if len(text) <= size:
        return text
    tail = (size - 1) // 2
    return f"{text[: size - 1 - tail]}…{text[-tail:]}"


def short_identity(value: str) -> str:
    """Return an identity value short enough for a title: JSON (a graph) as a hash."""
    return f"#{_short_hash(value)}" if value.startswith("{") else truncate_middle(value)


def escape_markdown(text: str) -> str:
    r"""Return `text` for a Markdown field, where a SMILES could be read as a link.

    >>> print(escape_markdown("C[C@H](O)F"))
    C\[C@H\](O)F
    """
    return re.sub(r"([\\`*\[\]$~])", r"\\\1", text)


def _short_hash(value: str) -> str:
    return identity_value_hash(value)[:8]


def _identity_text(value: str, formula: str) -> str:
    """Return an identity as a name: JSON (a graph) as the formula and a hash."""
    text = short_identity(value)
    return f"{formula} {text}" if value.startswith("{") else text


def _charge(record: Record) -> str:
    charge = record["charge"]
    if not charge:
        return ""
    return f"{abs(charge) if abs(charge) > 1 else ''}{'+' if charge > 0 else '-'}"


def _formulas(data: Mapping[str, Sequence[Record]]) -> dict[Any, str]:
    """Return each valid geometry's formula with its charge, by ID."""
    formulas = {}
    for record in data.get("geometry", []):
        try:
            formula = autogeom.formula(to_geometry(record))
        except Exception:  # noqa: BLE001, S112
            continue
        formulas[record["id"]] = formula + _charge(record)
    return formulas


class _Context:
    """The records of every table, the labels so far, and lookups the rules share."""

    def __init__(
        self, data: Mapping[str, Sequence[Record]], names: Mapping[Any, PointName]
    ) -> None:
        self.data = data
        self.labels: Labels = defaultdict(dict)
        self.formulas = _formulas(data)  # geometry ID -> its formula
        self.names = names  # stationary point ID -> its name

    def label(self, table: str, key: object) -> str:
        return label_of(self.labels, table, key)

    def name(self, point_id: object) -> str:
        name = self.names.get(point_id)
        return short_id(point_id) if name is None else name.text


def _with_id(text: str, record: Record) -> str:
    return f"{text} ·{short_id(record['id'])}"


def _geometry(record: Record, ctx: _Context) -> str:
    formula = ctx.formulas[record["id"]]
    spin = f" 2S={record['spin']}" if record["spin"] else ""
    return _with_id(f"{formula}{spin} ({len(record['symbols'])} atoms)", record)


def _model(record: Record, _ctx: _Context) -> str:
    program = " ".join(filter(None, [record["program"], record["program_version"]]))
    level = "/".join(filter(None, [record["method"], record["basis"]]))
    return f"{program} {level}".strip()


def _calculation(record: Record, ctx: _Context) -> str:
    model = ctx.label("model", record["model_id"])
    return _with_id(f"{record['calc_type']} · {model}", record)


def _stationary_point(record: Record, ctx: _Context) -> str:
    order = record["order"]
    kind = "min" if order == 0 else f"order-{order} saddle"
    pseudo = " pseudo" if record["is_pseudo"] else ""
    return _with_id(f"{ctx.name(record['id'])} {kind}{pseudo}", record)


def _stage(record: Record, ctx: _Context) -> str:
    terms = sorted(
        (f"{link['count']} " if link["count"] > 1 else "")
        + ctx.name(link["stationary_id"])
        for link in ctx.data.get("stage_stationary_link", [])
        if link["stage_id"] == record["id"]
    )
    text = " + ".join(terms) or "(empty)"
    return f"[TS] {text}" if record["is_ts"] else text


def _step(record: Record, ctx: _Context) -> str:
    # By label, since the stored order (by ID) says nothing
    side1, side2 = sorted(
        ctx.label("stage", record[column]) for column in ("stage_id1", "stage_id2")
    )
    if record["stage_id_ts"] is None:
        return f"{side1} ⇌ {side2} (barrierless)"
    ts = ctx.label("stage", record["stage_id_ts"]).removeprefix("[TS] ")
    return f"{side1} ⇌ {side2} via {ts}"


def _identity(record: Record, _ctx: _Context) -> str:
    return f"{record['algorithm_name']}: {truncate(record['value'], 40)}"


def _model_hash(record: Record, _ctx: _Context) -> str:
    return f"{record['algorithm_name']}: {record['value'][:12]}"


def _property_value(record: Record, ctx: _Context) -> str:
    value = summary(record["value"])
    if isinstance(value, float):
        value = f"{value:.8g}"
    formula = ctx.formulas.get(record["geometry_id"], "?")
    return _with_id(f"{record['property_kind_name']} = {value} ({formula})", record)


def _validation(record: Record, ctx: _Context) -> str:
    return f"{record['method']} of {ctx.label('calculation', record['calculation_id'])}"


def _trajectory(record: Record, ctx: _Context) -> str:
    axes = [
        axis["label"] or str(axis["kind"].value)
        for axis in ctx.data.get("trajectory_axis", [])
        if axis["trajectory_id"] == record["id"]
    ]
    count = sum(
        link["trajectory_id"] == record["id"]
        for link in ctx.data.get("geometry_trajectory_link", [])
    )
    along = f" along {', '.join(axes)}" if axes else ""
    return _with_id(
        f"{record['ndim']}-D trajectory{along} ({count} geometries)", record
    )


def _graph_assignment(record: Record, ctx: _Context) -> str:
    current = " (current)" if record["is_current"] else ""
    point = ctx.name(record["stationary_id"])
    return _with_id(f"{record['source'].value} graph of {point}{current}", record)


RULES: dict[str, Callable[[Record, _Context], str]] = {
    "geometry": _geometry,
    "model": _model,
    "calculation": _calculation,
    "stationary_point": _stationary_point,
    "stage": _stage,
    "step": _step,
    "identity": _identity,
    "model_hash": _model_hash,
    "property_value": _property_value,
    "validation": _validation,
    "trajectory": _trajectory,
    "graph_assignment": _graph_assignment,
}
"""Label rules by table, run in this order: each after the tables it reads labels of."""
