"""The Streamlit page: browse every table, with references shown by label.

Run by `autostorage view`, which passes the database path in `AUTOSTORAGE_GUI_DB`.
"""

import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import protomol
import streamlit as st
from autogeom.view import view as geometry_view

# Absolute imports: Streamlit runs this file as a script, outside the package
from autostorage.gui.database import (
    DB_ENV,
    Record,
    foreign_keys,
    read_all,
    single_key,
    tables,
)
from autostorage.gui.labels import (
    GRAPH_TYPES,
    RULES,
    Labels,
    build_labels,
    label_of,
    readable_rows,
    to_geometry,
)

MAX_LINKS = 50  # most reference buttons shown per group

TABLES = {table.name: table for table in tables()}

Data = Mapping[str, Sequence[Record]]
Positions = dict[str, dict[Any, int]]  # table -> key -> index of its record
Link = tuple[str, str, int]  # button text, table, index of the record it shows


@st.cache_resource(max_entries=4)
def load_database(
    path: str, _modified: tuple[int, ...]
) -> tuple[dict[str, list[Record]], Labels, Positions]:
    """Return every table's records, their labels, and where each key's record is.

    `_modified` (`modified_times`) makes a changed file load again.
    """
    data = read_all(path)
    positions = {
        name: {record[key]: i for i, record in enumerate(records)}
        for name, records in data.items()
        if (key := single_key(TABLES[name])) is not None
    }
    return data, build_labels(data), positions


def modified_times(path: Path) -> tuple[int, ...]:
    """Return modification times of the database and its write-ahead log."""
    return tuple(
        p.stat().st_mtime_ns
        for p in (path, path.with_name(path.name + "-wal"))
        if p.exists()
    )


def show_record(table: str, index: int) -> None:
    """Switch to `table` and show its record at `index`."""
    st.session_state.table = table
    st.session_state.focus[table] = index


def select_record(table: str) -> None:
    """Show the record selected in the table's dataframe."""
    selected = st.session_state[f"rows_{table}"].selection.rows
    if selected:
        st.session_state.focus[table] = selected[0]


def record_detail(
    table_name: str, index: int, data: Data, labels: Labels, positions: Positions
) -> None:
    """Show one record in full, with what it references and what references it."""
    table = TABLES[table_name]
    record = data[table_name][index]
    key_column = single_key(table)
    key = None if key_column is None else record[key_column]
    refs = foreign_keys(table)

    title = None if key is None else label_of(labels, table_name, key)
    st.subheader(title or f"{table_name} row {index + 1}")
    fields, large = split_fields(record, refs, labels)
    st.table(fields, border="horizontal")
    geometry = geometry_of(table_name, record, data)
    if geometry is not None:
        view = geometry_view(to_geometry(geometry), label=True)
        st.iframe(view._make_html(), height=420, alt="3D view of the geometry")  # noqa: SLF001
    for name, value in large.items():
        show_value(name, value)

    outgoing = [
        (f"{name}: {label_of(labels, target, value)}", target, i)
        for name, target in refs.items()
        if (value := record[name]) is not None
        and (i := positions.get(target, {}).get(value)) is not None
    ]
    link_buttons("References", outgoing, "out")
    if key is not None:
        for name, links in incoming(table_name, key, data, labels, positions).items():
            link_buttons(f"Referenced by {name}", links, f"in_{name}")


def split_fields(
    record: Record, refs: Mapping[str, str], labels: Labels
) -> tuple[dict[str, str], dict[str, Any]]:
    """Return each field as short text, and the large values to show in full."""
    fields: dict[str, str] = {}
    large: dict[str, Any] = {}
    for name, value in record.items():
        if name in refs and value is not None:
            fields[name] = f"{label_of(labels, refs[name], value)} ({value})"
        elif isinstance(value, np.ndarray) and value.size > 1:
            fields[name] = f"array {value.shape}"
            large[name] = value
        elif isinstance(value, (dict, list, *GRAPH_TYPES)):
            fields[name] = "(below)"
            large[name] = value
        else:
            fields[name] = str(getattr(value, "value", value))
    return fields, large


def geometry_of(table: str, record: Record, data: Data) -> Record | None:
    """Return the geometry record a record is (or stands on), if any."""
    if table == "geometry":
        return record
    if table == "stationary_point":
        return next(
            (g for g in data["geometry"] if g["id"] == record["geometry_id"]), None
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


def incoming(
    table_name: str, key: object, data: Data, labels: Labels, positions: Positions
) -> dict[str, list[Link]]:
    """Return links to the records that reference a record, by referencing column.

    A link-table record is skipped over: the records it links to are returned instead.
    """
    groups: dict[str, list[Link]] = {}
    for other in tables():
        other_refs = foreign_keys(other)
        other_key = single_key(other)
        for column, target in other_refs.items():
            hits = (
                [r for r in data[other.name] if r[column] == key]
                if target == table_name
                else []
            )
            if other_key is not None:  # records: link to them
                pairs = [(other.name, r[other_key]) for r in hits]
            else:  # link records: link to the records they link to
                pairs = [
                    (far, r[far_column])
                    for r in hits
                    for far_column, far in other_refs.items()
                    if far_column != column and r[far_column] is not None
                ]
            links = [
                (label_of(labels, t, k), t, positions[t][k])
                for t, k in pairs
                if k in positions.get(t, {})
            ]
            if links:
                groups[f"{other.name}.{column}"] = links
    return groups


def link_buttons(title: str, links: Sequence[Link], key: str) -> None:
    """Show a button per link that shows its record."""
    if not links:
        return
    st.markdown(f"**{title}**")
    for number, (text, table, index) in enumerate(links[:MAX_LINKS]):
        st.button(
            text,
            key=f"{key}_{number}",
            on_click=show_record,
            args=(table, index),
            type="tertiary",
            icon=":material/arrow_forward:",
        )
    if len(links) > MAX_LINKS:
        st.caption(f"… and {len(links) - MAX_LINKS} more")


st.set_page_config(page_title="AutoStorage browser", layout="wide")
st.session_state.setdefault("focus", {})  # table -> index of the record shown

path_text = os.environ.get(DB_ENV)
if not path_text or not Path(path_text).is_file():
    st.error(
        "No database to show: start this page with `autostorage view path/to.db`.",
        title="No database",
    )
    st.stop()
path = Path(path_text)
data, labels, positions = load_database(str(path), modified_times(path))

with st.sidebar:
    st.title("AutoStorage")
    st.caption(f"{path.name} (read-only, temporary GUI)")
    table_name = st.selectbox(
        "Table",
        sorted(TABLES, key=lambda name: (name not in RULES, name)),
        key="table",
        bind="query-params",
    )

records = data[table_name]
st.header(table_name)
st.caption(f"{len(records)} row{'' if len(records) == 1 else 's'}")
if not records:
    st.info("This table is empty.")
    st.stop()

st.dataframe(
    readable_rows(table_name, records, labels),
    hide_index=True,
    key=f"rows_{table_name}",
    on_select=lambda: select_record(table_name),
    selection_mode="single-row",
    column_config={"label": st.column_config.TextColumn(pinned=True)},
    alt=f"Rows of the {table_name} table",
)

index = st.session_state.focus.get(table_name)
if index is None or index >= len(records):
    st.caption("Select a row to see it in full.")
else:
    record_detail(table_name, index, data, labels, positions)
