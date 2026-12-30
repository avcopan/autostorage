"""Readable labels for records, and short summaries of cell values.

A record's label stands in for its UUID wherever another record references it.
Tables keyed by a name (algorithms, property kinds) are labeled by it; other tables
without a rule here, and records a rule fails on, are labeled `<table> ·<id prefix>`.
"""

import json
import uuid
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from enum import Enum
from typing import Any

import autogeom
import numpy as np
import protomol

from .database import Record, foreign_keys, single_key, tables

Labels = dict[str, dict[Any, str]]
"""Labels by table, then by primary key."""

MAX_CELL = 60
"""Longest summary shown in a table cell."""

# Identity algorithms to name a stationary point by, in order of preference, by name
# without the version (`rdkit_smiles@0` is `rdkit_smiles`)
NAMING_ALGORITHMS = ("rdkit_smiles", "amchi_low_t")

GRAPH_TYPES = (
    protomol.MolGraph,
    protomol.StereoMolGraph,
    protomol.ReactionGraph,
    protomol.StereoReactionGraph,
)


def build_labels(data: Mapping[str, Sequence[Record]]) -> Labels:
    """Return a label for every record with a single-column primary key."""
    ctx = _Context(data)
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


class _Context:
    """The records of every table, the labels so far, and lookups the rules share."""

    def __init__(self, data: Mapping[str, Sequence[Record]]) -> None:
        self.data = data
        self.labels: Labels = defaultdict(dict)
        self.formulas: dict[Any, str] = {}  # geometry ID -> its formula
        self.names: dict[Any, str] = {}  # stationary point ID -> its name
        self.identities: dict[Any, dict[str, str]] = defaultdict(dict)
        identity_records = {r["id"]: r for r in data.get("identity", [])}
        for link in data.get("identity_stationary_link", []):
            identity = identity_records.get(link["identity_id"])
            if identity is not None:
                algorithm = identity["algorithm_name"]
                self.identities[link["stationary_id"]][algorithm] = identity["value"]

    def label(self, table: str, key: object) -> str:
        return label_of(self.labels, table, key)

    def name(self, point_id: object) -> str:
        return self.names.get(point_id, short_id(point_id))


def _with_id(text: str, record: Record) -> str:
    return f"{text} ·{short_id(record['id'])}"


def _geometry(record: Record, ctx: _Context) -> str:
    formula = autogeom.formula(to_geometry(record))
    charge = record["charge"]
    if charge:
        formula += (
            f"{abs(charge) if abs(charge) > 1 else ''}{'+' if charge > 0 else '-'}"
        )
    ctx.formulas[record["id"]] = formula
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
    identities = {
        algorithm.split("@")[0]: value
        for algorithm, value in ctx.identities[record["id"]].items()
    }
    named = (identities[a] for a in NAMING_ALGORITHMS if a in identities)
    name = next(named, ctx.formulas.get(record["geometry_id"], "?"))
    ctx.names[record["id"]] = truncate(name, 40)
    order = record["order"]
    kind = "min" if order == 0 else f"order-{order} saddle"
    pseudo = " pseudo" if record["is_pseudo"] else ""
    return _with_id(f"{ctx.names[record['id']]} {kind}{pseudo}", record)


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
    side1 = ctx.label("stage", record["stage_id1"])
    side2 = ctx.label("stage", record["stage_id2"])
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
