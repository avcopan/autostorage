"""One structure: its views, energies and properties, reactions and calculation."""

import uuid

import numpy as np
import streamlit as st

from autostorage.gui.components import (
    REACTION,
    current_algorithm,
    identity_label,
    link_params,
    open_database,
    raw_record_link,
    show_graph,
    structure_summary,
    structure_title,
)
from autostorage.gui.labels import escape_markdown, label_of, summary, to_geometry
from autostorage.gui.reactions import current_graph
from autostorage.gui.scene import geometry_html

VIEW_SIZE = 400  # pixels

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

st.header(structure_title(structure, algorithm), anchor=False)
st.caption(str(structure.id))

views, text = st.columns([3, 2])
with views, st.container(border=True):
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
    if view == "2D":
        graph, problem = current_graph(structure.id, data)
        show_graph(
            graph, problem, structure.formula, numbered=numbered, width=VIEW_SIZE
        )
    elif structure.geometry is None:
        st.info("The geometry is missing.")
    else:
        html = geometry_html(
            to_geometry(structure.geometry), label=numbered, height=VIEW_SIZE - 20
        )
        st.iframe(html, height=VIEW_SIZE, alt=f"3D view of {structure.formula}")
with text:
    structure_summary(structure, links=False)

st.subheader("Energies and properties")
geometry_id = None if structure.geometry is None else structure.geometry["id"]
units = {r["name"]: r["units"] for r in data["property_kind"]}
calculations = {r["id"]: r for r in data["calculation"]}
rows = []
for record in data["property_value"]:
    if record["geometry_id"] != geometry_id:
        continue
    calculation = calculations.get(record["calculation_id"], {})
    value = record["value"]
    if isinstance(value, np.ndarray) and value.size > 1:
        shape = " × ".join(map(str, value.shape))  # noqa: RUF001
        shown = f"{shape} array, {value.min():.3g} to {value.max():.3g}"
    else:
        shown = f"{summary(value):.10g}" if value is not None else "missing"
    rows.append(
        {
            "Property": record["property_kind_name"],
            "Value": shown,
            "Units": str(units.get(record["property_kind_name"], "")),
            "Level of theory": label_of(labels, "model", calculation.get("model_id")),
            "Calculation": calculation.get("calc_type") or "",
        }
    )
if rows:
    rows.sort(key=lambda row: (row["Property"] != "energy", row["Property"]))
    st.dataframe(rows, hide_index=True, alt="Properties of this structure")
else:
    st.caption("No properties are stored for this geometry.")

st.subheader("Reactions")
for reaction_id in structure.reaction_ids:
    reaction = database.reactions[reaction_id]
    st.page_link(
        REACTION,
        label=f"{reaction.text(lambda s: s.formula)} | "
        f"{reaction.text(lambda s: identity_label(s, algorithm))}",
        icon=":material/arrow_forward:",
        query_params=link_params(reaction_id),
    )
if not structure.reaction_ids:
    st.caption("It takes part in no stored reaction.")

st.subheader("Identities")
kinds = {r["name"]: r["kind"] for r in data["identity_algorithm"]}
for name, value in sorted(structure.identities.items()):
    kind = getattr(kinds.get(name), "value", kinds.get(name))
    st.markdown(f"**{escape_markdown(name)}** :gray[{escape_markdown(str(kind))}]")
    if value.startswith("{"):  # a canonical graph
        st.json(value, expanded=False)
    else:
        st.code(value, language=None, wrap_lines=True)
if not structure.identities:
    st.caption("It has no stored identities.")

st.subheader("Calculation")
calculation = calculations.get(structure.calculation_id)
if calculation is None:
    st.caption("The calculation is missing.")
else:
    model = next((m for m in data["model"] if m["id"] == calculation["model_id"]), {})
    st.markdown(escape_markdown(label_of(labels, "calculation", calculation["id"])))
    for title, value in (
        ("Keywords", model.get("keywords")),
        ("Input provenance", calculation["input_provenance"]),
        ("Output provenance", calculation["output_provenance"]),
    ):
        if value:
            st.caption(title)
            st.json(value, expanded=False)
raw_record_link("stationary_point", structure.id, "Show raw record")
