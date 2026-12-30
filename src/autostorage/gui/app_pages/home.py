"""The home page: a search bar, examples of what to search for, and what there is."""

import streamlit as st

from autostorage.gui.components import (
    RESULTS,
    TABLES,
    current_algorithm,
    open_database,
    search_bar,
)
from autostorage.gui.labels import escape_markdown

database = open_database()
structures = [s for s in database.structures.values() if not s.is_pseudo]
levels = {structure.level for structure in structures}

_, middle, _ = st.columns([1, 4, 1])
with middle:
    st.space("large")
    st.title("AutoStorage", text_alignment="center")
    st.markdown(
        f"Search the structures and reactions in "
        f"**{escape_markdown(database.path.name)}**",
        text_alignment="center",
    )
    search_bar("home_search")

    if structures:
        algorithm = current_algorithm(database)
        smiles = next((v for s in structures if (v := s.identity("rdkit_smiles"))), "")
        examples = [structures[-1].formula, smiles, structures[0].method]
        with st.container(horizontal=True, horizontal_alignment="center"):
            st.markdown("Try", width="content")
            for example in dict.fromkeys(filter(None, examples)):
                st.page_link(
                    RESULTS,
                    label=escape_markdown(example),
                    query_params={"q": example},
                )
    else:
        st.info(
            "This database has no stationary points to search. Its geometries, "
            "trajectories and calculations are in the raw tables."
        )
        st.page_link(TABLES, label="Open the raw tables", icon=":material/table:")

    counts = [
        (len(structures), "structure", {}),
        (len(database.reactions), "reaction", {"show": "reactions"}),
        (len(levels), "level of theory", {}),
    ]
    with st.container(horizontal=True, horizontal_alignment="center"):
        for count, noun, params in counts:
            plural = noun.replace("level", "levels") if " " in noun else f"{noun}s"
            st.page_link(
                RESULTS,
                label=f"**{count}** {noun if count == 1 else plural}",
                query_params=params,
            )
    st.space("large")
