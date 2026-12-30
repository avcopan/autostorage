"""What the app's pages share: the open database, the search bar, cards and views."""

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import protomol
import streamlit as st

from .database import DB_ENV, Record, read_all, schema_warning, single_key, tables
from .drawing import graph_svg
from .labels import (
    Labels,
    PointName,
    algorithm_coverage,
    build_labels,
    escape_markdown,
    point_names,
    to_geometry,
)
from .reactions import SideFit, Stage, StagePoint, current_graph, read_step
from .render import geometry_svg
from .scene import VIEW_HEIGHT, geometry_html
from .structures import Reaction, Structure, build_reactions, build_structures

RESULTS = "app_pages/results.py"
STRUCTURE = "app_pages/structure.py"
REACTION = "app_pages/reaction.py"
TABLES = "app_pages/tables.py"

DEFAULT_ALGORITHM = "rdkit_smiles"  # without the version
PICTURE_WIDTH = 240  # pixels
BREAKING_COLOR, FORMING_COLOR = "red", "blue"  # as in protomol's 2D drawings
TITLE_STYLE = """<style>
[class*="st-key-title_"] p { font-size: 1.25rem; overflow-wrap: anywhere; }
[class*="st-key-title_"] a { padding-left: 0; }
</style>"""

Positions = dict[str, dict[Any, int]]  # table -> key -> index of its record


@dataclass(frozen=True)
class OpenDatabase:
    """A database's records, and what the pages show of them.

    `modified` tells a changed file apart, so that it is read again.
    """

    path: Path
    modified: tuple[int, ...]
    data: dict[str, list[Record]]
    positions: Positions
    names: dict[Any, PointName]
    labels: Labels
    structures: dict[Any, Structure]
    reactions: dict[Any, Reaction]
    schema_warning: str | None


def open_database() -> OpenDatabase:
    """Return the database that `autostorage view` was given, or stop the page."""
    path_text = os.environ.get(DB_ENV)
    if not path_text or not Path(path_text).is_file():
        st.error(
            "No database to show: start this page with `autostorage view path/to.db`.",
            title="No database",
        )
        st.stop()
    return _load(path_text, _modified_times(Path(path_text)))


def search_bar(key: str = "search") -> None:
    """Show the search bar. Searching opens the results, with no filters set."""
    query = st.query_params.get("q", "")
    if st.session_state.get(f"{key}_shown") != query:  # another search was opened
        st.session_state[f"{key}_shown"] = st.session_state[f"{key}_text"] = query
    with (
        st.form(key, border=False),
        st.container(horizontal=True, vertical_alignment="bottom"),
    ):
        text = st.text_input(
            "Search",
            key=f"{key}_text",
            placeholder="Formula, SMILES, InChI, method, program or ID",
            label_visibility="collapsed",
        )
        submitted = st.form_submit_button("Search", type="primary")
    if submitted:
        kept = {
            name: st.query_params[name]
            for name in ("algorithm", "size")
            if name in st.query_params
        }
        st.switch_page(RESULTS, query_params={"q": (text or "").strip()} | kept)


def footer(database: OpenDatabase) -> None:
    """Show which file is open, and the way to its raw tables."""
    st.divider()
    with st.container(horizontal=True, vertical_alignment="center"):
        st.caption(f"{escape_markdown(database.path.name)} (read-only)")
        st.page_link(TABLES, label="Raw tables", icon=":material/table:")


def default_algorithm(coverage: Mapping[str, int]) -> str:
    """Return the identity algorithm used until another is chosen."""
    return next(
        (name for name in coverage if name.split("@")[0] == DEFAULT_ALGORITHM),
        next(iter(coverage), DEFAULT_ALGORITHM),
    )


def current_algorithm(database: OpenDatabase) -> str:
    """Return the identity algorithm in the address, or the default one."""
    coverage = algorithm_coverage(database.data)
    chosen = st.query_params.get("algorithm")
    return chosen if chosen in coverage else default_algorithm(coverage)


def link_params(key: object) -> dict[str, str]:
    """Return the address of a result, keeping the chosen identity algorithm."""
    params = {"id": str(key)}
    if "algorithm" in st.query_params:
        params["algorithm"] = st.query_params["algorithm"]
    return params


def identity_label(structure: Structure, algorithm: str) -> str:
    """Return a structure's identity as Markdown, or that it has none."""
    text = structure.identity_text(algorithm)
    if text is None:
        return f":gray[no {escape_markdown(algorithm)}]"
    return escape_markdown(text)


def structure_title(structure: Structure, algorithm: str) -> str:
    """Return `formula | identity` as Markdown."""
    return f"**{structure.formula}** | {identity_label(structure, algorithm)}"


def structure_card(
    structure: Structure, algorithm: str, database: OpenDatabase
) -> None:
    """Show a structure as a search result."""
    with st.container(border=True):
        picture, text = st.columns([1, 3], vertical_alignment="center")
        with picture:
            show_picture(structure, database)
        with text, st.container(gap="xsmall"):
            with st.container(key=f"title_{structure.id}", gap=None):
                st.page_link(
                    STRUCTURE,
                    label=structure_title(structure, algorithm),
                    query_params=link_params(structure.id),
                )
            st.caption(str(structure.id))
            structure_summary(structure)


def structure_summary(structure: Structure) -> None:
    """Show what a structure is, how it was found, and its energy."""
    with st.container(horizontal=True, gap="small"):
        kind_badge(structure)
        validation_badge(structure)
    program = " ".join(filter(None, [structure.program, structure.program_version]))
    st.markdown(
        f"Charge {structure.charge} · Multiplicity {structure.multiplicity}  \n"
        f"**{escape_markdown(structure.level)}** · {escape_markdown(program)} · "
        f"{escape_markdown(structure.calc_type)}"
    )
    with st.container(horizontal=True, vertical_alignment="center", gap="small"):
        st.markdown(structure.energy_text, width="content")
        st.page_link(
            STRUCTURE,
            label=f"({structure.energy_count_text})",
            query_params=link_params(structure.id),
        )
    count = len(structure.reaction_ids)
    if count:
        st.page_link(
            RESULTS,
            label=f"In {count} reaction{'' if count == 1 else 's'}",
            icon=":material/arrow_forward:",
            query_params={"q": str(structure.id), "show": "reactions"},
        )


def kind_badge(structure: Structure) -> None:
    """Show whether a structure is a minimum or a saddle point."""
    kind = structure.kind
    if structure.order > 1:
        kind += f" of order {structure.order}"
    st.badge(kind, color="blue" if structure.order == 0 else "violet")


def validation_badge(structure: Structure) -> None:
    """Show whether a structure is validated."""
    if structure.is_pseudo:
        st.badge("Pseudo point", color="orange")
    elif structure.is_validated:
        st.badge("Validated", icon=":material/check:", color="green")
    else:
        st.badge("Not validated", color="gray")


def reaction_card(reaction: Reaction, algorithm: str, database: OpenDatabase) -> None:
    """Show a reaction as a search result."""
    with st.container(border=True):
        picture, text = st.columns([1, 3], vertical_alignment="center")
        with picture:
            if reaction.ts is None:
                st.markdown("**Barrierless**", text_alignment="center")
            else:
                show_picture(reaction.ts, database)
        with text, st.container(gap="xsmall"):
            with st.container(key=f"title_{reaction.id}", gap=None):
                st.page_link(
                    REACTION,
                    label=f"**{reaction.text(lambda s: s.formula)}**",
                    query_params=link_params(reaction.id),
                )
            st.markdown(reaction.text(lambda s: identity_label(s, algorithm)))
            st.caption(str(reaction.id))
            reaction_summary(reaction, database)


def reaction_summary(reaction: Reaction, database: OpenDatabase) -> None:
    """Show how a reaction's transition state was found, and what supports it."""
    step = read_step(reaction.record, database.data, database.labels, database.names)
    with st.container(horizontal=True, gap="small"):
        if step.match is None:
            st.badge("Barrierless", color="blue")
        elif step.match.fit in {SideFit.ONE_WAY, SideFit.EITHER_WAY}:
            st.badge("Connects both sides", icon=":material/check:", color="green")
        else:
            st.badge(
                "Connection not confirmed", color="orange", help=step.match.message
            )
        for method in reaction.validations or ["No validation"]:
            is_validation = bool(reaction.validations)
            text = f"Validated by {method}" if is_validation else method
            st.badge(escape_markdown(text), color="green" if is_validation else "gray")
    source = "Found" if reaction.ts is None else "Transition state found"
    ts = reaction.ts
    calculation = "" if ts is None else f" · {ts.program} · {ts.calc_type}"
    st.markdown(
        f"{source} at **{escape_markdown(reaction.level)}**"
        f"{escape_markdown(calculation)}"
    )


def show_picture(structure: Structure, database: OpenDatabase) -> None:
    """Show a static picture of a structure, with its forming and breaking bonds."""
    if structure.geometry is None:
        st.info("The geometry is missing.")
        return
    graph, problem = current_graph(structure.id, database.data)
    bonds, dashed = None, ()
    if graph is not None and problem is None:
        bonds = graph.bonds
        if isinstance(graph, protomol.ReactionGraph | protomol.StereoReactionGraph):
            dashed = (*graph.breaking, *graph.forming)
    svg = geometry_svg(to_geometry(structure.geometry), bonds, dashed)
    st.image(svg, width=PICTURE_WIDTH, alt=f"Structure of {structure.formula}")


def show_graph(
    graph: protomol.AnyGraph | None,
    problem: str | None,
    name: str,
    *,
    numbered: bool,
    width: int | Literal["content", "stretch"] = "content",
) -> None:
    """Show a graph in 2D, below a warning if there is a `problem` with it.

    Stretched to its container's width, it shows the background of that.
    """
    if graph is None:
        st.info(f"No graph to draw: {problem}.")
        return
    if problem is not None:
        st.warning(f"Don't rely on this graph: {problem}.")
    svg = graph_svg(graph, numbered=numbered, transparent=width == "stretch")
    if svg is None:
        st.info("This graph can't be drawn.")
    else:
        st.image(svg, width=width, alt=f"2D drawing of {name}")


def show_step(record: Record, database: OpenDatabase) -> None:
    """Show a step's two sides around its transition state, and its validations."""
    with st.container(horizontal=True):
        swap = st.toggle("Swap sides", key=f"swap_{record['id']}")
        numbered = st.toggle("Number the atoms")
    step = read_step(record, database.data, database.labels, database.names, swap=swap)
    left, middle, right = st.columns(3)
    for column, stage, place in zip(
        (left, right), step.sides, ("left", "right"), strict=True
    ):
        with column:
            st.markdown(f"**{place.capitalize()} side**")
            show_stage(stage, numbered=numbered)
    with middle:
        if step.ts is None or step.match is None:
            st.markdown("**⇌ Barrierless**")
            st.info("This step has no transition state.")
        else:
            st.markdown("**⇌ Transition state**")
            match = step.match
            marked = {
                BREAKING_COLOR: match.breaking,
                FORMING_COLOR: match.forming,
            }
            show_stage(step.ts, marked, numbered=numbered)
            if match.fit in {SideFit.ONE_WAY, SideFit.EITHER_WAY}:
                st.success(escape_markdown(match.message))
            else:
                st.warning(escape_markdown(match.message))
            for (color, bonds), meaning in zip(
                marked.items(), ("breaking", "forming"), strict=True
            ):
                if bonds:
                    text = ", ".join(bond_text(step.ts.points[0], b) for b in bonds)
                    st.markdown(
                        f":{color}[**{color.capitalize()}**], {meaning}: {text}"
                    )

    st.markdown("**Validations**" if step.validations else "**No validations**")
    for method, label, calculation_id in step.validations:
        raw_record_link("calculation", calculation_id, f"{method}: {label}")


def raw_record_link(table: str, key: object, label: str) -> None:
    """Link to a record on the raw tables page."""
    st.page_link(
        TABLES,
        label=escape_markdown(label),
        icon=":material/table:",
        query_params={"table": table, "record": str(key)},
    )


def show_stage(
    stage: Stage,
    marked: Mapping[str, Sequence[tuple[int, int]]] | None = None,
    *,
    numbered: bool,
) -> None:
    """Show each point of a stage in 3D, with `marked` bonds dashed by color, and 2D."""
    if not stage.points:
        st.info("This stage has no points.")
    for point in stage.points:
        with st.container(border=True):
            count = f"{point.count} × " if point.count > 1 else ""  # noqa: RUF001
            st.page_link(
                STRUCTURE,
                label=escape_markdown(f"{count}{point.name}"),
                icon=":material/arrow_forward:",
                query_params=link_params(point.id),
            )
            if point.geometry is None:
                st.info("The geometry is missing.")
            else:
                html = geometry_html(
                    to_geometry(point.geometry),
                    marked,
                    () if point.graph is None else point.graph.bonds,
                    label=numbered,
                )
                st.iframe(html, height=VIEW_HEIGHT + 20, alt=f"3D view of {point.name}")
            show_graph(
                point.drawn_graph, point.graph_problem, point.name, numbered=numbered
            )
            st.caption(f"{point.level} · {point.status}")


def bond_text(point: StagePoint, bond: tuple[int, int]) -> str:
    """Return a bond as its atoms' symbols and numbers, e.g. `C0-H2`."""
    symbols = () if point.graph is None else point.graph.symbols
    return "-".join(f"{symbols[i]}{i}" for i in bond)


@st.cache_resource(max_entries=4)
def _load(path: str, modified: tuple[int, ...]) -> OpenDatabase:
    data = read_all(path)
    names = point_names(data)
    labels = build_labels(data, names)
    structures = build_structures(data)
    keys = {table.name: single_key(table) for table in tables()}
    return OpenDatabase(
        path=Path(path),
        modified=modified,
        data=data,
        positions={
            name: {record[key]: i for i, record in enumerate(data[name])}
            for name, key in keys.items()
            if key is not None
        },
        names=names,
        labels=labels,
        structures=structures,
        reactions=build_reactions(data, structures, labels),
        schema_warning=schema_warning(path),
    )


def _modified_times(path: Path) -> tuple[int, ...]:
    """Return modification times of the database and its write-ahead log."""
    return tuple(
        p.stat().st_mtime_ns
        for p in (path, path.with_name(path.name + "-wal"))
        if p.exists()
    )
