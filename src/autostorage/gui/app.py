"""The Streamlit page: browse every table, with references shown by label.

Run by `autostorage view`, which passes the database path in `AUTOSTORAGE_GUI_DB`.
"""

import os
from pathlib import Path
from typing import Any

import autogeom
import numpy as np
import protomol
import streamlit as st
from autogeom.view import view as geometry_view

from autostorage.gui.database import (
    DB_ENV,
    Row,
    foreign_keys,
    primary_key,
    read_all,
    tables,
)
from autostorage.gui.labels import (
    GRAPH_TYPES,
    RULES,
    Labels,
    build_labels,
    readable_rows,
    short_id,
)

MAX_LINKS = 50  # most reference buttons shown per group

TABLES = {table.name: table for table in tables()}


@st.cache_resource(max_entries=4)
def load(path: str, _stamp: tuple[int, ...]) -> tuple[dict[str, list[Row]], Labels]:
    """Return every table's rows and labels; `_stamp` changes when the file does."""
    data = read_all(path)
    return data, build_labels(data)


def stamp(path: Path) -> tuple[int, ...]:
    """Return modification times of the database and its write-ahead log."""
    return tuple(
        p.stat().st_mtime_ns
        for p in (path, path.with_name(path.name + "-wal"))
        if p.exists()
    )


def focus(table: str, index: int) -> None:
    """Show row `index` of `table`."""
    st.session_state.table = table
    st.session_state.focus[table] = index


def select_row(table: str) -> None:
    """Focus the row selected in the table's dataframe."""
    rows = st.session_state[f"rows_{table}"].selection.rows
    if rows:
        st.session_state.focus[table] = rows[0]


def geometry_of(table: str, row: Row, data: dict[str, list[Row]]) -> Row | None:
    """Return the geometry row a row is (or stands on), if any."""
    if table == "geometry":
        return row
    if table == "stationary_point":
        return next(
            (g for g in data["geometry"] if g["id"] == row["geometry_id"]), None
        )
    return None


def show_value(name: str, value: Any) -> None:  # noqa: ANN401
    """Show a large value in full: arrays as tables, JSON and graphs as JSON."""
    st.caption(name)
    if isinstance(value, np.ndarray):
        st.dataframe(np.atleast_2d(value), alt=f"Values of {name}")
    elif isinstance(value, GRAPH_TYPES):
        st.json(protomol.to_json(value), expanded=False)
    else:
        st.json(value, expanded=False)


def reference_buttons(
    title: str, targets: list[tuple[str, str, int]], key: str
) -> None:
    """Show a button per (text, table, index) that focuses that row."""
    if not targets:
        return
    st.markdown(f"**{title}**")
    for number, (text, table, index) in enumerate(targets[:MAX_LINKS]):
        st.button(
            text,
            key=f"{key}_{number}",
            on_click=focus,
            args=(table, index),
            type="tertiary",
            icon=":material/arrow_forward:",
        )
    if len(targets) > MAX_LINKS:
        st.caption(f"… and {len(targets) - MAX_LINKS} more")


def split_fields(
    row: Row, refs: dict[str, tuple[str, str]], labels: Labels
) -> tuple[dict[str, str], dict[str, Any]]:
    """Return each field as short text, and the large values to show in full."""
    fields: dict[str, str] = {}
    large: dict[str, Any] = {}
    for name, value in row.items():
        if name in refs and value is not None:
            target, _ = refs[name]
            fields[name] = f"{labels.get(target, {}).get(value, '?')} ({value})"
        elif isinstance(value, np.ndarray) and value.size > 1:
            fields[name] = f"array {value.shape}"
            large[name] = value
        elif isinstance(value, (dict, list, *GRAPH_TYPES)):
            fields[name] = "(below)"
            large[name] = value
        else:
            fields[name] = str(getattr(value, "value", value))
    return fields, large


def show_geometry(geometry: Row) -> None:
    """Show a geometry row in 3D."""
    geo = autogeom.Geometry(  # validates the symbols before they reach the HTML
        symbols=geometry["symbols"],
        coordinates=geometry["coordinates"],
        charge=geometry["charge"],
        spin=geometry["spin"],
    )
    view = geometry_view(geo, label=True)
    st.iframe(view._make_html(), height=420, alt="3D view of the geometry")  # noqa: SLF001


def incoming(
    table_name: str, key: object, data: dict[str, list[Row]], labels: Labels
) -> dict[str, list[tuple[str, str, int]]]:
    """Return the rows that reference a row, by referencing column.

    A link row is skipped over: the rows it links to are returned instead.
    """
    groups: dict[str, list[tuple[str, str, int]]] = {}
    for other in tables():
        other_refs = foreign_keys(other)
        other_keys = primary_key(other)
        for column, (target, _) in other_refs.items():
            hits = (
                [r for r in data[other.name] if r[column] == key]
                if target == table_name
                else []
            )
            if len(other_keys) == 1:  # rows: link to them
                pairs = [(other.name, r[other_keys[0]]) for r in hits]
            else:  # link rows: link to the rows they link to
                pairs = [
                    (far, r[far_column])
                    for r in hits
                    for far_column, (far, _) in other_refs.items()
                    if far_column != column and r[far_column] is not None
                ]
            targets = [
                (labels.get(t, {}).get(k, short_id(k)), t, POSITIONS[t][k])
                for t, k in pairs
                if k in POSITIONS.get(t, {})
            ]
            if targets:
                groups[f"{other.name}.{column}"] = targets
    return groups


def detail(
    table_name: str, index: int, data: dict[str, list[Row]], labels: Labels
) -> None:
    """Show one row in full, with the rows it references and those referencing it."""
    table = TABLES[table_name]
    row = data[table_name][index]
    keys = primary_key(table)
    refs = foreign_keys(table)
    key = row[keys[0]] if len(keys) == 1 else None

    title = labels.get(table_name, {}).get(key) if key is not None else None
    st.subheader(title or f"{table_name} row {index + 1}")
    fields, large = split_fields(row, refs, labels)
    st.table(fields, border="horizontal")
    geometry = geometry_of(table_name, row, data)
    if geometry is not None:
        show_geometry(geometry)
    for name, value in large.items():
        show_value(name, value)

    outgoing = [
        (f"{name}: {labels.get(target, {}).get(value, short_id(value))}", target, i)
        for name, (target, _) in refs.items()
        if (value := row[name]) is not None
        and (i := POSITIONS.get(target, {}).get(value)) is not None
    ]
    reference_buttons("References", outgoing, "out")
    if key is not None:
        for name, targets in incoming(table_name, key, data, labels).items():
            reference_buttons(f"Referenced by {name}", targets, f"in_{name}")


st.set_page_config(page_title="AutoStorage browser", layout="wide")
st.session_state.setdefault("focus", {})

path_text = os.environ.get(DB_ENV)
if not path_text or not Path(path_text).is_file():
    st.error(
        "No database to show: start this page with `autostorage view path/to.db`.",
        title="No database",
    )
    st.stop()
path = Path(path_text)
data, labels = load(str(path), stamp(path))
POSITIONS = {  # table -> key -> row index, for tables with a single-column key
    name: {row[primary_key(TABLES[name])[0]]: i for i, row in enumerate(rows)}
    for name, rows in data.items()
    if len(primary_key(TABLES[name])) == 1
}

with st.sidebar:
    st.title("AutoStorage")
    st.caption(f"{path.name} (read-only, temporary GUI)")
    table_name = st.selectbox(
        "Table",
        sorted(TABLES, key=lambda name: (name not in RULES, name)),
        key="table",
        bind="query-params",
    )

rows = data[table_name]
st.header(table_name)
st.caption(f"{len(rows)} row{'' if len(rows) == 1 else 's'}")
if not rows:
    st.info("This table is empty.")
    st.stop()

st.dataframe(
    readable_rows(table_name, rows, labels),
    hide_index=True,
    key=f"rows_{table_name}",
    on_select=lambda: select_row(table_name),
    selection_mode="single-row",
    column_config={"label": st.column_config.TextColumn(pinned=True)},
    alt=f"Rows of the {table_name} table",
)

index = st.session_state.focus.get(table_name)
if index is None or index >= len(rows):
    st.caption("Select a row to see it in full.")
else:
    detail(table_name, index, data, labels)
