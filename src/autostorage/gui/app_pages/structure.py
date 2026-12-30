"""One structure: a pinned view of it, beside a card for each kind of information."""

import uuid
from collections.abc import Generator
from contextlib import contextmanager

import numpy as np
import streamlit as st

from autostorage.gui.components import (
    REACTION,
    current_algorithm,
    identity_label,
    kind_badge,
    link_params,
    open_database,
    raw_record_link,
    show_graph,
    structure_title,
    validation_badge,
)
from autostorage.gui.labels import escape_markdown, label_of, summary, to_geometry
from autostorage.gui.reactions import current_graph
from autostorage.gui.scene import geometry_html

LABEL_WIDTH = 170  # pixels, the same in every card so that the values line up
REACTIONS_SHOWN = 5
MISSING = "—"

is_dark = st.context.theme.type == "dark"
panel_color, card_color = ("#1f403d", "#262521") if is_dark else ("#e0f0ee", "#f3f3f1")
drawing_color = "white" if is_dark else "transparent"
STYLE = f"""<style>
.st-key-viewer {{
    background: {panel_color};
    border-radius: 0.75rem;
    padding: 1rem;
    flex: none;
    height: calc(100vh - 6rem);
    min-height: 20rem;
}}
/* The view fills what the controls leave of the panel */
.st-key-viewer > :last-child {{ flex: 1 1 0; min-height: 0; }}
.st-key-view, .st-key-view > :has(iframe), .st-key-view iframe {{ height: 100%; }}
.st-key-view {{ justify-content: safe center; overflow: auto; }}
/* The black atoms of a drawing need a light background */
.st-key-view img {{ border-radius: 0.75rem; background: {drawing_color}; }}
[data-testid="stColumn"]:has(.st-key-viewer) {{
    position: sticky;
    top: 4.5rem;
    align-self: flex-start;
}}
[class*="st-key-card_"] {{
    background: {card_color};
    border-radius: 0.75rem;
    padding: 1rem 1.25rem;
}}
[class*="st-key-card_"] h3 {{ padding-top: 0; }}
@media (max-width: 60rem) {{
    .st-key-page [data-testid="stHorizontalBlock"]:has(> * .st-key-viewer) {{
        flex-wrap: wrap;
    }}
    .st-key-page [data-testid="stColumn"] {{ min-width: 100%; }}
    [data-testid="stColumn"]:has(.st-key-viewer) {{ position: static; }}
    .st-key-viewer {{ height: 26rem; }}
}}
</style>"""


@contextmanager
def card(title: str) -> Generator[None]:
    """Put what is shown inside on a card of its own."""
    key = title.lower().replace(" ", "_")
    with st.container(key=f"card_{key}", gap="small"):
        st.subheader(title, anchor=False)
        yield


@contextmanager
def row(label: str, note: str = "") -> Generator[None]:
    """Put what is shown inside beside a label, with a `note` in small print below."""
    with st.container(horizontal=True, wrap=False, gap="small"):
        with st.container(width=LABEL_WIDTH, gap=None):
            st.markdown(f":gray[{escape_markdown(label)}]")
            if note:
                st.caption(escape_markdown(note))
        with st.container():
            yield


def text_row(label: str, value: object) -> None:
    """Show a value beside its label, or a dash if there is none."""
    with row(label):
        st.markdown(MISSING if value in (None, "") else escape_markdown(str(value)))


database = open_database()
try:
    structure = database.structures.get(uuid.UUID(st.query_params.get("id", "")))
except ValueError:
    structure = None
if structure is None:
    st.error("There is no structure with this ID in the database.")
    st.stop()
data, labels = database.data, database.labels
algorithm = current_algorithm(database)
geometry = structure.geometry
calculations = {r["id"]: r for r in data["calculation"]}

st.html(STYLE)
st.header(structure_title(structure, algorithm), anchor=False)
st.caption(str(structure.id))
with st.container(key="page"):
    panel, info = st.columns([3, 7])

with panel, st.container(key="viewer"):
    with st.container(horizontal=True, vertical_alignment="center"):
        view = st.segmented_control(
            "View",
            ["3D", "2D"],
            default="3D",
            required=True,
            key="point_view",
            label_visibility="collapsed",
        )
        numbered = st.toggle("Number the atoms", value=True)
    with st.container(key="view"):
        if view == "2D":
            graph, problem = current_graph(structure.id, data)
            show_graph(
                graph, problem, structure.formula, numbered=numbered, width="stretch"
            )
        elif geometry is None:
            st.info("The geometry is missing.")
        else:
            html = geometry_html(
                to_geometry(geometry),
                label=numbered,
                background=panel_color,
            )
            st.iframe(html, height="stretch", alt=f"3D view of {structure.formula}")

with info, card("Structure"):
    with row("Kind"):
        kind_badge(structure)
    with row("Validation"):
        validation_badge(structure)
    # Without a geometry, the structure's zeros are only placeholders
    has_geometry = geometry is not None
    text_row("Formula", structure.formula if has_geometry else None)
    text_row("Atoms", structure.atom_count if has_geometry else None)
    text_row("Charge", structure.charge if has_geometry else None)
    text_row("Multiplicity", structure.multiplicity if has_geometry else None)

with info, card("Calculation"):
    calculation = calculations.get(structure.calculation_id, {})
    model = next(
        (m for m in data["model"] if m["id"] == calculation.get("model_id")), {}
    )
    text_row("Method", model.get("method"))
    text_row("Basis", model.get("basis"))
    text_row("Program", model.get("program"))
    text_row("Version", model.get("program_version"))
    text_row("Calculation type", calculation.get("calc_type"))
    for label, value in (
        ("Keywords", model.get("keywords")),
        ("Input provenance", calculation.get("input_provenance")),
        ("Output provenance", calculation.get("output_provenance")),
    ):
        if value:
            with row(label):
                st.json(value, expanded=False)
        else:
            text_row(label, None)

with info, card("Energies and properties"):
    text_row("Energy", structure.energy_text)
    geometry_id = None if geometry is None else geometry["id"]
    units = {r["name"]: r["units"] for r in data["property_kind"]}
    properties = []
    for record in data["property_value"]:
        if record["geometry_id"] != geometry_id:
            continue
        source = calculations.get(record["calculation_id"], {})
        value = record["value"]
        if isinstance(value, np.ndarray) and value.size > 1:
            shape = " × ".join(map(str, value.shape))  # noqa: RUF001
            shown = f"{shape} array, {value.min():.3g} to {value.max():.3g}"
        else:
            shown = f"{summary(value):.10g}" if value is not None else "missing"
        properties.append(
            {
                "Property": record["property_kind_name"],
                "Value": shown,
                "Units": str(units.get(record["property_kind_name"], "")),
                "Level of theory": label_of(labels, "model", source.get("model_id")),
                "Calculation": source.get("calc_type") or "",
            }
        )
    if properties:
        properties.sort(key=lambda p: (p["Property"] != "energy", p["Property"]))
        st.dataframe(properties, hide_index=True, alt="Properties of this structure")
    else:
        st.caption("No properties are stored for this geometry.")

with info, card("Identities"):
    kinds = {r["name"]: r["kind"] for r in data["identity_algorithm"]}
    for name, value in sorted(structure.identities.items()):
        kind = getattr(kinds.get(name), "value", kinds.get(name))
        with row(name, note=str(kind or "")):
            if value.startswith("{"):  # a canonical graph
                st.json(value, expanded=False)
            else:
                st.code(value, language=None, wrap_lines=True)
    if not structure.identities:
        st.caption("It has no stored identities.")


def reaction_links(reaction_ids: tuple[uuid.UUID, ...]) -> None:
    """Link to reactions, by their formulas and identities."""
    for reaction_id in reaction_ids:
        reaction = database.reactions[reaction_id]
        st.page_link(
            REACTION,
            label=f"{reaction.text(lambda s: s.formula)} | "
            f"{reaction.text(lambda s: identity_label(s, algorithm))}",
            icon=":material/arrow_forward:",
            query_params=link_params(reaction_id),
        )


with info, card("Reactions"):
    ids = structure.reaction_ids
    reaction_links(ids[:REACTIONS_SHOWN])
    if len(ids) > REACTIONS_SHOWN:
        with st.expander(f"Show all {len(ids)}"):
            reaction_links(ids[REACTIONS_SHOWN:])
    if not ids:
        st.caption("It takes part in no stored reaction.")
with info:
    raw_record_link("stationary_point", structure.id, "Show raw record")
