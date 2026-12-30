"""Readable labels for rows, and short summaries of cell values.

A row's label stands in for its UUID wherever another row references it. Tables
without a rule here are labeled `<table> ·<id prefix>`.
"""

import json
import uuid
from collections import defaultdict
from collections.abc import Callable
from enum import Enum
from typing import Any

import autogeom
import numpy as np
import protomol

from .database import Row, foreign_keys, primary_key, tables

MAX_CELL = 60
"""Longest summary shown in a table cell."""

# Identity algorithms to name a stationary point by, in order of preference, by name
# without the version (`rdkit_smiles@0` is `rdkit_smiles`)
NAMING_ALGORITHMS = ("rdkit_smiles", "amchi_low_t")

Labels = dict[str, dict[Any, str]]

GRAPH_TYPES = (
    protomol.MolGraph,
    protomol.StereoMolGraph,
    protomol.ReactionGraph,
    protomol.StereoReactionGraph,
)


def short_id(value: object) -> str:
    """Return the first 8 characters of a UUID."""
    return str(value)[:8]


def truncate(text: str, size: int = MAX_CELL) -> str:
    """Shorten `text` to `size` characters, marking a cut with an ellipsis."""
    return text if len(text) <= size else text[: size - 1] + "…"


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


class _Context:
    """The rows of every table, the labels made so far, and lookups the rules share."""

    def __init__(self, data: dict[str, list[Row]]) -> None:
        self.data = data
        self.labels: Labels = defaultdict(dict)
        self.formulas: dict[Any, str] = {}
        self.names: dict[Any, str] = {}  # stationary point ID -> its name
        self.identities: dict[Any, dict[str, str]] = defaultdict(dict)
        identity_rows = {row["id"]: row for row in data.get("identity", [])}
        for link in data.get("identity_stationary_link", []):
            identity = identity_rows.get(link["identity_id"])
            if identity is not None:
                algorithm = identity["algorithm_name"]
                self.identities[link["stationary_id"]][algorithm] = identity["value"]

    def label(self, table: str, key: object) -> str:
        """Return the label of a row, or its ID prefix if it has none."""
        return self.labels[table].get(key, short_id(key))


def _geometry(row: Row, ctx: _Context) -> str:
    geo = autogeom.Geometry(
        symbols=row["symbols"],
        coordinates=row["coordinates"],
        charge=row["charge"],
        spin=row["spin"],
    )
    formula = autogeom.formula(geo)
    charge = row["charge"]
    if charge:
        formula += (
            f"{abs(charge) if abs(charge) > 1 else ''}{'+' if charge > 0 else '-'}"
        )
    ctx.formulas[row["id"]] = formula
    spin = f" 2S={row['spin']}" if row["spin"] else ""
    return f"{formula}{spin} ({len(row['symbols'])} atoms) ·{short_id(row['id'])}"


def _model(row: Row, _ctx: _Context) -> str:
    program = " ".join(filter(None, [row["program"], row["program_version"]]))
    level = "/".join(filter(None, [row["method"], row["basis"]]))
    return f"{program} {level}".strip()


def _calculation(row: Row, ctx: _Context) -> str:
    model = ctx.label("model", row["model_id"])
    return f"{row['calc_type']} · {model} ·{short_id(row['id'])}"


def _stationary_point(row: Row, ctx: _Context) -> str:
    identities = {
        algorithm.split("@")[0]: value
        for algorithm, value in ctx.identities[row["id"]].items()
    }
    named = (identities[a] for a in NAMING_ALGORITHMS if a in identities)
    name = next(named, ctx.formulas.get(row["geometry_id"], "?"))
    ctx.names[row["id"]] = truncate(name, 40)
    order = row["order"]
    kind = "min" if order == 0 else f"order-{order} saddle"
    pseudo = " pseudo" if row["is_pseudo"] else ""
    return f"{ctx.names[row['id']]} {kind}{pseudo} ·{short_id(row['id'])}"


def _stage(row: Row, ctx: _Context) -> str:
    links = [
        link
        for link in ctx.data.get("stage_stationary_link", [])
        if link["stage_id"] == row["id"]
    ]
    terms = sorted(
        (f"{link['count']} " if link["count"] > 1 else "")
        + ctx.names.get(link["stationary_id"], short_id(link["stationary_id"]))
        for link in links
    )
    text = " + ".join(terms) or "(empty)"
    return f"[TS] {text}" if row["is_ts"] else text


def _step(row: Row, ctx: _Context) -> str:
    side1 = ctx.label("stage", row["stage_id1"])
    side2 = ctx.label("stage", row["stage_id2"])
    if row["stage_id_ts"] is None:
        return f"{side1} ⇌ {side2} (barrierless)"
    ts = ctx.label("stage", row["stage_id_ts"]).removeprefix("[TS] ")
    return f"{side1} ⇌ {side2} via {ts}"


def _identity(row: Row, _ctx: _Context) -> str:
    return f"{row['algorithm_name']}: {truncate(row['value'], 40)}"


def _model_hash(row: Row, _ctx: _Context) -> str:
    return f"{row['algorithm_name']}: {row['value'][:12]}"


def _property_value(row: Row, ctx: _Context) -> str:
    value = summary(row["value"])
    if isinstance(value, float):
        value = f"{value:.8g}"
    formula = ctx.formulas.get(row["geometry_id"], "?")
    return f"{row['property_kind_name']} = {value} ({formula}) ·{short_id(row['id'])}"


def _validation(row: Row, ctx: _Context) -> str:
    return f"{row['method']} of {ctx.label('calculation', row['calculation_id'])}"


def _trajectory(row: Row, ctx: _Context) -> str:
    axes = [
        axis["label"] or str(axis["kind"].value)
        for axis in ctx.data.get("trajectory_axis", [])
        if axis["trajectory_id"] == row["id"]
    ]
    count = sum(
        link["trajectory_id"] == row["id"]
        for link in ctx.data.get("geometry_trajectory_link", [])
    )
    along = f" along {', '.join(axes)}" if axes else ""
    return (
        f"{row['ndim']}-D trajectory{along} ({count} geometries) ·{short_id(row['id'])}"
    )


def _graph_assignment(row: Row, ctx: _Context) -> str:
    current = " (current)" if row["is_current"] else ""
    point = ctx.names.get(row["stationary_id"], short_id(row["stationary_id"]))
    return f"{row['source'].value} graph of {point}{current} ·{short_id(row['id'])}"


RULES: dict[str, Callable[[Row, _Context], str]] = {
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


def build_labels(data: dict[str, list[Row]]) -> Labels:
    """Return a label for every row with a single-column primary key, by table and key.

    A rule that fails on a row (an unexpected value) falls back to the ID prefix.
    """
    ctx = _Context(data)
    order = {name: index for index, name in enumerate(RULES)}
    for table in sorted(tables(), key=lambda t: order.get(t.name, len(order))):
        (key, *rest) = primary_key(table)
        if rest:  # link tables: nothing references them
            continue
        rule = RULES.get(table.name)
        for row in data.get(table.name, []):
            if rule is None:
                text = (
                    row[key]
                    if isinstance(row[key], str)
                    else f"{table.name} ·{short_id(row[key])}"
                )
            else:
                try:
                    text = rule(row, ctx)
                except Exception:  # noqa: BLE001
                    text = f"{table.name} ·{short_id(row[key])}"
            ctx.labels[table.name][row[key]] = text
    return dict(ctx.labels)


def readable_rows(table_name: str, rows: list[Row], labels: Labels) -> list[Row]:
    """Return `rows` for display: references as labels, other values summarized."""
    table = next(t for t in tables() if t.name == table_name)
    refs = foreign_keys(table)
    keys = primary_key(table)
    readable = []
    for row in rows:
        shown: Row = {}
        if len(keys) == 1:
            shown["label"] = labels.get(table_name, {}).get(row[keys[0]])
        for name, value in row.items():
            if name in refs and value is not None:
                target, _ = refs[name]
                shown[name] = labels.get(target, {}).get(value, summary(value))
            else:
                shown[name] = summary(value)
        readable.append(shown)
    return readable
